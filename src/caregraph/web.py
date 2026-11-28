"""Lightweight local HTTP server for PainFree CareGraph Web UI."""

from __future__ import annotations

import json
import os
import tempfile
from datetime import date as dt_date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import relate

from caregraph.db import _WRITE_LOCK, _validate_items, get_db_path, log_episode, open_db
from caregraph.parser import (
    compute_states,
    normalize_painfree_records,
    parse_journal_with_optional_ai,
)
from caregraph.queries import (
    ask_caregraph,
    check_care_interactions,
    get_doctor_brief,
    get_graph_snapshot,
    get_recent_episodes,
    list_symptoms,
    search_episodes,
    trace_symptom_patterns,
)

WEB_DIR = Path(__file__).resolve().parents[2] / "web"
MAX_BODY_BYTES = 10485760  # 10MB


class CareGraphHandler(BaseHTTPRequestHandler):
    """Serve static Web UI and JSON/binary endpoints backed by painfree_care.rl."""

    def _send_json(self, payload: object, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, html_path: Path) -> None:
        data = html_path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path in ("/", "/index.html"):
            self._send_html(WEB_DIR / "index.html")
            return
        if parsed.path in ("/wasm", "/wasm.html"):
            self._send_html(WEB_DIR / "wasm.html")
            return

        if parsed.path == "/api/export-rl":
            try:
                db_file = get_db_path()
                data = db_file.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Disposition", f'attachment; filename="{db_file.name}"')
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except Exception as exc:
                self._send_json({"error": str(exc)}, status=503)
            return

        if parsed.path == "/api/search":
            qs = parse_qs(parsed.query)
            q = qs.get("q", [""])[0]
            try:
                with open_db(read_only=True) as conn:
                    self._send_json({"query": q, "results": search_episodes(conn, q)})
            except Exception as exc:
                self._send_json({"error": str(exc)}, status=503)
            return

        if parsed.path == "/api/state":
            qs = parse_qs(parsed.query)
            selected = qs.get("symptom", ["Tinnitus"])[0]
            try:
                with open_db(read_only=True) as conn:
                    payload = {
                        "symptoms": list_symptoms(conn),
                        "patterns": trace_symptom_patterns(conn, selected),
                        "cautions": check_care_interactions(conn),
                        "brief": get_doctor_brief(conn, limit_days=14),
                        "episodes": get_recent_episodes(conn, limit=30),
                        "graph": get_graph_snapshot(conn, symptom_name=selected),
                    }
                self._send_json(payload)
            except Exception as exc:
                self._send_json({"error": str(exc)}, status=503)
            return

        self._send_json({"error": "Not found"}, status=404)

    def do_POST(self) -> None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except (TypeError, ValueError):
            self._send_json({"error": "Invalid Content-Length header"}, status=400)
            return
        if length <= 0 or length > MAX_BODY_BYTES:
            self._send_json({"error": "Invalid request body size"}, status=400)
            return

        if self.path == "/api/import-rl":
            port = self.server.server_port
            host = (self.headers.get("Host") or "").strip().lower()
            origin = (self.headers.get("Origin") or "").strip().lower()
            allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
            allowed_origins = {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}
            if host not in allowed_hosts or not origin or origin not in allowed_origins:
                # Drain small unread payloads (<=256KB) so HTTP clients receive 403 cleanly without TCP RST
                if length <= 262144:
                    self.rfile.read(length)
                self.close_connection = True
                self._send_json({"error": "Forbidden or missing local Origin"}, status=403)
                return
            raw_bytes = self.rfile.read(length)
            tmp_path = None
            target = get_db_path()
            try:
                with tempfile.NamedTemporaryFile(dir=target.parent, suffix=".rl", delete=False) as tf:
                    tf.write(raw_bytes)
                    tmp_path = tf.name
                vconn = relate.connect(tmp_path, read_only=True)
                try:
                    cur = vconn.cursor()
                    cur.execute("MATCH (e:Episode) WHERE e.id IS NOT NULL AND e.date IS NOT NULL RETURN count(e) AS ep_cnt")
                    ep_cnt = cur.fetchone()["ep_cnt"]
                    cur.execute("MATCH (e:Episode)-[:HAS_SYMPTOM|HAS_TRIGGER|USED_CARE|HAS_STATE]->() RETURN count(e) AS rel_cnt")
                    rel_cnt = cur.fetchone()["rel_cnt"]
                    if ep_cnt < 1 or rel_cnt < 1:
                        raise ValueError("Uploaded .rl has no valid CareGraph Episode relationships")
                finally:
                    vconn.close()
                with _WRITE_LOCK:
                    if target.exists():
                        import shutil
                        shutil.copy2(target, str(target) + ".bak")
                    os.replace(tmp_path, target)
                    tmp_path = None
                self._send_json({"ok": True, "episodes": ep_cnt}, status=200)
            except Exception as exc:
                self._send_json({"error": f"Invalid .rl file: {exc}"}, status=400)
            finally:
                if tmp_path and os.path.exists(tmp_path):
                    os.remove(tmp_path)
            return

        ctype = self.headers.get("Content-Type", "")
        if "application/json" not in ctype.lower():
            self._send_json({"error": "Content-Type must be application/json"}, status=415)
            return

        try:
            data = json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:
            self._send_json({"error": "Malformed JSON payload"}, status=400)
            return

        if self.path == "/api/import-painfree":
            try:
                records = normalize_painfree_records(data)
                if not records:
                    self._send_json({"error": "No valid PainFree records found"}, status=400)
                    return
                for rec in records:
                    _validate_items(
                        rec.get("symptoms"), rec.get("triggers"), rec.get("care_items"), rec.get("states"),
                        sleep_hours=rec.get("sleep_hours"), fatigue=rec.get("fatigue"), condition=rec.get("condition"),
                    )
                with open_db() as conn:
                    for rec in records:
                        log_episode(conn, **rec)
                self._send_json({"ok": True, "imported": len(records)}, status=201)
            except ValueError as exc:
                self._send_json({"error": str(exc)}, status=400)
            except Exception as exc:
                self._send_json({"error": str(exc)}, status=503)
            return

        if self.path == "/api/ask":
            if not isinstance(data, dict):
                self._send_json({"error": "JSON body must be an object"}, status=400)
                return
            raw_q = data.get("question")
            if raw_q is not None and not isinstance(raw_q, str):
                self._send_json({"error": "question must be a string"}, status=400)
                return
            q = (raw_q or "").strip()
            if not q:
                self._send_json({"error": "question is required"}, status=400)
                return
            try:
                with open_db(read_only=True) as conn:
                    self._send_json(ask_caregraph(conn, q), status=200)
            except ValueError as exc:
                self._send_json({"error": str(exc)}, status=400)
            except Exception as exc:
                self._send_json({"error": str(exc)}, status=503)
            return

        if self.path != "/api/log":
            self._send_json({"error": "Not found"}, status=404)
            return

        if not isinstance(data, dict):
            self._send_json({"error": "JSON body must be an object"}, status=400)
            return

        for field in ("note", "date", "mood"):
            if data.get(field) is not None and not isinstance(data.get(field), str):
                self._send_json({"error": f"{field} must be a string"}, status=400)
                return

        note = (data.get("note") or "").strip()
        if not note:
            self._send_json({"error": "note is required"}, status=400)
            return

        entry_date = (data.get("date") or dt_date.today().isoformat()).strip()
        parsed = parse_journal_with_optional_ai(note, use_ai=(data.get("use_ai") is True))
        try:
            sleep_h = float(data["sleep_hours"]) if data.get("sleep_hours") is not None else parsed["sleep_hours"]
            fatigue = int(data["fatigue"]) if data.get("fatigue") is not None else parsed["fatigue"]
            condition = int(data["condition"]) if data.get("condition") is not None else parsed["condition"]
        except (TypeError, ValueError):
            self._send_json({"error": "sleep_hours, fatigue, and condition must be numeric"}, status=400)
            return

        states = compute_states(sleep_h, fatigue)
        mood = (data.get("mood") or "").strip() or None

        try:
            with open_db() as conn:
                res = log_episode(
                    conn,
                    date=entry_date,
                    raw_note=note,
                    sleep_hours=sleep_h,
                    fatigue=fatigue,
                    condition=condition,
                    mood=mood,
                    symptoms=parsed["symptoms"],
                    triggers=parsed["triggers"],
                    care_items=parsed["care_items"],
                    states=states,
                    tags=parsed["tags"],
                )
            self._send_json({"ok": True, "logged": res, "ai_status": parsed.get("ai_status", "disabled")}, status=201)
        except ValueError as exc:
            self._send_json({"error": str(exc)}, status=400)
        except Exception as exc:
            self._send_json({"error": str(exc)}, status=503)

    def log_message(self, format: str, *args: object) -> None:
        return


def main(host: str = "127.0.0.1", port: int = 8787) -> None:
    server = ThreadingHTTPServer((host, port), CareGraphHandler)
    print(f"PainFree CareGraph UI running at http://{host}:{port}")
    server.serve_forever()


if __name__ == "__main__":
    main()
