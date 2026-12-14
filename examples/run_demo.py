"""Offline demo script: sample page -> SQLite job -> Excel report (2026-02-14)."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from n8n_bridge.cli import run_demo  # noqa: E402

if __name__ == "__main__":
    run_demo(
        db_path=ROOT / "examples" / "demo_jobs.db",
        output_path=ROOT / "examples" / "demo_report.xlsx",
        html_path=str(ROOT / "examples" / "sample_page.html"),
    )
