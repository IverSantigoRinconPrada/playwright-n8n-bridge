"""CLI demo/run-job, n8n workflow validity and MCP tool registry (offline)."""

import json
from pathlib import Path

from openpyxl import load_workbook

from n8n_bridge.cli import main
from n8n_bridge.mcp_server import TOOLS

ROOT = Path(__file__).resolve().parents[1]


def test_cli_demo_offline(tmp_path, capsys):
    db = tmp_path / "demo.db"
    out = tmp_path / "demo_report.xlsx"
    html = ROOT / "examples" / "sample_page.html"
    assert main(["demo", "--db", str(db), "--output", str(out), "--html", str(html)]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["status"] == "succeeded"
    assert summary["demo_job_id"] == "demo-competitor-monitor-2026-02-14"
    assert out.exists()
    wb = load_workbook(out)
    assert wb.sheetnames[0] == "Job_Summary"
    # Re-running the demo replays the same job_id idempotently.
    assert main(["demo", "--db", str(db), "--output", str(out), "--html", str(html)]) == 0


def test_cli_run_job_and_export_report(tmp_path, capsys):
    db = tmp_path / "cli.db"
    html = ROOT / "examples" / "sample_page.html"
    report = tmp_path / "job_report.xlsx"
    assert main([
        "run-job", "--url", html.as_uri(), "--name", "cli-job",
        "--job-id", "cli-job-2026-02-14", "--db", str(db),
        "--output", str(report),
    ]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["status"] == "succeeded"
    assert printed["job_id"] == "cli-job-2026-02-14"
    assert report.exists()

    assert main(["list", "--db", str(db)]) == 0
    capsys.readouterr()
    assert main(["export-report", "--job-id", "cli-job-2026-02-14",
                 "-o", str(tmp_path / "again.xlsx"), "--db", str(db)]) == 0
    assert (tmp_path / "again.xlsx").exists()


def _load_workflow(name: str) -> dict:
    return json.loads((ROOT / "workflows" / name).read_text(encoding="utf-8"))


def _assert_valid_workflow(workflow: dict, email_node: bool):
    names = {node["name"] for node in workflow["nodes"]}
    types = {node["type"] for node in workflow["nodes"]}
    assert "n8n-nodes-base.scheduleTrigger" in types
    assert "n8n-nodes-base.httpRequest" in types
    assert "n8n-nodes-base.if" in types
    assert "n8n-nodes-base.slack" in types
    if email_node:
        assert "n8n-nodes-base.gmail" in types
    # Every connection source/target must be a real node.
    for source, rel in workflow["connections"].items():
        assert source in names
        for groups in rel["main"]:
            for conn in groups:
                assert conn["node"] in names
    # HTTP node must point at the bridge webhook.
    http_nodes = [n for n in workflow["nodes"] if n["type"] == "n8n-nodes-base.httpRequest"]
    assert any("/webhooks/n8n" in n["parameters"]["url"] for n in http_nodes)


def test_n8n_workflows_are_valid_and_connected():
    monitor = _load_workflow("n8n_competitor_monitor_webhook.json")
    _assert_valid_workflow(monitor, email_node=False)
    report = _load_workflow("n8n_scheduled_report_to_excel.json")
    _assert_valid_workflow(report, email_node=True)


def test_mcp_tools_registry():
    assert set(TOOLS) == {"run_job", "list_jobs", "export_report"}
    assert callable(TOOLS["run_job"])


def test_mcp_run_job_tool_offline(tmp_path):
    html = ROOT / "examples" / "sample_page.html"
    db = str(tmp_path / "mcp.db")
    out = TOOLS["run_job"](
        url=html.as_uri(), name="mcp-job", job_id="mcp-job-2026-02-14", db_path=db)
    assert out["status"] == "succeeded"
    jobs = TOOLS["list_jobs"](db_path=db)["jobs"]
    assert len(jobs) == 1
    report = TOOLS["export_report"](
        job_id="mcp-job-2026-02-14", output_path=str(tmp_path / "mcp.xlsx"), db_path=db)
    assert Path(report["report_path"]).exists()
