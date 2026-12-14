"""Lightweight HTTP webhook bridge for n8n (stdlib only, no framework).

n8n calls this from an HTTP Request node:
    POST /webhooks/n8n   {"job_id": "...", "name": "...", "url": "...", "extract": "all"}
    GET  /health         {"status": "ok"}
    GET  /jobs           {"jobs": [...]}
    GET  /jobs/<job_id>  {"job": {...}}

Jobs are stored in SQLite with idempotency by `job_id`. With the default
synchronous mode the response already contains the finished result (plus a
report path when `report_path` is requested), ready for the next n8n node.
Append `?async=1` to only enqueue (202 Accepted).
"""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .browser_worker import WorkerConfig
from .job_store import JobStore


def handle_payload(
    store: JobStore,
    payload: dict,
    config: WorkerConfig | None = None,
    fetcher=None,
    run_sync: bool = True,
    report_path: str | None = None,
) -> tuple[int, dict]:
    """Enqueue (+ optionally run) one n8n payload. Pure-ish core of the HTTP API."""
    if not isinstance(payload, dict) or not payload.get("url"):
        return 400, {"error": "payload must be a JSON object with a 'url' field"}
    job, created = store.enqueue(payload)
    if not run_sync:
        return 202, {"job_id": job["job_id"], "status": job["status"], "created": created}
    finished = store.process_job(job["job_id"], config=config, fetcher=fetcher)
    result = json.loads(finished["result_json"] or "{}")
    response: dict = {
        "job_id": finished["job_id"],
        "status": finished["status"],
        "created": created,
        "idempotent_replay": not created and finished["status"] == "succeeded",
        "attempts": finished["attempts"],
        "name": finished["name"],
        "url": finished["url"],
        "error": finished["error"],
        "result": result,
    }
    if report_path:
        path = store.export_job_report(finished["job_id"], report_path)
        response["report_path"] = str(path)
    status_code = 201 if created else 200
    if finished["status"] == "failed":
        status_code = 502 if created else 200
    return status_code, response


def make_handler(store: JobStore, config: WorkerConfig | None = None, fetcher=None):
    class Handler(BaseHTTPRequestHandler):
        server_version = "n8n-bridge/0.1.0"

        def log_message(self, format, *args):  # keep test/console output clean
            pass

        def _send_json(self, code: int, payload: dict) -> None:
            body = json.dumps(payload, default=str).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            parsed = urlparse(self.path)
            if parsed.path == "/health":
                self._send_json(200, {"status": "ok", "service": "playwright-n8n-bridge", "version": "0.1.0"})
            elif parsed.path == "/jobs":
                self._send_json(200, {"jobs": store.list_jobs()})
            elif parsed.path.startswith("/jobs/"):
                job_id = parsed.path[len("/jobs/"):]
                job = store.get_job(job_id)
                self._send_json(200, {"job": job}) if job else self._send_json(404, {"error": "job not found"})
            else:
                self._send_json(404, {"error": "not found"})

        def do_POST(self):
            parsed = urlparse(self.path)
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b""
            try:
                payload = json.loads(raw.decode("utf-8") or "{}")
            except (json.JSONDecodeError, UnicodeDecodeError):
                self._send_json(400, {"error": "request body must be valid JSON"})
                return
            query = parse_qs(parsed.query)
            run_sync = query.get("async", ["0"])[0] not in {"1", "true", "yes"}
            report_path = query.get("report", [None])[0]
            if parsed.path in {"/webhooks/n8n", "/jobs"}:
                code, response = handle_payload(
                    store, payload, config=config, fetcher=fetcher,
                    run_sync=run_sync, report_path=report_path,
                )
                self._send_json(code, response)
            elif parsed.path.startswith("/jobs/") and parsed.path.endswith("/run"):
                job_id = parsed.path[len("/jobs/"):-len("/run")]
                if store.get_job(job_id) is None:
                    self._send_json(404, {"error": "job not found"})
                    return
                finished = store.process_job(job_id, config=config, fetcher=fetcher, force=True)
                self._send_json(200, {"job": finished})
            else:
                self._send_json(404, {"error": "not found"})

    return Handler


def make_server(host: str = "127.0.0.1", port: int = 8787, db_path: str | Path = "n8n_bridge.db",
                config: WorkerConfig | None = None, fetcher=None) -> ThreadingHTTPServer:
    store = JobStore(db_path)
    server = ThreadingHTTPServer((host, port), make_handler(store, config=config, fetcher=fetcher))
    server.job_store = store  # type: ignore[attr-defined]
    return server


def serve(host: str = "127.0.0.1", port: int = 8787, db_path: str | Path = "n8n_bridge.db",
          config: WorkerConfig | None = None) -> None:
    """Blocking stdio server for n8n HTTP Request nodes (Ctrl+C to stop)."""
    server = make_server(host=host, port=port, db_path=db_path, config=config)
    print(f"playwright-n8n-bridge listening on http://{host}:{server.server_address[1]} "
          f"(POST /webhooks/n8n, GET /health) — Ctrl+C to stop")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.shutdown()
