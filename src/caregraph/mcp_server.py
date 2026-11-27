"""Local MCP (Model Context Protocol) server for PainFree CareGraph (.rl)."""

from __future__ import annotations

import json
from datetime import date as dt_date

from mcp.server.mcpserver import MCPServer

from caregraph.db import log_episode, open_db, run_query
from caregraph.parser import parse_journal_entry
from caregraph.queries import (
    ask_caregraph,
    check_care_interactions,
    get_doctor_brief,
    list_symptoms,
    search_episodes,
    trace_symptom_patterns,
)

mcp = MCPServer("PainFree CareGraph")


@mcp.tool()
def log_health_entry(note: str, date: str | None = None) -> str:
    """Parse a free-text EN/KO health journal note and persist it to local_caregraph.rl."""
    entry_date = date or dt_date.today().isoformat()
    parsed = parse_journal_entry(note)
    with open_db() as conn:
        result = log_episode(
            conn,
            date=entry_date,
            raw_note=note,
            sleep_hours=parsed["sleep_hours"],
            fatigue=parsed["fatigue"],
            condition=parsed["condition"],
            symptoms=parsed["symptoms"],
            triggers=parsed["triggers"],
            care_items=parsed["care_items"],
            states=parsed["states"],
            tags=parsed["tags"],
        )
        cautions = check_care_interactions(conn)
    return json.dumps({"logged": result, "active_cautions": cautions}, ensure_ascii=False, indent=2)


@mcp.tool()
def search_health_memory(query: str, limit: int = 10) -> str:
    """Search episodes via Relate 1.3 native FULLTEXT + VECTOR hybrid search."""
    with open_db(read_only=True) as conn:
        rows = search_episodes(conn, query, limit=limit)
    return json.dumps(rows, ensure_ascii=False, indent=2, default=str)


@mcp.tool()
def ask_caregraph_agent(question: str) -> str:
    """Answer a natural-language EN/KO health question with a 3-step Relate Cypher trace."""
    with open_db(read_only=True) as conn:
        res = ask_caregraph(conn, question)
    return json.dumps(res, ensure_ascii=False, indent=2, default=str)


@mcp.tool()
def get_recorded_symptoms() -> str:
    """List all symptoms recorded in the Relate graph with counts and severity."""
    with open_db(read_only=True) as conn:
        rows = list_symptoms(conn)
    return json.dumps(rows, ensure_ascii=False, indent=2, default=str)


@mcp.tool()
def trace_symptom(symptom_name: str) -> str:
    """Trace multi-hop same-day and prior-day triggers for a symptom (e.g. Tinnitus)."""
    with open_db(read_only=True) as conn:
        res = trace_symptom_patterns(conn, symptom_name)
    return json.dumps(res, ensure_ascii=False, indent=2)


@mcp.tool()
def check_cautions() -> str:
    """Check graph paths where logged medications/care have CAUTION_WITH edges to symptoms."""
    with open_db(read_only=True) as conn:
        res = check_care_interactions(conn)
    return json.dumps(res, ensure_ascii=False, indent=2)


@mcp.tool()
def doctor_brief(days: int = 14) -> str:
    """Generate a clinician-ready health summary for the last N calendar days."""
    with open_db(read_only=True) as conn:
        res = get_doctor_brief(conn, limit_days=days)
    return json.dumps(res, ensure_ascii=False, indent=2)


@mcp.tool()
def run_readonly_cypher(cypher: str) -> str:
    """Run a read-only Cypher query against local_caregraph.rl (enforced at Relate engine level)."""
    try:
        with open_db(read_only=True) as conn:
            rows = run_query(conn, cypher)[:100]
        return json.dumps(rows, ensure_ascii=False, indent=2, default=str)
    except Exception as exc:
        return json.dumps({"error": str(exc)}, ensure_ascii=False)


if __name__ == "__main__":
    mcp.run()
