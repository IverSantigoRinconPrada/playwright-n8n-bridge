# playwright-n8n-bridge

<!-- mcp-name: io.github.IverSantigoRinconPrada/playwright-n8n-bridge -->

[![CI](https://github.com/IverSantigoRinconPrada/playwright-n8n-bridge/actions/workflows/ci.yml/badge.svg)](https://github.com/IverSantigoRinconPrada/playwright-n8n-bridge/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.10%2B-blue)
![License](https://img.shields.io/badge/license-MIT-green)
![Version](https://img.shields.io/badge/version-0.1.0-orange)
![n8n workflows](https://img.shields.io/badge/n8n%20workflows-included-blueviolet)

> Resilient browser automation meets n8n: a Playwright/Python worker behind a lightweight SQLite webhook bridge — idempotent jobs, deterministic extraction, and Excel/JSON reports ready for the next workflow node.

Custom Python automation scripts and resilient browser bots (Playwright) wired
into **n8n** workflows: schedule a trigger, let the bridge scrape and clean,
branch on `status`, and deliver an Excel report to email/Slack — without
re-implementing retries, headers or duplicate protection in every workflow.

## Architecture

```mermaid
flowchart LR
    subgraph n8n["n8n"]
        TRG[Schedule / Webhook Trigger]
        HR[HTTP Request node]
        IFOK{IF status = succeeded}
        OUT[Export to Excel · Gmail · Slack]
        TRG --> HR --> IFOK --> OUT
    end
    HR -->|POST /webhooks/n8n| BRIDGE[Webhook Bridge<br/>webhook_server.py]
    BRIDGE --> WORKER[Playwright / Python Worker<br/>browser_worker.py · extractor.py]
    WORKER --> STORE[(SQLite Idempotency Store<br/>job_store.py)]
    STORE --> RPT[Excel / JSON Output<br/>Job_Summary + Table_N]
    RPT -->|result JSON| HR
```

## Features

| Feature | Description |
|---|---|
| Resilient browser worker | Exponential-backoff retries (3 attempts, `0.5s · 2^(n-1)`, jitter 20% seeded by `task_id`, capped at 60s), bounded concurrency, deterministic User-Agent rotation |
| Deterministic extraction | Tables, forms, JSON-LD, links and title from HTML — stdlib parser, identical output offline or in-browser |
| Failure evidence | On final failure: error JSON + captured page HTML saved under `evidence/` |
| n8n webhook bridge | Stdlib HTTP server (`POST /webhooks/n8n`) returning clean JSON for the next node; `?async=1` enqueues only |
| SQLite idempotency | `job_id` primary key: n8n retries replay the stored result instead of re-scraping |
| Clean reports | `.xlsx` (`Job_Summary` + `Table_1…N`) or `.csv` per job, ready for Excel/Email/Slack |
| 2 ready n8n templates | Importable workflows in `workflows/` (competitor monitor + scheduled Excel report) |
| FastMCP + Agent Skill | MCP tools (`run_job`, `list_jobs`, `export_report`) and a `SKILL.md` for coding agents |
| 100% offline demo | Local sample page → SQLite job → Excel report, no network, no browser download |

## Quick Start

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate   |   macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
pip install -e .
playwright install chromium        # once, for real http(s) browsing (not needed for the offline demo)
```

### Offline demo (no internet, no browser download)

```bash
n8n-bridge demo
# or: python examples/run_demo.py
```

Runs job `demo-competitor-monitor-2026-02-14` against `examples/sample_page.html`,
persists it in SQLite and exports `examples/demo_report.xlsx`:

```json
{
  "demo_job_id": "demo-competitor-monitor-2026-02-14",
  "created_or_replayed": true,
  "status": "succeeded",
  "attempts": 1,
  "report_path": "examples/demo_report.xlsx"
}
```

### CLI

```bash
# One-off job (local file or live URL), persisted + reported
n8n-bridge run-job --url https://example.com/products \
  --job-id competitor-monitor-2026-02-14 --db jobs.db --output report.xlsx

# Webhook bridge for n8n (HTTP Request node -> http://127.0.0.1:8787/webhooks/n8n)
n8n-bridge serve --port 8787 --db jobs.db

# History + reports
n8n-bridge list --db jobs.db
n8n-bridge export-report --job-id competitor-monitor-2026-02-14 -o report.xlsx --db jobs.db
```

Webhook payload (n8n HTTP Request node body):

```json
{
  "job_id": "competitor-monitor-2026-02-14",
  "name": "competitor-monitor",
  "url": "https://example.com/products",
  "extract": "all"
}
```

Response (synchronous by default): `{job_id, status, created, idempotent_replay,
attempts, error, result: {extracted: {title, tables, forms, json_ld, links}}}`.
Append `?report=report.xlsx` to also write the Excel report path into the response.

### Import the n8n workflows

1. In n8n: **Workflows → Import from File** → `workflows/n8n_competitor_monitor_webhook.json`
   (or `n8n_scheduled_report_to_excel.json`).
2. Adjust the target URL in the HTTP Request node body.
3. Start the bridge: `n8n-bridge serve --port 8787`.
4. Activate the workflow — *Schedule Trigger → HTTP Request (bridge) → IF →
   Export to Excel → Gmail/Slack* runs end-to-end.

Flow: `Schedule Trigger → HTTP Request (playwright-n8n-bridge) → IF/Filter → Export/Email/Slack`.

### FastMCP server

```bash
playwright-n8n-bridge                # stdio MCP server (or: n8n-bridge serve for HTTP)
```

```json
{ "mcpServers": { "playwright-n8n-bridge": { "command": "playwright-n8n-bridge" } } }
```

## Project structure

```
playwright-n8n-bridge/
├── src/n8n_bridge/
│   ├── browser_worker.py   # retries, backoff, header rotation, concurrency, evidence
│   ├── extractor.py        # tables/forms/JSON-LD/links extraction (stdlib)
│   ├── job_store.py        # SQLite idempotent jobs + Excel/CSV reports
│   ├── webhook_server.py   # stdlib HTTP bridge for n8n
│   ├── mcp_server.py       # FastMCP tools (+ fallback registry)
│   └── cli.py              # demo / run-job / serve / export-report / list
├── workflows/              # 2 importable n8n workflow templates (JSON)
├── examples/               # sample_page.html (2026-02-14), payload, run_demo.py
├── SKILL.md                # Agent Skill instructions
├── tests/                  # offline pytest suite (35 tests)
└── README.md
```

## Development

```bash
pip install -e ".[dev]"
python -m pytest -q      # 35 tests, fully offline
n8n-bridge demo          # end-to-end offline demo
```

Notes:

- Offline first: `file://` and local paths never launch a browser or touch
  the network. Live `http(s)` uses Playwright Chromium (`playwright install
  chromium` once); without it, `requests` is the fallback transport.
- All sample data, logs and fixtures in this repo are dated **2026**.
- Only public pages / pages you are authorized to access. Respect each site's
  robots/ToS and rate limits — the worker ships with conservative retries
  and concurrency caps by design.

## Author & license

© 2026 **Iver Santiago Rincon Prada** — [MIT License](LICENSE).
