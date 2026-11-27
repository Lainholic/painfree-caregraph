"""Relate database connection and graph persistence helpers."""

from __future__ import annotations

import os
import threading
from contextlib import contextmanager
from datetime import date as dt_date, timedelta
from pathlib import Path
from typing import Any, Iterator

import relate

DATA_DIR = Path(__file__).resolve().parents[2] / "data"
SAMPLE_DB_PATH = DATA_DIR / "sample_painfree_care.rl"
DEFAULT_DB_PATH = DATA_DIR / "local_caregraph.rl"
_WRITE_LOCK = threading.Lock()


def get_db_path(db_path: str | Path | None = None) -> Path:
    """Resolve the .rl database path, copying sample DB to local_caregraph.rl on first run."""
    raw = db_path or os.environ.get("CAREGRAPH_DB_PATH") or DEFAULT_DB_PATH
    path = Path(raw)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path == DEFAULT_DB_PATH and not path.exists() and SAMPLE_DB_PATH.exists():
        import shutil
        shutil.copy2(SAMPLE_DB_PATH, path)
    return path


@contextmanager
def open_db(db_path: str | Path | None = None, *, read_only: bool = False) -> Iterator[Any]:
    """Open a Relate connection to a persistent .rl file and close it cleanly."""
    path = get_db_path(db_path)
    if read_only:
        conn = relate.connect(str(path), read_only=True)
        try:
            yield conn
        finally:
            conn.close()
    else:
        with _WRITE_LOCK:
            conn = relate.connect(str(path))
            try:
                yield conn
            finally:
                conn.close()


def run_query(
    conn: Any,
    cypher: str,
    params: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Execute a parameterized Cypher query and return all rows as dicts."""
    cur = conn.cursor()
    cur.execute(cypher, params or {})
    try:
        return [dict(r) for r in cur.fetchall()]
    except Exception:
        return []


def ensure_indexes(conn: Any) -> None:
    """Create Relate 1.3 native FULLTEXT and VECTOR indexes for Episode nodes."""
    from caregraph.parser import EMBEDDING_DIM

    run_query(
        conn,
        "CREATE FULLTEXT INDEX ep_ft IF NOT EXISTS FOR (e:Episode) ON EACH [e.raw_note, e.search_terms]",
    )
    run_query(
        conn,
        (
            "CREATE VECTOR INDEX ep_vec IF NOT EXISTS FOR (e:Episode) ON (e.embedding) "
            f"OPTIONS {{indexConfig: {{`vector.dimensions`: {EMBEDDING_DIM}, `vector.similarity_function`: 'cosine'}}}}"
        ),
    )


def _validate_items(
    symptoms: list[dict[str, Any]] | None,
    triggers: list[dict[str, Any]] | None,
    care_items: list[dict[str, Any]] | None,
    states: list[dict[str, Any]] | None,
    sleep_hours: float | None = None,
    fatigue: int | None = None,
    condition: int | None = None,
) -> None:
    """Validate all structured inputs and numeric bounds upfront to prevent partial writes."""
    if sleep_hours is not None and not (0.0 <= float(sleep_hours) <= 24.0):
        raise ValueError("sleep_hours must be between 0 and 24")
    if fatigue is not None and not (1 <= int(fatigue) <= 10):
        raise ValueError("fatigue must be between 1 and 10")
    if condition is not None and not (1 <= int(condition) <= 10):
        raise ValueError("condition must be between 1 and 10")
    for group_name, items in (
        ("symptoms", symptoms or []),
        ("triggers", triggers or []),
        ("care_items", care_items or []),
        ("states", states or []),
    ):
        for item in items:
            if not isinstance(item, dict) or not isinstance(item.get("name"), str) or not item["name"].strip():
                raise ValueError(f"Invalid item in {group_name}: 'name' is required")
            if group_name == "symptoms" and "severity" in item and item["severity"] is not None:
                sev = int(item["severity"])
                if not (1 <= sev <= 10):
                    raise ValueError("symptom severity must be between 1 and 10")


def log_episode(
    conn: Any,
    *,
    date: str,
    raw_note: str,
    sleep_hours: float | None = None,
    fatigue: int | None = None,
    condition: int | None = None,
    mood: str | None = None,
    symptoms: list[dict[str, Any]] | None = None,
    triggers: list[dict[str, Any]] | None = None,
    care_items: list[dict[str, Any]] | None = None,
    states: list[dict[str, Any]] | None = None,
    tags: list[str] | None = None,
) -> dict[str, Any]:
    """Persist or append to one daily health episode and link exact calendar NEXT_DAY edges."""
    parsed_date = dt_date.fromisoformat(date)
    _validate_items(symptoms, triggers, care_items, states, sleep_hours=sleep_hours, fatigue=fatigue, condition=condition)
    ensure_indexes(conn)

    episode_id = f"ep-{date}"
    existing = run_query(
        conn,
        """
        MATCH (e:Episode {id: $id})
        RETURN e.raw_note AS raw_note,
               e.sleep_hours AS sleep_hours,
               e.fatigue AS fatigue,
               e.condition AS condition,
               e.mood AS mood
        """,
        {"id": episode_id},
    )

    if existing:
        prev = existing[0]
        prev_note = (prev.get("raw_note") or "").strip()
        parts = [p.strip() for p in prev_note.split(" | ") if p.strip()]
        if raw_note and raw_note not in parts:
            parts.append(raw_note)
        merged_note = " | ".join(parts) if parts else raw_note
        final_sleep = sleep_hours if sleep_hours is not None else prev.get("sleep_hours")
        final_fatigue = fatigue if fatigue is not None else prev.get("fatigue")
        final_cond = condition if condition is not None else prev.get("condition")
        final_mood = mood if mood is not None else prev.get("mood")
    else:
        merged_note = raw_note
        final_sleep = sleep_hours
        final_fatigue = fatigue
        final_cond = condition
        final_mood = mood

    from caregraph.parser import build_search_terms, compute_episode_embedding, compute_states

    final_states = (
        compute_states(final_sleep, final_fatigue)
        if (final_sleep is not None or final_fatigue is not None)
        else (states or [])
    )
    search_terms = build_search_terms(
        merged_note,
        symptoms=symptoms,
        triggers=triggers,
        care_items=care_items,
        states=final_states,
        tags=tags,
    )
    embedding = compute_episode_embedding(f"{merged_note} {search_terms}")

    run_query(
        conn,
        """
        MERGE (e:Episode {id: $id})
        SET e.date = $date,
            e.raw_note = $raw_note,
            e.sleep_hours = $sleep_hours,
            e.fatigue = $fatigue,
            e.condition = $condition,
            e.mood = $mood,
            e.search_terms = $search_terms,
            e.embedding = $embedding
        RETURN e.id AS id
        """,
        {
            "id": episode_id,
            "date": date,
            "raw_note": merged_note,
            "sleep_hours": final_sleep,
            "fatigue": final_fatigue,
            "condition": final_cond,
            "mood": final_mood,
            "search_terms": search_terms,
            "embedding": embedding,
        },
    )

    yesterday_id = f"ep-{(parsed_date - timedelta(days=1)).isoformat()}"
    tomorrow_id = f"ep-{(parsed_date + timedelta(days=1)).isoformat()}"

    run_query(
        conn,
        "MATCH (prev:Episode {id: $prev_id}), (curr:Episode {id: $curr_id}) MERGE (prev)-[:NEXT_DAY]->(curr)",
        {"prev_id": yesterday_id, "curr_id": episode_id},
    )
    run_query(
        conn,
        "MATCH (curr:Episode {id: $curr_id}), (nxt:Episode {id: $nxt_id}) MERGE (curr)-[:NEXT_DAY]->(nxt)",
        {"curr_id": episode_id, "nxt_id": tomorrow_id},
    )

    for sym in symptoms or []:
        run_query(
            conn,
            """
            MATCH (e:Episode {id: $ep_id})
            MERGE (s:Symptom {name: $name})
            ON CREATE SET s.category = $category
            MERGE (e)-[r:HAS_SYMPTOM]->(s)
            SET r.severity = $severity
            """,
            {
                "ep_id": episode_id,
                "name": sym["name"].strip(),
                "category": sym.get("category", "General"),
                "severity": int(sym.get("severity", 5)),
            },
        )

    for trig in triggers or []:
        run_query(
            conn,
            """
            MATCH (e:Episode {id: $ep_id})
            MERGE (t:Trigger {name: $name})
            ON CREATE SET t.category = $category
            MERGE (e)-[r:HAS_TRIGGER]->(t)
            SET r.intensity = $intensity
            """,
            {
                "ep_id": episode_id,
                "name": trig["name"].strip(),
                "category": trig.get("category", "Lifestyle"),
                "intensity": trig.get("intensity", "moderate"),
            },
        )

    for care in care_items or []:
        run_query(
            conn,
            """
            MATCH (e:Episode {id: $ep_id})
            MERGE (c:Care {name: $name})
            ON CREATE SET c.kind = $kind
            MERGE (e)-[r:USED_CARE]->(c)
            SET r.note = $note
            """,
            {
                "ep_id": episode_id,
                "name": care["name"].strip(),
                "kind": care.get("kind", "Self-Care"),
                "note": care.get("note", ""),
            },
        )

    for tg in tags or []:
        clean_tg = str(tg).strip()
        if clean_tg:
            run_query(
                conn,
                """
                MATCH (e:Episode {id: $ep_id})
                MERGE (t:Tag {name: $name})
                MERGE (e)-[:HAS_TAG]->(t)
                """,
                {"ep_id": episode_id, "name": clean_tg},
            )

    if final_sleep is not None or final_fatigue is not None or states:
        run_query(
            conn,
            """
            MATCH (e:Episode {id: $ep_id})-[r:HAS_STATE]->(st:State)
            WHERE st.name IN ['Low Sleep (<6h)', 'Good Sleep (>=7.5h)', 'High Fatigue']
            DELETE r
            """,
            {"ep_id": episode_id},
        )
        for st in final_states:
            run_query(
                conn,
                """
                MATCH (e:Episode {id: $ep_id})
                MERGE (st:State {name: $name})
                MERGE (e)-[r:HAS_STATE]->(st)
                SET r.value = $value
                """,
                {
                    "ep_id": episode_id,
                    "name": st["name"].strip(),
                    "value": st.get("value", ""),
                },
            )

    run_query(conn, "MATCH (curr:Episode {id: $cid})-[r:SIMILAR_TO]->() DELETE r", {"cid": episode_id})
    if any(v != 0.0 for v in embedding):
        sim_rows = run_query(
            conn,
            """
            MATCH (p:Episode)
            SEARCH p IN (VECTOR INDEX ep_vec FOR $vec LIMIT 8)
            SCORE AS sc
            WHERE p.date < $date AND sc >= 0.72
            RETURN p.id AS id, round(sc * 1000) / 1000 AS score
            ORDER BY sc DESC
            LIMIT 1
            """,
            {"vec": embedding, "date": date},
        )
        if sim_rows:
            run_query(
                conn,
                "MATCH (curr:Episode {id: $cid}), (past:Episode {id: $pid}) MERGE (curr)-[r:SIMILAR_TO]->(past) SET r.score = $sc",
                {"cid": episode_id, "pid": sim_rows[0]["id"], "sc": sim_rows[0]["score"]},
            )

    return {
        "episode_id": episode_id,
        "date": date,
        "raw_note": merged_note,
        "sleep_hours": final_sleep,
        "fatigue": final_fatigue,
        "condition": final_cond,
        "mood": final_mood,
        "symptoms": symptoms or [],
        "triggers": triggers or [],
        "care_items": care_items or [],
        "states": final_states,
        "tags": tags or [],
    }
