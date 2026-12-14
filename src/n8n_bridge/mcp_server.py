"""FastMCP server exposing bridge tools (with a clear fallback registry).

Uses ``fastmcp`` when installed; otherwise the same plain functions remain
importable/callable and `main()` explains how to install it (`fastmcp` is a
declared dependency in requirements.txt / pyproject.toml).
"""

from __future__ import annotations

try:
    from fastmcp import FastMCP

    HAS_FASTMCP = True
except ImportError:  # pragma: no cover - only without fastmcp installed
    FastMCP = None  # type: ignore[assignment]
    HAS_FASTMCP = False


class _FallbackMCP:
    def __init__(self, name: str):
        self.name = name
        self.tools: dict[str, object] = {}

    def tool(self, name: str | None = None):
        def decorator(fn):
            self.tools[name or fn.__name__] = fn
            return fn
        return decorator

    def run(self, *args, **kwargs):  # pragma: no cover
        raise RuntimeError(
            "fastmcp is not installed. Install it with: pip install fastmcp "
            "(or: pip install -r requirements.txt). The plain tool functions "
            "in this module remain importable without the server."
        )


def run_job_tool(url: str, name: str = "task", job_id: str | None = None,
                 db_path: str = "n8n_bridge.db", extract: str = "all") -> dict:
    """Run one browser extraction job end-to-end (SQLite history + result JSON).

    Idempotent by job_id: re-running a succeeded job returns the stored result.
    """
    from .job_store import JobStore

    payload = {"name": name, "url": url, "extract": extract}
    if job_id:
        payload["job_id"] = job_id
    with JobStore(db_path) as store:
        job, created = store.enqueue(payload)
        finished = store.process_job(job["job_id"])
        return {
            "job_id": finished["job_id"],
            "created": created,
            "status": finished["status"],
            "error": finished["error"],
        }


def list_jobs_tool(db_path: str = "n8n_bridge.db", status: str | None = None) -> dict:
    """List stored jobs (id, status, attempts, timestamps) without running anything."""
    from .job_store import JobStore

    with JobStore(db_path) as store:
        return {"jobs": store.list_jobs(status=status)}


def export_report_tool(job_id: str, output_path: str, db_path: str = "n8n_bridge.db") -> dict:
    """Export a finished job's report (.xlsx or .csv) for the next n8n/agent step."""
    from .job_store import JobStore

    with JobStore(db_path) as store:
        path = store.export_job_report(job_id, output_path)
    return {"job_id": job_id, "report_path": str(path)}


def _register(server, fn, name: str) -> None:
    try:
        decorator = server.tool(name=name)
    except TypeError:
        decorator = server.tool()
    decorator(fn)


def _build_server():
    server = FastMCP("playwright-n8n-bridge") if HAS_FASTMCP else _FallbackMCP("playwright-n8n-bridge")
    _register(server, run_job_tool, "run_job")
    _register(server, list_jobs_tool, "list_jobs")
    _register(server, export_report_tool, "export_report")
    return server


mcp = _build_server()

TOOLS = {
    "run_job": run_job_tool,
    "list_jobs": list_jobs_tool,
    "export_report": export_report_tool,
}


def main() -> None:
    """Run the playwright-n8n-bridge MCP server (stdio transport)."""
    mcp.run()


if __name__ == "__main__":
    main()
