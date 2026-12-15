---
name: playwright-n8n-bridge
description: Run resilient Playwright/Python browser extraction jobs from n8n webhooks with SQLite idempotency, deterministic offline demos, and Excel/JSON reports ready for the next workflow node. Use for competitor monitoring, scheduled scraping, and browser automation pipelines.
---

# Playwright–n8n Bridge — Agent Skill

A browser worker + webhook bridge that n8n (or any MCP/HTTP agent) can call
without re-implementing scraping, retries, or duplicate protection.

## When to use

- A workflow must fetch/extract a web page on a schedule or on demand.
- The same job may be delivered twice (n8n retry) — `job_id` idempotency in
  SQLite prevents duplicate execution.
- You need the result as clean JSON and/or a formatted `.xlsx`/`.csv` report
  for the next node (Excel export, Gmail, Slack).

## Entry points

| Surface | Command / endpoint |
|---|---|
| CLI demo (offline) | `n8n-bridge demo` |
| CLI one job | `n8n-bridge run-job --url <url> --job-id <id> --db jobs.db --output report.xlsx` |
| Webhook bridge | `n8n-bridge serve --port 8787` → `POST /webhooks/n8n` |
| Stored history | `n8n-bridge list --db jobs.db` |
| Report export | `n8n-bridge export-report --job-id <id> -o report.xlsx --db jobs.db` |
| MCP tools | `run_job`, `list_jobs`, `export_report` (FastMCP server `playwright-n8n-bridge`) |

## Workflow

1. Start the bridge (`n8n-bridge serve`) or import a template from `workflows/`.
2. From n8n's HTTP Request node POST JSON:
   `{"job_id": "competitor-monitor-2026-02-14", "name": "competitor-monitor", "url": "https://…", "extract": "all"}`
3. The bridge enqueues idempotently, runs the worker (exponential-backoff
   retries, rotating User-Agent headers, bounded concurrency), stores the
   result + history in SQLite, and returns clean JSON.
4. Branch in n8n on `status == "succeeded"` → export/email/Slack; failures
   include `error` and an `evidence_path` (error JSON + captured HTML).
5. For the next node, read `result.extracted` (tables/forms/json_ld/links)
   or the exported `.xlsx` (`Job_Summary` + `Table_*` sheets).

## Deterministic rules

- Same `job_id` + succeeded ⇒ stored result replayed, never re-scraped.
- Retries: 3 attempts (clamped 1..10), backoff `0.5s · 2^(n-1)` with 20%
  deterministic jitter (seeded by `task_id`) capped at 60s, recorded in `delays`.
- Offline first: `file://`/local HTML runs with no network and no browser
  download; real Chromium needs `playwright install chromium` once.
- All sample dates/logs in this repo are from **2026**.
