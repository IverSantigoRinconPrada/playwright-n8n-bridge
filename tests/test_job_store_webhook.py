"""SQLite idempotency, webhook handling and the real HTTP server (offline)."""

import json
import threading
import urllib.request

from openpyxl import load_workbook

from n8n_bridge.job_store import JobStore
from n8n_bridge.webhook_server import handle_payload, make_server


def _payload(job_id="job-2026-001"):
    return {"job_id": job_id, "name": "competitor-monitor",
            "url": "https://example.com/catalog", "extract": "all"}


def test_enqueue_idempotent_by_job_id(tmp_path):
    with JobStore(tmp_path / "jobs.db") as store:
        job1, created1 = store.enqueue(_payload())
        job2, created2 = store.enqueue(_payload())
        assert created1 is True and created2 is False
        assert job1["job_id"] == job2["job_id"] == "job-2026-001"
        assert len(store.list_jobs()) == 1


def test_process_job_success_and_no_rerun(tmp_path, ok_fetcher):
    calls = {"n": 0}

    def counting(url, headers, timeout):
        calls["n"] += 1
        return ok_fetcher(url, headers, timeout)

    with JobStore(tmp_path / "jobs.db") as store:
        job, _ = store.enqueue(_payload())
        done = store.process_job(job["job_id"], fetcher=counting)
        assert done["status"] == "succeeded"
        assert calls["n"] == 1
        again = store.process_job(job["job_id"], fetcher=counting)
        assert again["status"] == "succeeded"
        assert calls["n"] == 1  # idempotent replay: fetcher NOT called again


def test_process_job_failure_recorded(tmp_path):
    def boom(url, headers, timeout):
        raise RuntimeError("dns failed 2026-02-14")

    with JobStore(tmp_path / "jobs.db") as store:
        job, _ = store.enqueue(_payload("job-fail-2026"))
        done = store.process_job(job["job_id"], fetcher=boom)
        assert done["status"] == "failed"
        assert done["error"] and "dns failed" in done["error"]
        assert done["attempts"] == 3


def test_export_report_xlsx_and_csv(tmp_path, ok_fetcher):
    with JobStore(tmp_path / "jobs.db") as store:
        job, _ = store.enqueue(_payload("job-export-2026"))
        store.process_job(job["job_id"], fetcher=ok_fetcher)
        xlsx = store.export_job_report(job["job_id"], tmp_path / "report.xlsx")
        csv_path = store.export_job_report(job["job_id"], tmp_path / "report.csv")
    wb = load_workbook(xlsx)
    assert wb.sheetnames[0] == "Job_Summary"
    assert "Table_1" in wb.sheetnames
    assert csv_path.exists()
    assert "Sony XM5" in csv_path.read_text(encoding="utf-8")


def test_handle_payload_validates_and_replays(tmp_path, ok_fetcher):
    with JobStore(tmp_path / "jobs.db") as store:
        code, bad = handle_payload(store, {"name": "no url"}, fetcher=ok_fetcher)
        assert code == 400 and "error" in bad
        code, first = handle_payload(store, _payload("hook-2026"), fetcher=ok_fetcher)
        assert code == 201 and first["status"] == "succeeded" and first["created"] is True
        code, replay = handle_payload(store, _payload("hook-2026"), fetcher=ok_fetcher)
        assert replay["job_id"] == "hook-2026"
        assert replay["created"] is False
        assert replay["idempotent_replay"] is True


def test_http_server_end_to_end(tmp_path, ok_fetcher):
    server = make_server(host="127.0.0.1", port=0, db_path=tmp_path / "http.db",
                         fetcher=ok_fetcher)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with urllib.request.urlopen(f"{base}/health", timeout=10) as resp:
            health = json.loads(resp.read().decode())
        assert health["status"] == "ok"

        request = urllib.request.Request(
            f"{base}/webhooks/n8n",
            data=json.dumps(_payload("http-job-2026")).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=10) as resp:
            assert resp.status == 201
            body = json.loads(resp.read().decode())
        assert body["job_id"] == "http-job-2026"
        assert body["status"] == "succeeded"

        with urllib.request.urlopen(f"{base}/jobs/http-job-2026", timeout=10) as resp:
            job = json.loads(resp.read().decode())["job"]
        assert job["status"] == "succeeded"
    finally:
        server.shutdown()
        server.server_close()
