"""Multi-hop Cypher reasoning, interaction checks, Doctor Brief, and graph export."""

from __future__ import annotations

from datetime import date as dt_date, timedelta
from typing import Any

from caregraph.db import run_query


def list_symptoms(conn: Any) -> list[dict[str, Any]]:
    """List all recorded symptoms with occurrence count and average severity."""
    return run_query(
        conn,
        """
        MATCH (e:Episode)-[r:HAS_SYMPTOM]->(s:Symptom)
        RETURN s.name AS name,
               s.category AS category,
               count(e) AS episodes,
               round(avg(r.severity) * 10) / 10 AS avg_severity,
               max(r.severity) AS max_severity
        ORDER BY episodes DESC, avg_severity DESC
        """,
    )


def trace_symptom_patterns(conn: Any, symptom_name: str) -> dict[str, Any]:
    """Run multi-hop Cypher queries for same-day and prior-day triggers of a symptom."""
    same_day = run_query(
        conn,
        """
        MATCH (t:Trigger)<-[:HAS_TRIGGER]-(e:Episode)-[r:HAS_SYMPTOM]->(s:Symptom {name: $sym})
        WHERE r.severity >= 5
        RETURN t.name AS trigger,
               count(DISTINCT e) AS hits,
               round(avg(r.severity) * 10) / 10 AS avg_severity,
               collect(DISTINCT e.date) AS dates
        ORDER BY hits DESC, avg_severity DESC
        """,
        {"sym": symptom_name},
    )

    next_day = run_query(
        conn,
        """
        MATCH (t:Trigger)<-[:HAS_TRIGGER]-(prev:Episode)-[:NEXT_DAY]->(curr:Episode)-[r:HAS_SYMPTOM]->(s:Symptom {name: $sym})
        WHERE r.severity >= 6
        RETURN t.name AS prior_trigger,
               count(DISTINCT curr) AS hits,
               round(avg(r.severity) * 10) / 10 AS avg_next_day_severity,
               collect(DISTINCT prev.date + ' -> ' + curr.date) AS paths
        ORDER BY hits DESC, avg_next_day_severity DESC
        """,
        {"sym": symptom_name},
    )

    low_sleep_chain = run_query(
        conn,
        """
        MATCH (st:State {name: 'Low Sleep (<6h)'})<-[:HAS_STATE]-(prev:Episode)-[:NEXT_DAY]->(curr:Episode)-[r:HAS_SYMPTOM]->(s:Symptom {name: $sym})
        WHERE r.severity >= 6
        RETURN count(DISTINCT curr) AS hits,
               round(avg(r.severity) * 10) / 10 AS avg_severity,
               collect(DISTINCT prev.date + ' (' + toString(prev.sleep_hours) + 'h) -> ' + curr.date) AS evidence
        """,
        {"sym": symptom_name},
    )

    sleep_base = run_query(
        conn,
        """
        MATCH (prev:Episode)-[:NEXT_DAY]->(curr:Episode)
        WHERE prev.sleep_hours IS NOT NULL
        OPTIONAL MATCH (curr)-[r:HAS_SYMPTOM]->(s:Symptom {name: $sym})
        RETURN prev.sleep_hours < 6.0 AS is_low_sleep,
               count(DISTINCT curr) AS total_next_days,
               count(DISTINCT CASE WHEN r IS NOT NULL AND r.severity >= 5 THEN curr END) AS sym_hits
        """,
        {"sym": symptom_name},
    )
    low_total = low_hits = norm_total = norm_hits = 0
    for row in sleep_base:
        if row.get("is_low_sleep"):
            low_total = int(row.get("total_next_days") or 0)
            low_hits = int(row.get("sym_hits") or 0)
        else:
            norm_total = int(row.get("total_next_days") or 0)
            norm_hits = int(row.get("sym_hits") or 0)
    low_rate = round((low_hits / low_total) * 100, 1) if low_total > 0 else None
    norm_rate = round((norm_hits / norm_total) * 100, 1) if norm_total > 0 else None
    rel_risk = round(low_rate / norm_rate, 2) if (low_rate is not None and norm_rate and norm_rate > 0) else None

    helpful_care = run_query(
        conn,
        """
        MATCH (c:Care)<-[:USED_CARE]-(prev:Episode)-[:NEXT_DAY]->(curr:Episode)
        WHERE prev.condition IS NOT NULL AND curr.condition IS NOT NULL
          AND NOT (c)-[:CAUTION_WITH]->(:Symptom {name: $sym})
        RETURN c.name AS care,
               c.kind AS kind,
               count(DISTINCT curr) AS transitions,
               round(avg(curr.condition - prev.condition) * 10) / 10 AS avg_condition_delta,
               round(avg(curr.condition) * 10) / 10 AS avg_next_condition
        ORDER BY avg_condition_delta DESC, transitions DESC
        LIMIT 3
        """,
        {"sym": symptom_name},
    )

    return {
        "symptom": symptom_name,
        "same_day_triggers": same_day,
        "prior_day_triggers": next_day,
        "low_sleep_next_day": low_sleep_chain[0] if low_sleep_chain else {"hits": 0, "avg_severity": None, "evidence": []},
        "sleep_risk_comparison": {
            "low_sleep_days": low_total,
            "low_sleep_hits": low_hits,
            "low_sleep_rate_pct": low_rate,
            "normal_sleep_days": norm_total,
            "normal_sleep_hits": norm_hits,
            "normal_sleep_rate_pct": norm_rate,
            "relative_risk": rel_risk,
        },
        "helpful_care": [c for c in helpful_care if (c.get("avg_condition_delta") or 0) > 0],
    }


def check_care_interactions(conn: Any, window_days: int = 2) -> list[dict[str, Any]]:
    """Detect Care->CAUTION_WITH->Symptom paths within a realistic window (0..window_days)."""
    raw = run_query(
        conn,
        """
        MATCH (e1:Episode)-[:USED_CARE|HAS_TRIGGER]->(c)-[cw:CAUTION_WITH]->(s:Symptom)<-[r:HAS_SYMPTOM]-(e2:Episode)
        WHERE e1.date <= e2.date
        RETURN c.name AS care_item,
               s.name AS symptom,
               cw.reason AS reason,
               e1.date AS care_date,
               e2.date AS sym_date,
               r.severity AS severity
        ORDER BY e2.date DESC
        """,
    )
    grouped: dict[tuple[str, str, str], list[str]] = {}
    for row in raw:
        d1 = dt_date.fromisoformat(row["care_date"])
        d2 = dt_date.fromisoformat(row["sym_date"])
        if 0 <= (d2 - d1).days <= window_days:
            key = (row["care_item"], row["symptom"], row["reason"])
            ev = f"{row['care_date']} used -> {row['sym_date']} ({row['severity']}/10)"
            grouped.setdefault(key, [])
            if ev not in grouped[key]:
                grouped[key].append(ev)

    return [
        {
            "care_item": k[0],
            "symptom": k[1],
            "reason": k[2],
            "co_occurrences": len(evs),
            "evidence": evs,
        }
        for k, evs in sorted(grouped.items(), key=lambda x: len(x[1]), reverse=True)
    ]


def get_doctor_brief(conn: Any, limit_days: int = 14) -> dict[str, Any]:
    """Build a clinician-ready summary over an actual calendar window."""
    latest = run_query(conn, "MATCH (e:Episode) RETURN max(e.date) AS max_date")
    max_date_str = latest[0]["max_date"] if latest else None
    if not max_date_str:
        return {"overview": {}, "top_symptoms": [], "care_used": [], "cautions": [], "support_programs": []}

    cutoff = (dt_date.fromisoformat(max_date_str) - timedelta(days=max(0, limit_days - 1))).isoformat()

    overview = run_query(
        conn,
        """
        MATCH (e:Episode)
        WHERE e.date >= $cutoff
        RETURN count(e) AS total_days,
               min(e.date) AS from_date,
               max(e.date) AS to_date,
               round(avg(e.sleep_hours) * 10) / 10 AS avg_sleep,
               round(avg(e.fatigue) * 10) / 10 AS avg_fatigue
        """,
        {"cutoff": cutoff},
    )

    top_symptoms = run_query(
        conn,
        """
        MATCH (e:Episode)-[r:HAS_SYMPTOM]->(s:Symptom)
        WHERE e.date >= $cutoff
        RETURN s.name AS symptom,
               count(e) AS days,
               round(avg(r.severity) * 10) / 10 AS avg_severity,
               max(r.severity) AS peak_severity
        ORDER BY days DESC, avg_severity DESC
        LIMIT 6
        """,
        {"cutoff": cutoff},
    )

    care_used = run_query(
        conn,
        """
        MATCH (e:Episode)-[:USED_CARE]->(c:Care)
        WHERE e.date >= $cutoff
        RETURN c.name AS care, c.kind AS kind, count(e) AS uses
        ORDER BY uses DESC
        """,
        {"cutoff": cutoff},
    )

    support_info = run_query(
        conn,
        """
        MATCH (e:Episode)-[:HAS_SYMPTOM]->(s:Symptom)-[:ELIGIBLE_INFO]->(p:SupportProgram)
        WHERE e.date >= $cutoff
        RETURN DISTINCT s.name AS symptom, p.name AS program, p.region AS region, p.summary AS summary, p.url AS url
        ORDER BY p.region DESC, s.name ASC
        """,
        {"cutoff": cutoff},
    )

    return {
        "overview": overview[0] if overview else {},
        "top_symptoms": top_symptoms,
        "care_used": care_used,
        "cautions": [c for c in check_care_interactions(conn) if any(ev.split(" ")[0] >= cutoff for ev in c.get("evidence", []))],
        "support_programs": support_info,
    }


def get_recent_episodes(conn: Any, limit: int = 15) -> list[dict[str, Any]]:
    """Return recent episodes with raw notes and key metrics."""
    return run_query(
        conn,
        """
        MATCH (e:Episode)
        RETURN e.date AS date,
               e.sleep_hours AS sleep_hours,
               e.fatigue AS fatigue,
               e.condition AS condition,
               e.raw_note AS raw_note
        ORDER BY e.date DESC
        LIMIT $limit
        """,
        {"limit": limit},
    )


def get_graph_snapshot(conn: Any, symptom_name: str = "Tinnitus") -> dict[str, Any]:
    """Export multi-hop Episode + NEXT_DAY causal chains for a selected symptom."""
    nodes: dict[str, dict[str, Any]] = {}
    edges: list[dict[str, Any]] = []
    seen_edges: set[tuple[str, str, str]] = set()

    def add_node(nid: str, label: str, ntype: str, weight: int = 1, role: str | None = None) -> None:
        if nid not in nodes:
            node = {"id": nid, "label": label, "type": ntype, "weight": weight}
            if role:
                node["role"] = role
            nodes[nid] = node
        else:
            nodes[nid]["weight"] += weight
            if role == "curr":
                nodes[nid]["role"] = "curr"

    def add_edge(src: str, tgt: str, label: str, kind: str) -> None:
        key = (src, tgt, kind)
        if key not in seen_edges:
            seen_edges.add(key)
            edges.append({"source": src, "target": tgt, "label": label, "kind": kind})

    # Top 4 recent episodes for the selected symptom
    ep_rows = run_query(
        conn,
        """
        MATCH (curr:Episode)-[r:HAS_SYMPTOM]->(s:Symptom {name: $sym})
        RETURN curr.id AS id, curr.date AS date, curr.sleep_hours AS sleep_hours, r.severity AS sev
        ORDER BY curr.date DESC
        LIMIT 4
        """,
        {"sym": symptom_name},
    )
    if not ep_rows:
        return {"nodes": [], "edges": []}

    sym_id = f"sym:{symptom_name}"
    add_node(sym_id, symptom_name, "Symptom", 5)

    ep_ids: set[str] = set()
    for row in ep_rows:
        cid = f"ep:{row['date']}"
        ep_ids.add(row["id"])
        slp = f" ({row['sleep_hours']}h)" if row.get("sleep_hours") is not None else ""
        add_node(cid, f"{row['date'][5:]}{slp}", "Episode", 3, role="curr")
        add_edge(cid, sym_id, f"{row['sev']}/10", "SYMPTOM")

    # Exact 1-day predecessors via NEXT_DAY
    prev_rows = run_query(
        conn,
        """
        MATCH (prev:Episode)-[:NEXT_DAY]->(curr:Episode)-[:HAS_SYMPTOM]->(s:Symptom {name: $sym})
        WHERE curr.id IN $ep_ids
        RETURN prev.id AS prev_id, prev.date AS prev_date, prev.sleep_hours AS prev_sleep, curr.date AS curr_date
        """,
        {"sym": symptom_name, "ep_ids": list(ep_ids)},
    )
    all_ep_ids = set(ep_ids)
    for row in prev_rows:
        pid = f"ep:{row['prev_date']}"
        cid = f"ep:{row['curr_date']}"
        all_ep_ids.add(row["prev_id"])
        slp = f" ({row['prev_sleep']}h)" if row.get("prev_sleep") is not None else ""
        add_node(pid, f"{row['prev_date'][5:]}{slp}", "Episode", 2, role="prev")
        add_edge(pid, cid, "NEXT_DAY", "NEXT_DAY")

    # Triggers, States, and Care linked to these episodes
    for row in run_query(
        conn,
        "MATCH (e:Episode)-[:HAS_TRIGGER]->(t:Trigger) WHERE e.id IN $ids RETURN e.date AS d, t.name AS name",
        {"ids": list(all_ep_ids)},
    ):
        tid = f"trig:{row['name']}"
        add_node(tid, row["name"], "Trigger", 2)
        add_edge(tid, f"ep:{row['d']}", "trigger", "TRIGGER")

    for row in run_query(
        conn,
        "MATCH (e:Episode)-[:HAS_STATE]->(st:State) WHERE e.id IN $ids RETURN e.date AS d, st.name AS name",
        {"ids": list(all_ep_ids)},
    ):
        stid = f"state:{row['name']}"
        add_node(stid, row["name"], "State", 2)
        add_edge(stid, f"ep:{row['d']}", "state", "STATE")

    for row in run_query(
        conn,
        "MATCH (e:Episode)-[:USED_CARE]->(c:Care) WHERE e.id IN $ids RETURN e.date AS d, c.name AS name",
        {"ids": list(all_ep_ids)},
    ):
        cid = f"care:{row['name']}"
        add_node(cid, row["name"], "Care", 2)
        add_edge(f"ep:{row['d']}", cid, "used", "CARE")

    for row in run_query(
        conn,
        "MATCH (c:Care)-[:CAUTION_WITH]->(s:Symptom {name: $sym}) RETURN c.name AS name",
        {"sym": symptom_name},
    ):
        cid = f"care:{row['name']}"
        if cid in nodes:
            add_edge(cid, sym_id, "CAUTION", "CAUTION")

    for row in run_query(
        conn,
        "MATCH (a:Episode)-[r:SIMILAR_TO]->(b:Episode) WHERE a.id IN $ids AND b.id IN $ids RETURN a.date AS ad, b.date AS bd, r.score AS sc",
        {"ids": list(all_ep_ids)},
    ):
        add_edge(f"ep:{row['ad']}", f"ep:{row['bd']}", f"similar ({row['sc']})", "SIMILAR")

    return {"nodes": list(nodes.values()), "edges": edges}


def search_episodes(conn: Any, query: str, limit: int = 10) -> list[dict[str, Any]]:
    """Hybrid search using Relate 1.3 native FULLTEXT + VECTOR indexes with graph context."""
    import re
    from caregraph.parser import compute_episode_embedding

    raw_q = query.strip()
    if not raw_q:
        return []

    ft_scores: dict[str, float] = {}
    vec_scores: dict[str, float] = {}

    clean_terms = re.findall(r"[A-Za-z0-9가-힣]+", raw_q)
    ft_query = " ".join(clean_terms)

    if ft_query:
        try:
            ft_rows = run_query(
                conn,
                """
                MATCH (e:Episode)
                SEARCH e IN (FULLTEXT INDEX ep_ft FOR $q LIMIT 15)
                SCORE AS sc
                RETURN e.id AS id, sc AS score
                """,
                {"q": ft_query},
            )
            for row in ft_rows:
                ft_scores[row["id"]] = float(row.get("score") or 0.0)
        except Exception:
            pass

    q_vec = compute_episode_embedding(raw_q)
    if any(v != 0.0 for v in q_vec):
        try:
            vec_rows = run_query(
                conn,
                """
                MATCH (e:Episode)
                SEARCH e IN (VECTOR INDEX ep_vec FOR $vec LIMIT 15)
                SCORE AS sc
                WHERE sc >= 0.65
                RETURN e.id AS id, sc AS score
                """,
                {"vec": q_vec},
            )
            for row in vec_rows:
                vec_scores[row["id"]] = float(row.get("score") or 0.0)
        except Exception:
            pass

    hit_ids = list(dict.fromkeys([*ft_scores.keys(), *vec_scores.keys()]))
    if not hit_ids:
        # Fallback substring match on raw_note/Symptom/Trigger/Care/Tag for legacy .rl files
        fallback_rows = run_query(
            conn,
            """
            MATCH (e:Episode)
            OPTIONAL MATCH (e)-[:HAS_SYMPTOM]->(s:Symptom)
            OPTIONAL MATCH (e)-[:HAS_TRIGGER]->(t:Trigger)
            OPTIONAL MATCH (e)-[:USED_CARE]->(c:Care)
            OPTIONAL MATCH (e)-[:HAS_TAG]->(tg:Tag)
            WITH e, s, t, c, tg
            WHERE toLower(coalesce(e.raw_note, '')) CONTAINS $ql
               OR toLower(coalesce(s.name, '')) CONTAINS $ql
               OR toLower(coalesce(t.name, '')) CONTAINS $ql
               OR toLower(coalesce(c.name, '')) CONTAINS $ql
               OR toLower(coalesce(tg.name, '')) CONTAINS $ql
            RETURN DISTINCT e.id AS id
            LIMIT $lim
            """,
            {"ql": raw_q.lower(), "lim": limit},
        )
        hit_ids = [r["id"] for r in fallback_rows]
        for hid in hit_ids:
            ft_scores[hid] = 0.5

    if not hit_ids:
        return []

    rows = run_query(
        conn,
        """
        MATCH (e:Episode)
        WHERE e.id IN $ids
        OPTIONAL MATCH (e)-[:HAS_SYMPTOM]->(s:Symptom)
        OPTIONAL MATCH (e)-[:HAS_TRIGGER]->(t:Trigger)
        OPTIONAL MATCH (e)-[:USED_CARE]->(c:Care)
        OPTIONAL MATCH (e)-[:HAS_TAG]->(tg:Tag)
        RETURN e.id AS id,
               e.date AS date,
               e.raw_note AS raw_note,
               e.sleep_hours AS sleep_hours,
               collect(DISTINCT s.name) AS symptoms,
               collect(DISTINCT t.name) AS triggers,
               collect(DISTINCT c.name) AS care_items,
               collect(DISTINCT tg.name) AS tags
        """,
        {"ids": hit_ids},
    )

    scored: list[tuple[float, dict[str, Any]]] = []
    for r in rows:
        eid = r.pop("id")
        f_sc = ft_scores.get(eid, 0.0)
        v_sc = vec_scores.get(eid, 0.0)
        sources: list[str] = []
        if f_sc > 0:
            sources.append("fulltext")
        if v_sc > 0:
            sources.append("vector")
        total = round(f_sc + v_sc, 3)
        r["match_score"] = total
        r["match_sources"] = sources
        scored.append((total, r))

    scored.sort(key=lambda x: (x[0], x[1]["date"]), reverse=True)
    return [r for _, r in scored[:limit]]


def ask_caregraph(conn: Any, question: str) -> dict[str, Any]:
    """Run a 3-step explainable Relate multi-hop agent pipeline with Cypher trace."""
    import time
    from caregraph.parser import parse_journal_entry

    q = (question or "").strip()
    if not q:
        raise ValueError("question is required")

    trace: list[dict[str, Any]] = []
    parsed_q = parse_journal_entry(q)
    all_symptoms = list_symptoms(conn)

    # Pick target symptom from question or fall back to top recorded symptom
    target_sym = (
        parsed_q["symptoms"][0]["name"]
        if parsed_q["symptoms"]
        else (all_symptoms[0]["name"] if all_symptoms else "Tinnitus")
    )
    q_low = q.lower()
    for s in all_symptoms:
        if s["name"].lower() in q_low:
            target_sym = s["name"]
            break

    # Step 1: Relate Native FULLTEXT + VECTOR Hybrid Search
    t0 = time.perf_counter()
    hits = search_episodes(conn, q, limit=5)
    t1_ms = round((time.perf_counter() - t0) * 1000, 2)
    trace.append({
        "step": 1,
        "title": "Hybrid Memory Retrieval (FULLTEXT + VECTOR SEARCH)",
        "cypher": (
            "MATCH (e:Episode) SEARCH e IN (FULLTEXT INDEX ep_ft FOR $q LIMIT 15) SCORE AS ft_score\n"
            "UNION / FUSED WITH\n"
            "MATCH (e:Episode) SEARCH e IN (VECTOR INDEX ep_vec FOR $vec LIMIT 15) SCORE AS vec_score"
        ),
        "elapsed_ms": t1_ms,
        "summary": f"Matched {len(hits)} relevant episode(s) for query.",
        "evidence": [
            f"{h['date']} [{','.join(h.get('match_sources') or ['match'])}] — {h['raw_note'][:80]}"
            for h in hits[:3]
        ],
    })

    # Step 2: Multi-Hop NEXT_DAY Causal, Sleep Contrast & Recovery Traversal
    t1 = time.perf_counter()
    patterns = trace_symptom_patterns(conn, target_sym)
    t2_ms = round((time.perf_counter() - t1) * 1000, 2)
    cmp = patterns.get("sleep_risk_comparison") or {}
    prior = patterns.get("prior_day_triggers") or []
    helpful = patterns.get("helpful_care") or []
    step2_ev: list[str] = []
    if cmp.get("low_sleep_rate_pct") is not None and cmp.get("normal_sleep_rate_pct") is not None:
        rr = f" ({cmp['relative_risk']}x)" if cmp.get("relative_risk") is not None else ""
        step2_ev.append(
            f"Sleep <6h next-day {target_sym}: {cmp['low_sleep_rate_pct']}% ({cmp['low_sleep_hits']}/{cmp['low_sleep_days']}d) "
            f"vs >=6h: {cmp['normal_sleep_rate_pct']}% ({cmp['normal_sleep_hits']}/{cmp['normal_sleep_days']}d){rr}"
        )
    for pt in prior[:2]:
        step2_ev.append(
            f"Prior-day {pt['prior_trigger']} -> {target_sym}: {pt['hits']}x (avg {pt['avg_next_day_severity']}/10; {', '.join((pt.get('paths') or [])[:2])})"
        )
    for hc in helpful[:2]:
        step2_ev.append(
            f"Recovery care {hc['care']}: next-day condition +{hc['avg_condition_delta']} (avg {hc['avg_next_condition']}/10)"
        )
    trace.append({
        "step": 2,
        "title": f"Multi-Hop Temporal & Recovery Reasoning ({target_sym})",
        "cypher": (
            "MATCH (t:Trigger)<-[:HAS_TRIGGER]-(prev:Episode)-[:NEXT_DAY]->(curr:Episode)-[r:HAS_SYMPTOM]->(s:Symptom {name: $sym})\n"
            "WHERE r.severity >= 6 RETURN t.name, count(DISTINCT curr), avg(r.severity)"
        ),
        "elapsed_ms": t2_ms,
        "summary": f"Traced {len(prior)} prior-day trigger chain(s) and {len(helpful)} recovery care pattern(s).",
        "evidence": step2_ev,
    })

    # Step 3: Safety & Medication Interaction Check (CAUTION_WITH) + Doctor Brief Window
    t2 = time.perf_counter()
    cautions = check_care_interactions(conn)
    brief = get_doctor_brief(conn, limit_days=14)
    t3_ms = round((time.perf_counter() - t2) * 1000, 2)
    mentioned_cares = {c["name"] for c in parsed_q.get("care_items", [])}
    mentioned_trigs = {t["name"] for t in parsed_q.get("triggers", [])}
    relevant_cautions = [
        c for c in cautions
        if c["symptom"] == target_sym or c["care_item"] in mentioned_cares or c["care_item"] in mentioned_trigs
    ] or cautions
    trace.append({
        "step": 3,
        "title": "Graph Safety & Clinician Window Check (CAUTION_WITH)",
        "cypher": (
            "MATCH (e1:Episode)-[:USED_CARE|HAS_TRIGGER]->(c)-[cw:CAUTION_WITH]->(s:Symptom)<-[r:HAS_SYMPTOM]-(e2:Episode)\n"
            "WHERE e1.date <= e2.date RETURN c.name, s.name, cw.reason, e1.date, e2.date"
        ),
        "elapsed_ms": t3_ms,
        "summary": f"Found {len(relevant_cautions)} active caution path(s) across 14-day brief window.",
        "evidence": [
            f"{c['care_item']} <-> {c['symptom']} ({c['co_occurrences']}x): {c['reason']}"
            for c in relevant_cautions[:3]
        ],
    })

    # Compose grounded, deterministic answer strictly from verified Cypher outputs
    is_ko = any("\uac00" <= ch <= "\ud7a3" for ch in q)
    ov = brief.get("overview") or {}
    lines: list[str] = []
    if is_ko:
        lines.append(f"[{target_sym} 그래프 메모리 분석]")
        if cmp.get("low_sleep_rate_pct") is not None and cmp.get("normal_sleep_rate_pct") is not None:
            rr_txt = f" (약 {cmp['relative_risk']}배)" if cmp.get("relative_risk") is not None else ""
            lines.append(
                f"• 수면 인과: 6시간 미만 수면 다음날 {target_sym} 발생률은 {cmp['low_sleep_rate_pct']}%({cmp['low_sleep_hits']}/{cmp['low_sleep_days']}일)로, "
                f"6시간 이상 수면 다음날 {cmp['normal_sleep_rate_pct']}%({cmp['normal_sleep_hits']}/{cmp['normal_sleep_days']}일) 대비 높습니다{rr_txt}."
            )
        if prior:
            top_p = prior[0]
            lines.append(
                f"• 전날 주요 트리거: '{top_p['prior_trigger']}' 다음날 {target_sym}이 {top_p['hits']}회 발생했습니다 (평균 강도 {top_p['avg_next_day_severity']}/10)."
            )
        if relevant_cautions:
            c0 = relevant_cautions[0]
            lines.append(
                f"• 복약·주의 경로: '{c0['care_item']}' ↔ '{c0['symptom']}' 주의 경로가 {c0['co_occurrences']}건 확인되었습니다 ({c0['reason']})."
            )
        if helpful:
            h0 = helpful[0]
            lines.append(
                f"• 회복 패턴: '{h0['care']}' 기록 다음날 컨디션이 평균 +{h0['avg_condition_delta']} 상승했습니다 (다음날 평균 {h0['avg_next_condition']}/10)."
            )
        if ov.get("total_days"):
            lines.append(
                f"• 최근 {ov['total_days']}일 요약 ({ov.get('from_date')} ~ {ov.get('to_date')}): 평균 수면 {ov.get('avg_sleep')}h, 평균 피로 {ov.get('avg_fatigue')}/10."
            )
    else:
        lines.append(f"Graph-Verified Analysis for {target_sym}:")
        if cmp.get("low_sleep_rate_pct") is not None and cmp.get("normal_sleep_rate_pct") is not None:
            rr_txt = f" ({cmp['relative_risk']}x higher)" if cmp.get("relative_risk") is not None else ""
            lines.append(
                f"- Sleep Risk Contrast: After <6h sleep, next-day {target_sym} occurred {cmp['low_sleep_rate_pct']}% ({cmp['low_sleep_hits']}/{cmp['low_sleep_days']}d) "
                f"vs {cmp['normal_sleep_rate_pct']}% ({cmp['normal_sleep_hits']}/{cmp['normal_sleep_days']}d) after >=6h sleep{rr_txt}."
            )
        if prior:
            top_p = prior[0]
            lines.append(
                f"- Top Delayed Trigger: Prior-day {top_p['prior_trigger']} preceded {target_sym} {top_p['hits']} times (avg severity {top_p['avg_next_day_severity']}/10)."
            )
        if relevant_cautions:
            c0 = relevant_cautions[0]
            lines.append(
                f"- Safety Caution: {c0['care_item']} has a CAUTION_WITH path to {c0['symptom']} ({c0['co_occurrences']} co-occurrences) — {c0['reason']}"
            )
        if helpful:
            h0 = helpful[0]
            lines.append(
                f"- Recovery Signal: {h0['care']} was followed by a +{h0['avg_condition_delta']} next-day condition delta (avg {h0['avg_next_condition']}/10)."
            )
        if ov.get("total_days"):
            lines.append(
                f"- 14-Day Window ({ov.get('from_date')} to {ov.get('to_date')}): {ov['total_days']} days logged, avg sleep {ov.get('avg_sleep')}h, avg fatigue {ov.get('avg_fatigue')}/10."
            )

    return {
        "question": q,
        "target_symptom": target_sym,
        "answer": "\n".join(lines),
        "total_elapsed_ms": round(t1_ms + t2_ms + t3_ms, 2),
        "trace": trace,
        "matched_episodes": hits,
    }
