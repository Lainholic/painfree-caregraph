# PainFree CareGraph

**Local-First Personal Health Journal & Multi-Hop Memory Graph powered by [Relate](https://github.com/relatedb/relate) (`relatedb/relate` v1.3.0)**

PainFree CareGraph turns 10-second daily health check-ins (sleep, fatigue, condition, tinnitus, headache, neck/back pain, indigestion, triggers, medications, supplements, and `#tags`) into a single local `.rl` graph database. It runs **100% locally** via embedded Relate + MCP + Web UI, and also ships a **zero-install browser demo** powered by `@relate/relate-wasm`.

- **Zero-Install Live Demo (GitHub Pages / Relate WASM):** `https://lainholic.github.io/painfree-caregraph/` (or open `/wasm` locally)

## Why a Graph Database (Relate)?

Flat health logs and isolated vector chunks miss delayed causal chains across days. PainFree CareGraph models each day as an `:Episode` connected via exact calendar `[:NEXT_DAY]` edges, typed `:Symptom` / `:Trigger` / `:State` / `:Care` / `:Tag` nodes, `[:CAUTION_WITH]` safety paths, and vector-matched `[:SIMILAR_TO]` edges:

- **Delayed Trigger Tracing:** `(Trigger)<-[:HAS_TRIGGER]-(prev)-[:NEXT_DAY]->(curr)-[:HAS_SYMPTOM]->(Symptom)`
- **Sleep Risk Contrast:** Compares next-day symptom probability after `<6h` sleep vs `>=6h` sleep directly in Cypher
- **Recovery Pattern Analysis:** Aggregates next-day condition delta after `:Care` items (e.g., Magnesium, Rest, Physical Therapy)
- **Bilingual Native Hybrid Search:** Combines Relate 1.3 `CREATE FULLTEXT INDEX` + `CREATE VECTOR INDEX` + Cypher 25 `SEARCH` for EN/KO queries without external servers

## Live Screenshots

| 30-Day Heatmap & Multi-Hop Insights | Ask CareGraph Agent (3-Step Relate Cypher Trace) |
|---|---|
| ![Dashboard & Insights](docs/screenshots/01_dashboard_insights.png) | ![Ask CareGraph Agent](docs/screenshots/02_agent_cypher_trace.png) |

**Zero-Install Browser WASM Demo (`docs/index.html`) with Live Cypher Playground:**

![Browser WASM Demo & Cypher Playground](docs/screenshots/03_wasm_cypher_playground.png)

## Architecture

```
+--------------------------------------------+
|  Interactive Web UI (web/index.html)       |  <-- Zero-XSS DOM, 30-day Heatmap, Bezier SVG Graph
|  Zero-Backend WASM UI (docs/index.html)    |  <-- @relate/relate-wasm@1.3.0 in browser
+--------------------------------------------+
                    | HTTP (127.0.0.1:8787)
                    v
+--------------------------------------------+      +-----------------------------------+
| CareGraph Engine (src/caregraph/*.py)      | <--> | Local MCP Server (stdio)          |
|  - Bilingual EN/KO Parser & Negation Guard |      | - log_health_entry                |
|  - Relate FULLTEXT + VECTOR Hybrid SEARCH  |      | - search_health_memory            |
|  - Multi-Hop NEXT_DAY & Recovery Cypher    |      | - trace_symptom / check_cautions  |
|  - 14-Day Clinician Doctor Brief           |      | - doctor_brief / readonly_cypher  |
+--------------------------------------------+      +-----------------------------------+
                    |
                    v
   [ data/local_caregraph.rl ]  (auto-seeded from committed data/sample_painfree_care.rl)
```

## Quick Start

### Windows (PowerShell)
```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pip install -e .

# 1. Run automated test suite
.\.venv\Scripts\python.exe -m pytest -v

# 2. Launch the interactive Web UI (http://127.0.0.1:8787 and /wasm)
.\.venv\Scripts\python.exe -m caregraph.web

# 3. (Optional) Refresh the committed 30-day sample .rl graph
.\.venv\Scripts\python.exe -m caregraph.seed

# 4. Run the local MCP server (stdio)
.\.venv\Scripts\python.exe -m caregraph.mcp_server
```

### macOS / Linux
```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/pip install -e .
.venv/bin/pytest -v
.venv/bin/python -m caregraph.web
```

## MCP Client Configuration (Claude Desktop / Cursor)

```json
{
  "mcpServers": {
    "painfree-caregraph": {
      "command": "/path/to/painfree-caregraph/.venv/bin/python",
      "args": ["-m", "caregraph.mcp_server"]
    }
  }
}
```

**Exposed MCP Tools:**
1. `log_health_entry(note, date?)` — Parse EN/KO free-text note and persist to `.rl`
2. `search_health_memory(query, limit?)` — Hybrid `FULLTEXT` + `VECTOR` `SEARCH` over health episodes
3. `ask_caregraph_agent(question)` — Answer EN/KO natural-language health questions with a 3-step Relate Cypher trace (`SEARCH` -> `NEXT_DAY` -> `CAUTION_WITH`)
4. `get_recorded_symptoms()` — List recorded symptoms with episode counts and severity stats
5. `trace_symptom(symptom_name)` — Multi-hop same-day, prior-day, sleep-contrast, and care-recovery insights
6. `check_cautions()` — Detect `CAUTION_WITH` medication/trigger interaction paths within a realistic window
7. `doctor_brief(days?)` — Clinician-ready summary scoped to the active calendar window
8. `run_readonly_cypher(cypher)` — Arbitrary Cypher execution protected by Relate engine-level `read_only=True`

## Tech Stack Statement

- **Relate Capabilities Used (`relate-db` v1.3.0 & `@relate/relate-wasm` v1.3.0):**
  - Single-file `.rl` persistent storage (`data/sample_painfree_care.rl` + local `data/local_caregraph.rl`)
  - Native `CREATE FULLTEXT INDEX` (`fulltext-2.0`) and `CREATE VECTOR INDEX` (`vector-2026.08`, 32-dim cosine) queried via Cypher 25 `SEARCH`
  - Engine-level `read_only=True` connections for Web GET handlers and `run_readonly_cypher`
  - Multi-hop temporal & causal traversals (`NEXT_DAY`, `CAUTION_WITH`, `SIMILAR_TO`, `ELIGIBLE_INFO`)
  - Browser-side WebAssembly graph execution (`docs/index.html` / `/wasm`)
- **Third-Party Libraries:** Python standard library (`http.server`, `re`, `json`, `urllib`), `mcp` (Model Context Protocol Python SDK), `pytest`
- **AI Tools:** Fully functional **100% offline with zero API keys** using deterministic EN/KO parsing and local 32-dim concept embeddings. Optional opt-in Gemini REST extraction (`GEMINI_API_KEY`, default model `gemini-4-hydrogen`, configurable via `CAREGRAPH_GEMINI_MODEL`) is triggered **only** when the user explicitly checks `Use Gemini AI` in the UI.

## Environment Variables

- `CAREGRAPH_DB_PATH`: Override the `.rl` database file path (defaults to `data/local_caregraph.rl`)
- `GEMINI_API_KEY`: Optional key used only when explicitly opted in via the UI checkbox
- `CAREGRAPH_GEMINI_MODEL`: Optional Gemini model override (defaults to `gemini-4-hydrogen`)

## License

MIT License — see [LICENSE](LICENSE).
