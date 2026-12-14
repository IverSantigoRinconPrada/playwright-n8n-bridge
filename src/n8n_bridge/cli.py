"""CLI: demo / run-job / serve / export-report / list.

`n8n-bridge demo` is 100% offline: it runs a full job against a local sample
HTML page (examples/sample_page.html), persists it in SQLite and exports an
Excel report — no internet, no browser download required.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .browser_worker import BrowserTask, WorkerConfig
from .job_store import JobStore

SAMPLE_HTML = """<!DOCTYPE html>
<html lang="en">
<head><title>ACME Store — Competitor Catalog (2026-02-14)</title>
<script type="application/ld+json">
{"@context":"https://schema.org","@type":"ItemList","name":"ACME Catalog Snapshot","dateModified":"2026-02-14"}
</script></head>
<body>
<h1>ACME Store — Competitor Catalog</h1>
<table>
<tr><th>Product</th><th>SKU</th><th>Price USD</th><th>Stock</th></tr>
<tr><td>Sony WH-1000XM5 Headphones</td><td>SON-WH1000XM5</td><td>349.99</td><td>in_stock</td></tr>
<tr><td>Apple AirPods Pro 2</td><td>APL-MTJV3AM</td><td>249.00</td><td>in_stock</td></tr>
<tr><td>Logitech MX Master 3S</td><td>LOG-MX3S</td><td>99.99</td><td>in_stock</td></tr>
</table>
<form action="/search" method="get">
<input name="q" type="search" placeholder="Search products">
<input name="page" type="hidden" value="1">
</form>
</body></html>
"""

DEMO_JOB_ID = "demo-competitor-monitor-2026-02-14"


def _find_sample_html(explicit: str | None = None) -> Path:
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit))
    candidates.append(Path("examples/sample_page.html"))
    candidates.append(Path(__file__).resolve().parents[2] / "examples" / "sample_page.html")
    for cand in candidates:
        if cand.is_file():
            return cand
    # Fallback: materialize the bundled sample next to the demo output.
    fallback = Path("examples/sample_page.html")
    fallback.parent.mkdir(parents=True, exist_ok=True)
    fallback.write_text(SAMPLE_HTML, encoding="utf-8")
    return fallback


def run_demo(db_path: str | Path = "examples/demo_jobs.db",
             output_path: str | Path = "examples/demo_report.xlsx",
             html_path: str | None = None) -> dict:
    """Offline end-to-end demo: sample page -> SQLite job -> Excel report."""
    sample = _find_sample_html(html_path)
    payload = {
        "job_id": DEMO_JOB_ID,
        "name": "competitor-monitor-demo",
        "url": sample.resolve().as_uri(),
        "extract": "all",
    }
    with JobStore(db_path) as store:
        job, created = store.enqueue(payload)
        finished = store.process_job(job["job_id"], force=True)
        report_path = store.export_job_report(finished["job_id"], output_path)
    summary = {
        "demo_job_id": finished["job_id"],
        "created_or_replayed": created,
        "status": finished["status"],
        "attempts": finished["attempts"],
        "sample_page": str(sample),
        "db_path": str(db_path),
        "report_path": str(report_path),
    }
    print(json.dumps(summary, indent=2))
    return summary


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="n8n-bridge",
        description="Playwright/Python browser worker + SQLite webhook bridge for n8n.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_demo = sub.add_parser("demo", help="Run the 100% offline demo (local sample page -> SQLite -> Excel)")
    p_demo.add_argument("--db", default="examples/demo_jobs.db")
    p_demo.add_argument("--output", default="examples/demo_report.xlsx")
    p_demo.add_argument("--html", default=None, help="Sample HTML file/path/file:// URL")

    p_run = sub.add_parser("run-job", help="Run one browser job and persist it in SQLite")
    p_run.add_argument("--url", required=True, help="http(s)://, file:// or local HTML path")
    p_run.add_argument("--name", default="task")
    p_run.add_argument("--job-id", default=None, help="Idempotency key (safe n8n retries)")
    p_run.add_argument("--db", default="n8n_bridge.db")
    p_run.add_argument("--extract", default="all")
    p_run.add_argument("--output", default=None, help="Optional .xlsx/.csv report path")

    p_serve = sub.add_parser("serve", help="Start the HTTP webhook bridge for n8n")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8787)
    p_serve.add_argument("--db", default="n8n_bridge.db")

    p_export = sub.add_parser("export-report", help="Export a stored job's report (.xlsx/.csv)")
    p_export.add_argument("--job-id", required=True)
    p_export.add_argument("-o", "--output", required=True)
    p_export.add_argument("--db", default="n8n_bridge.db")

    p_list = sub.add_parser("list", help="List stored jobs")
    p_list.add_argument("--db", default="n8n_bridge.db")
    p_list.add_argument("--status", default=None)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if args.command == "demo":
        run_demo(db_path=args.db, output_path=args.output, html_path=args.html)
        return 0

    if args.command == "run-job":
        payload = {"name": args.name, "url": args.url, "extract": args.extract}
        if args.job_id:
            payload["job_id"] = args.job_id
        ensure_task = BrowserTask.from_dict(payload)  # validate/normalize early
        _ = ensure_task
        with JobStore(args.db) as store:
            job, created = store.enqueue(payload)
            finished = store.process_job(job["job_id"])
            report_path = None
            if args.output:
                report_path = str(store.export_job_report(finished["job_id"], args.output))
        print(json.dumps({
            "job_id": finished["job_id"],
            "created": created,
            "status": finished["status"],
            "attempts": finished["attempts"],
            "error": finished["error"],
            "report_path": report_path,
        }, indent=2))
        return 0 if finished["status"] == "succeeded" else 1

    if args.command == "serve":
        from .webhook_server import serve

        serve(host=args.host, port=args.port, db_path=args.db, config=WorkerConfig())
        return 0

    if args.command == "export-report":
        with JobStore(args.db) as store:
            path = store.export_job_report(args.job_id, args.output)
        print(f"Report written to {path}")
        return 0

    if args.command == "list":
        with JobStore(args.db) as store:
            jobs = store.list_jobs(status=args.status)
        print(json.dumps(
            [{k: j[k] for k in ("job_id", "name", "url", "status", "attempts",
                                "created_at", "updated_at")} for j in jobs],
            indent=2))
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
