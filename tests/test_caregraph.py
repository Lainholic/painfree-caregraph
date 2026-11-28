"""Tests for Relate .rl persistence, native indexes, bilingual parsing, and multi-hop reasoning."""

import json
from pathlib import Path

import pytest

from caregraph.db import log_episode, open_db, run_query
from caregraph.mcp_server import ask_caregraph_agent, run_readonly_cypher, search_health_memory
from caregraph.parser import normalize_painfree_records, parse_journal_entry, parse_journal_with_optional_ai
from caregraph.queries import (
    ask_caregraph,
    check_care_interactions,
    get_doctor_brief,
    get_graph_snapshot,
    search_episodes,
    trace_symptom_patterns,
)
from caregraph.seed import seed_database


def test_bilingual_parser_negation_tags_and_korean_particles():
    parsed = parse_journal_entry(
        "어제 수면 4.5시간, 커피 마시고 야근, 이명 8/10, 피로 8/10, 이부프로펜 복용 #손목저림 #good_morning"
    )
    assert parsed["sleep_hours"] == 4.5
    assert parsed["fatigue"] == 8
    sym_names = {s["name"] for s in parsed["symptoms"]}
    assert "Tinnitus" in sym_names
    assert "손목저림" not in sym_names
    assert "good morning" not in sym_names
    assert set(parsed["tags"]) == {"손목저림", "good morning"}

    spaced_ko = parse_journal_entry("귀 울림 7/10, 비가 와서 머리가 아픔, 술을 마셨는데 속이 쓰림")
    assert {"Tinnitus", "Headache", "Indigestion"}.issubset({s["name"] for s in spaced_ko["symptoms"]})
    assert {"Rain / Low Pressure", "Alcohol"}.issubset({t["name"] for t in spaced_ko["triggers"]})

    edge = parse_journal_entry("Headache 10h, slept 8h, brain fog, no dizziness, did not take ibuprofen")
    assert {s["name"] for s in edge["symptoms"]} == {"Headache", "Brain Fog"}
    headache = next(s for s in edge["symptoms"] if s["name"] == "Headache")
    assert headache["severity"] == 6
    assert edge["triggers"] == []
    assert edge["care_items"] == []

    ko_edge = parse_journal_entry("수술 준비 중, 이명은 없고, 이부프로펜은 복용 안 함")
    assert ko_edge["symptoms"] == []
    assert ko_edge["triggers"] == []
    assert ko_edge["care_items"] == []


def test_optional_ai_reports_missing_key_honestly(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    res = parse_journal_with_optional_ai("Slept 5h, tinnitus 7/10", use_ai=True)
    assert res["ai_status"] == "no_api_key"
    disabled = parse_journal_with_optional_ai("Slept 5h, tinnitus 7/10", use_ai=False)
    assert disabled["ai_status"] == "disabled"

    monkeypatch.setenv("GEMINI_API_KEY", "dummy-test-only")
    monkeypatch.setenv("CAREGRAPH_GEMINI_MODEL", "../bad/path")
    bad_model = parse_journal_with_optional_ai("Slept 5h, tinnitus 7/10", use_ai=True)
    assert bad_model["ai_status"] == "invalid_model"


def test_same_day_merge_state_preservation_and_atomic_validation(tmp_path: Path):
    db_file = tmp_path / "merge_care.rl"
    with open_db(db_file) as conn:
        log_episode(conn, date="2026-11-20", raw_note="Note A", sleep_hours=4.5, fatigue=8, condition=4, mood="Low")
        log_episode(conn, date="2026-11-20", raw_note="Note B")
        res = log_episode(conn, date="2026-11-20", raw_note="Note B")
        assert res["raw_note"] == "Note A | Note B"
        assert res["sleep_hours"] == 4.5
        assert res["condition"] == 4
        assert res["mood"] == "Low"
        assert any(s["name"] == "Low Sleep (<6h)" for s in res["states"])

        with pytest.raises(ValueError):
            log_episode(
                conn,
                date="2026-11-21",
                raw_note="Bad entry",
                symptoms=[{"name": "Headache", "severity": 4}, {"name": "Tinnitus", "severity": 99}],
            )
        rows = run_query(conn, "MATCH (e:Episode {date: '2026-11-21'}) RETURN e.id AS id")
        assert rows == []


def test_persistent_rl_native_indexes_multihop_and_readonly_mcp(tmp_path: Path, monkeypatch):
    db_file = tmp_path / "test_care.rl"
    seed_database(db_file, reset=True)
    assert db_file.exists() and db_file.stat().st_size > 0

    with open_db(db_file) as conn:
        p_far = parse_journal_entry("Slept 4.0h, coffee, tinnitus 9/10, #eye_twitch")
        log_episode(
            conn,
            date="2026-12-20",
            raw_note="Slept 4.0h, coffee, tinnitus 9/10, #eye_twitch",
            sleep_hours=4.0,
            fatigue=8,
            condition=4,
            symptoms=p_far["symptoms"],
            triggers=p_far["triggers"],
            care_items=p_far["care_items"],
            states=p_far["states"],
            tags=p_far["tags"],
        )

    with open_db(db_file, read_only=True) as conn:
        idx_names = {r["name"] for r in run_query(conn, "SHOW INDEXES")}
        assert {"ep_ft", "ep_vec"}.issubset(idx_names)

        # Ensure #good_morning is a :Tag, never a :Symptom
        sym_names = {r["name"] for r in run_query(conn, "MATCH (s:Symptom) RETURN s.name AS name")}
        assert "good morning" not in sym_names

        patterns = trace_symptom_patterns(conn, "Tinnitus")
        assert len(patterns["same_day_triggers"]) >= 1
        assert patterns["low_sleep_next_day"]["hits"] >= 1
        assert patterns["sleep_risk_comparison"]["low_sleep_rate_pct"] is not None
        assert patterns["sleep_risk_comparison"]["normal_sleep_rate_pct"] is not None
        assert len(patterns["helpful_care"]) >= 1
        for path_str in patterns["low_sleep_next_day"]["evidence"]:
            assert "2026-12-20" not in path_str

        cautions = check_care_interactions(conn)
        assert any(c["care_item"] == "Ibuprofen (NSAID)" and c["symptom"] == "Indigestion" for c in cautions)
        assert any(c["care_item"] == "Caffeine" and c["symptom"] == "Tinnitus" for c in cautions)

        snap = get_graph_snapshot(conn, "Tinnitus")
        assert any(n["type"] == "Episode" and n.get("role") == "curr" for n in snap["nodes"])
        assert any(e["kind"] == "NEXT_DAY" for e in snap["edges"])

        # Doctor brief must only include support programs matching symptoms in the 14-day window (2026-12-20 has only Tinnitus)
        brief = get_doctor_brief(conn, limit_days=14)
        assert brief["overview"]["from_date"] >= "2026-12-07"
        assert set(p["symptom"] for p in brief["support_programs"]) == {"Tinnitus"}
        assert any(p["region"] == "US" and (p.get("url") or "").startswith("https://") for p in brief["support_programs"])
        assert any(p["region"] == "KR" and (p.get("url") or "").startswith("https://") for p in brief["support_programs"])

    monkeypatch.setenv("CAREGRAPH_DB_PATH", str(db_file))
    ro_rows = json.loads(run_readonly_cypher("MATCH (t:Tag {name: 'eye twitch'}) RETURN t.name AS name"))
    assert ro_rows == [{"name": "eye twitch"}]

    node_rows = json.loads(run_readonly_cypher("MATCH (e:Episode) RETURN e LIMIT 1"))
    assert len(node_rows) == 1 and "e" in node_rows[0]

    blocked = json.loads(run_readonly_cypher("CREATE (x:Test {name: 'hack'}) RETURN x"))
    assert "error" in blocked

    mem_hits = json.loads(search_health_memory("귀 울림"))
    assert len(mem_hits) >= 1
    assert any("vector" in h.get("match_sources", []) or "fulltext" in h.get("match_sources", []) for h in mem_hits)


def test_painfree_import_and_episode_search(tmp_path: Path):
    records = normalize_painfree_records([
        {"date": "2026-11-26", "area": "Right Wrist", "severity": 6, "note": "Slept 5h, took magnesium", "sleep_hours": 5.0}
    ])
    assert len(records) == 1
    db_file = tmp_path / "pf_import.rl"
    with open_db(db_file) as conn:
        log_episode(conn, **records[0])
    with open_db(db_file, read_only=True) as conn:
        hits = search_episodes(conn, "wrist")
        assert len(hits) == 1
        assert "Right Wrist" in hits[0]["symptoms"]


def test_native_hybrid_search_and_zero_false_positives(tmp_path: Path):
    db_file = tmp_path / "sim_care.rl"
    with open_db(db_file) as conn:
        log_episode(conn, date="2026-11-20", raw_note="Ear ringing 8/10 after low sleep", symptoms=[{"name": "Tinnitus", "severity": 8}])
        log_episode(conn, date="2026-11-25", raw_note="귀에서 삐 소리가 심하고 귀가 먹먹함", symptoms=[{"name": "Tinnitus", "severity": 7}])
    with open_db(db_file, read_only=True) as conn:
        hits = search_episodes(conn, "귀 울림")
        assert len(hits) == 2
        assert any("vector" in h["match_sources"] for h in hits)

        # Unrelated Korean sentence containing single-char substrings (목, 속, 위, 귀) must yield 0 false positives
        fp = search_episodes(conn, "목요일 약속 위치 복귀")
        assert fp == []
        # Even "귀가" must NOT falsely match English-only tinnitus episode via search_terms pollution
        fp_en = search_episodes(conn, "귀가")
        assert all(h["date"] != "2026-11-20" for h in fp_en)


def test_painfree_validation_rejects_bad_date_and_severity():
    with pytest.raises(ValueError):
        normalize_painfree_records([{"date": "bad-date", "area": "Neck", "severity": 5}])
    with pytest.raises(ValueError):
        normalize_painfree_records([{"date": "2026-11-26", "area": "Neck", "severity": 15}])


def test_web_http_endpoints(tmp_path: Path, monkeypatch):
    import threading
    import urllib.error
    import urllib.request
    from http.server import ThreadingHTTPServer
    from caregraph.web import CareGraphHandler

    db_file = tmp_path / "web_test.rl"
    seed_database(db_file, reset=True)
    monkeypatch.setenv("CAREGRAPH_DB_PATH", str(db_file))

    server = ThreadingHTTPServer(("127.0.0.1", 0), CareGraphHandler)
    port = server.server_address[1]
    th = threading.Thread(target=server.serve_forever, daemon=True)
    th.start()
    try:
        # 1. /api/log with string "false" must NOT trigger AI and must return 201 + ai_status
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/log",
            data=json.dumps({"date": "2026-11-28", "note": "Slept 5h, tinnitus 7/10", "use_ai": "false", "mood": "Low"}).encode(),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            assert resp.status == 201
            body = json.loads(resp.read().decode("utf-8"))
            assert body["ai_status"] == "disabled"
            assert body["logged"]["mood"] == "Low"

        # 2. /api/state returns 30 episodes for full heatmap
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state", timeout=5) as st_resp:
            st = json.loads(st_resp.read().decode("utf-8"))
            assert len(st["episodes"]) == 30

        # 2b. /api/ask returns 3-step Cypher trace and grounded answer
        ask_req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/ask",
            data=json.dumps({"question": "Why did my tinnitus spike? Is ibuprofen safe?"}).encode(),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(ask_req, timeout=5) as ask_resp:
            assert ask_resp.status == 200
            ask_body = json.loads(ask_resp.read().decode("utf-8"))
            assert ask_body["target_symptom"] == "Tinnitus"
            assert len(ask_body["trace"]) == 3
            assert "CAUTION_WITH" in ask_body["answer"]

        # 2c. MCP ask_caregraph_agent supports Korean queries
        ko_agent = json.loads(ask_caregraph_agent("이번 주 귀 울림 원인과 이부프로펜 주의점 알려줘"))
        assert ko_agent["target_symptom"] == "Tinnitus"
        assert "수면 인과" in ko_agent["answer"]
        assert len(ko_agent["trace"]) == 3

        # 3. /api/import-painfree with scalar JSON 5 must return 400
        bad_pf = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/import-painfree",
            data=b"5",
            headers={"Content-Type": "application/json"},
        )
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(bad_pf, timeout=5)
        assert exc.value.code == 400

        # 4. /api/import-rl without Origin or with spoofed DNS-rebinding Host/Origin must return 403
        no_orig = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/import-rl",
            data=db_file.read_bytes(),
        )
        with pytest.raises(urllib.error.HTTPError) as exc2:
            urllib.request.urlopen(no_orig, timeout=5)
        assert exc2.value.code == 403

        rebind = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/import-rl",
            data=db_file.read_bytes(),
            headers={"Host": f"attacker.example:{port}", "Origin": f"http://attacker.example:{port}"},
        )
        with pytest.raises(urllib.error.HTTPError) as exc_rb:
            urllib.request.urlopen(rebind, timeout=5)
        assert exc_rb.value.code == 403

        # 4b. Non-object JSON or non-string fields on /api/ask and /api/log must return clean 400
        for ep, body_bytes in [
            ("/api/ask", b"[]"),
            ("/api/ask", json.dumps({"question": 123}).encode()),
            ("/api/log", b"[]"),
            ("/api/log", json.dumps({"note": ["bad"]}).encode()),
        ]:
            bad_req = urllib.request.Request(
                f"http://127.0.0.1:{port}{ep}",
                data=body_bytes,
                headers={"Content-Type": "application/json"},
            )
            with pytest.raises(urllib.error.HTTPError) as exc_bad:
                urllib.request.urlopen(bad_req, timeout=5)
            assert exc_bad.value.code == 400

        # 5. /api/import-rl with valid local Origin must return 200 and create .bak
        ok_rl = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/import-rl",
            data=db_file.read_bytes(),
            headers={"Origin": f"http://127.0.0.1:{port}"},
        )
        with urllib.request.urlopen(ok_rl, timeout=5) as resp2:
            assert resp2.status == 200
            assert (tmp_path / "web_test.rl.bak").exists()
    finally:
        server.shutdown()
        server.server_close()
