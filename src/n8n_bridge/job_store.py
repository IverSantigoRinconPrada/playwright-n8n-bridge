"""SQLite job store with idempotency and Excel/CSV report export.

One row per job. `job_id` is the PRIMARY KEY and enqueues use
INSERT OR IGNORE-style semantics: re-submitting the same `job_id` (typical
when n8n retries a webhook) returns the existing job instead of creating —
and re-running — a duplicate.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from .browser_worker import BrowserTask, WorkerConfig, run_task

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    job_id TEXT PRIMARY KEY,
    name TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'queued',
    attempts INTEGER NOT NULL DEFAULT 0,
    result_json TEXT NOT NULL DEFAULT '{}',
    error TEXT,
    report_path TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class JobStore:
    """SQLite-backed queue/history of browser jobs (idempotent by job_id)."""

    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
        if str(self.db_path.parent) not in {"", "."}:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "JobStore":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # -- enqueue / reads ---------------------------------------------------
    def enqueue(self, payload: dict) -> tuple[dict, bool]:
        """Insert a job; returns (job, created). Same job_id => created=False."""
        job_id = str(payload.get("job_id") or payload.get("task_id") or uuid.uuid4().hex[:12])
        task = BrowserTask.from_dict({**payload, "task_id": job_id})
        cursor = self._conn.execute(
            "SELECT COUNT(*) AS n FROM jobs WHERE job_id = ?", (job_id,)
        )
        if cursor.fetchone()["n"]:
            return self.get_job(job_id), False
        now = _now()
        self._conn.execute(
            "INSERT INTO jobs (job_id, name, url, payload_json, status, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, 'queued', ?, ?)",
            (job_id, task.name, task.url, json.dumps(payload, default=str), now, now),
        )
        self._conn.commit()
        return self.get_job(job_id), True

    def get_job(self, job_id: str) -> dict | None:
        row = self._conn.execute(
            "SELECT * FROM jobs WHERE job_id = ?", (str(job_id),)
        ).fetchone()
        return dict(row) if row else None

    def list_jobs(self, status: str | None = None) -> list[dict]:
        if status:
            rows = self._conn.execute(
                "SELECT * FROM jobs WHERE status = ? ORDER BY created_at, job_id", (status,)
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM jobs ORDER BY created_at, job_id"
            ).fetchall()
        return [dict(r) for r in rows]

    # -- execution ---------------------------------------------------------
    def process_job(
        self,
        job_id: str,
        config: WorkerConfig | None = None,
        fetcher=None,
        force: bool = False,
    ) -> dict:
        """Execute a queued job once. Succeeded jobs are NOT re-run (idempotent)
        unless `force=True`."""
        job = self.get_job(job_id)
        if job is None:
            raise KeyError(f"Unknown job_id: {job_id}")
        if job["status"] == "succeeded" and not force:
            return job
        payload = json.loads(job["payload_json"] or "{}")
        task = BrowserTask.from_dict({**payload, "task_id": job_id})
        self._conn.execute(
            "UPDATE jobs SET status = 'running', updated_at = ? WHERE job_id = ?",
            (_now(), job_id),
        )
        self._conn.commit()
        result = run_task(task, config=config, fetcher=fetcher)
        self._conn.execute(
            "UPDATE jobs SET status = ?, attempts = ?, result_json = ?, error = ?, updated_at = ? "
            "WHERE job_id = ?",
            (
                result["status"],
                int(result["attempts"]),
                json.dumps(result, default=str),
                result.get("error"),
                _now(),
                job_id,
            ),
        )
        self._conn.commit()
        return self.get_job(job_id)

    def process_all(self, config: WorkerConfig | None = None, fetcher=None) -> list[dict]:
        """Process every queued job sequentially. Returns updated job rows."""
        return [
            self.process_job(job["job_id"], config=config, fetcher=fetcher)
            for job in self.list_jobs(status="queued")
        ]

    # -- reporting ---------------------------------------------------------
    def export_job_report(self, job_id: str, output_path: str | Path) -> Path:
        """Export a finished job as .xlsx (summary + extracted tables) or .csv."""
        job = self.get_job(job_id)
        if job is None:
            raise KeyError(f"Unknown job_id: {job_id}")
        result = json.loads(job["result_json"] or "{}")
        extracted = result.get("extracted", {}) if isinstance(result, dict) else {}

        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        summary_rows = _summary_rows(job, result)
        table_frames = _table_frames(extracted)

        if output_path.suffix.lower() in {".xlsx", ".xls"}:
            with pd.ExcelWriter(output_path, engine="openpyxl") as writer:
                pd.DataFrame(summary_rows, columns=["field", "value"]).to_excel(
                    writer, sheet_name="Job_Summary", index=False)
                frames = table_frames or [pd.DataFrame([{"info": "no tables extracted"}])]
                for idx, frame in enumerate(frames[:10], start=1):
                    frame.to_excel(writer, sheet_name=f"Table_{idx}", index=False)
            _format_xlsx(output_path)
        else:
            frame = table_frames[0] if table_frames else pd.DataFrame(summary_rows, columns=["field", "value"])
            frame.to_csv(output_path, index=False)
        self._conn.execute(
            "UPDATE jobs SET report_path = ?, updated_at = ? WHERE job_id = ?",
            (str(output_path), _now(), job_id),
        )
        self._conn.commit()
        return output_path


def _summary_rows(job: dict, result: dict) -> list[dict]:
    rows = [
        {"field": "job_id", "value": job["job_id"]},
        {"field": "name", "value": job["name"]},
        {"field": "url", "value": job["url"]},
        {"field": "status", "value": job["status"]},
        {"field": "attempts", "value": job["attempts"]},
        {"field": "created_at", "value": job["created_at"]},
        {"field": "updated_at", "value": job["updated_at"]},
        {"field": "report_path", "value": job.get("report_path") or ""},
    ]
    if isinstance(result, dict):
        rows.append({"field": "title", "value": result.get("extracted", {}).get("title", "")})
        rows.append({"field": "tables_found", "value": len(result.get("extracted", {}).get("tables", []) or [])})
        rows.append({"field": "evidence_path", "value": result.get("evidence_path") or ""})
        rows.append({"field": "error", "value": result.get("error") or ""})
    return rows


def _table_frames(extracted: dict) -> list[pd.DataFrame]:
    frames: list[pd.DataFrame] = []
    for table in extracted.get("tables", []) or []:
        if not table:
            continue
        # Tolerate both plain-string cells and {"text": ..., "header": ...} dicts.
        def _cell_text(cell) -> str:
            return str(cell.get("text", "")) if isinstance(cell, dict) else str(cell)

        width = max(len(r) for r in table)
        rows = [[_cell_text(c) for c in r] + [""] * (width - len(r)) for r in table]
        header, body = rows[0], rows[1:]
        if header and all(str(c).strip() for c in header) and len(set(header)) == len(header):
            frames.append(pd.DataFrame(body, columns=header))
        else:
            frames.append(pd.DataFrame(rows, columns=[f"col_{i}" for i in range(width)]))
    return frames


def _format_xlsx(path: Path) -> None:
    from openpyxl import load_workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = load_workbook(path)
    fill = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
    font = Font(bold=True, color="FFFFFF")
    for ws in wb.worksheets:
        ws.freeze_panes = "A2"
        if ws.max_column > 0 and ws.max_row > 1:
            ws.auto_filter.ref = ws.dimensions
        for cell in ws[1]:
            cell.fill = fill
            cell.font = font
            cell.alignment = Alignment(horizontal="center", wrap_text=True)
        for idx in range(1, ws.max_column + 1):
            letter = get_column_letter(idx)
            width = 14
            for row in ws.iter_rows(min_row=1, min_col=idx, max_col=idx, max_row=min(ws.max_row, 100)):
                if row[0].value is not None:
                    width = max(width, min(48, len(str(row[0].value)) + 2))
            ws.column_dimensions[letter].width = width
    wb.save(path)
