"""Resilient browser worker: retries with backoff, header rotation,
concurrency limit, deterministic extraction and failure evidence capture.

Fetchers are injectable (`fetcher(url, headers, timeout) -> html`) so the
retry/concurrency logic is testable offline; the default fetcher reads local
files directly and uses Playwright (falling back to requests) for http(s).
"""

from __future__ import annotations

import contextlib
import json
import random
import threading
import time
import uuid
import zlib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote, urlparse

from .extractor import extract_all

DEFAULT_USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Safari/605.1.15",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/139.0.0.0 Safari/537.36",
]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class BrowserTask:
    """One unit of browser work (a page to fetch + extract)."""

    name: str
    url: str
    task_id: str = ""
    extract: str = "all"          # all | tables | forms | json_ld | links | comma list
    timeout: float = 30.0

    def __post_init__(self):
        if not self.task_id:
            self.task_id = uuid.uuid4().hex[:12]

    def to_dict(self) -> dict:
        return {
            "task_id": self.task_id,
            "name": self.name,
            "url": self.url,
            "extract": self.extract,
            "timeout": self.timeout,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "BrowserTask":
        return cls(
            name=str(data.get("name") or data.get("task_id") or "task"),
            url=str(data.get("url", "")),
            task_id=str(data.get("task_id") or ""),
            extract=str(data.get("extract", "all")),
            timeout=float(data.get("timeout", 30.0)),
        )


@dataclass
class WorkerConfig:
    max_concurrency: int = 2
    max_retries: int = 3                 # total attempts = max_retries
    backoff_base: float = 0.5            # seconds; delay = base * 2**(attempt-1)
    max_backoff: float = 60.0            # seconds; hard cap on any single delay
    jitter_fraction: float = 0.2         # delay *= (1 + rng.random() * jitter_fraction)
    user_agents: list[str] = field(default_factory=lambda: list(DEFAULT_USER_AGENTS))
    evidence_dir: str | None = None
    headless: bool = True

    def __post_init__(self):
        # Bounded retries: never zero/infinite attempts, never above the cap.
        self.max_retries = max(1, min(10, int(self.max_retries)))
        self.max_concurrency = max(1, int(self.max_concurrency))
        self.backoff_base = max(0.0, float(self.backoff_base))
        self.max_backoff = max(0.0, float(self.max_backoff))
        self.jitter_fraction = max(0.0, float(self.jitter_fraction))

    def user_agent_for(self, index: int) -> str:
        """Deterministic round-robin header rotation."""
        if not self.user_agents:
            return DEFAULT_USER_AGENTS[0]
        return self.user_agents[index % len(self.user_agents)]


_counter_lock = threading.Lock()
_rotation_counter = 0


def _next_rotation_index() -> int:
    global _rotation_counter
    with _counter_lock:
        idx = _rotation_counter
        _rotation_counter += 1
        return idx


def fetch_local_or_file(url: str) -> str:
    """Read a local HTML file from a path or file:// URL (offline default)."""
    parsed = urlparse(url)
    if parsed.scheme == "file":
        path = Path(unquote(parsed.path))
        # file:///C:/... on Windows arrives as /C:/...
        if len(path.parts) > 1 and path.parts[0] == "\\" and len(path.parts[1]) == 2:
            path = Path(str(path)[1:])
    else:
        path = Path(url)
    return path.read_text(encoding="utf-8", errors="replace")


def _bounded_delay(config: WorkerConfig, attempt: int, rng: random.Random) -> float:
    """Exponential backoff for `attempt` (1-based) with deterministic jitter.

    Pre-cap delay lies in ``[base, base * (1 + jitter_fraction)]`` where
    ``base = backoff_base * 2**(attempt-1)``; the result is then capped at
    ``max_backoff`` and never negative. The caller seeds `rng` per task
    (``zlib.crc32(task_id)``) so delays are reproducible in tests.
    """
    base = max(0.0, float(config.backoff_base) * (2 ** (attempt - 1)))
    jitter_fraction = max(0.0, float(config.jitter_fraction))
    jittered = base * (1.0 + rng.random() * jitter_fraction) if jitter_fraction else base
    return max(0.0, min(jittered, max(0.0, float(config.max_backoff))))


def fetch_with_playwright(url: str, headers: dict, timeout: float = 30.0) -> str:
    """Real browser fetch via Playwright (requires `playwright install chromium`).

    Guaranteed cleanup: `sync_playwright()` is owned by an `ExitStack` and
    page/context/browser are each closed in a `finally` (individually
    guarded so one failing close cannot leak or mask the others), on every
    success and error path.
    """
    from playwright.sync_api import sync_playwright

    page = context = browser = None
    with contextlib.ExitStack() as stack:
        playwright = stack.enter_context(sync_playwright())
        try:
            browser = playwright.chromium.launch(headless=True)
            context = browser.new_context(user_agent=headers.get("User-Agent", ""))
            page = context.new_page()
            page.goto(url, timeout=int(timeout * 1000), wait_until="domcontentloaded")
            try:
                page.wait_for_load_state("networkidle", timeout=5000)
            except Exception:
                pass  # domcontentloaded content is enough for extraction
            return page.content()
        finally:
            for resource in (page, context, browser):
                if resource is not None:
                    try:
                        resource.close()
                    except Exception:
                        pass


def default_fetcher(url: str, headers: dict, timeout: float = 30.0) -> str:
    """Default transport: local files offline; Playwright for http(s)."""
    if url.startswith(("file://", "/", "./", "../")) or Path(url).exists():
        return fetch_local_or_file(url)
    if url.startswith(("http://", "https://")):
        try:
            return fetch_with_playwright(url, headers, timeout=timeout)
        except ImportError:
            import requests

            response = requests.get(url, headers=headers, timeout=timeout)
            response.raise_for_status()
            return response.text
    raise ValueError(f"Unsupported URL: {url!r} (expected http(s)://, file:// or a local path)")


def _capture_evidence(config: WorkerConfig, task: BrowserTask, error: Exception,
                      last_html: str | None) -> str | None:
    if not config.evidence_dir:
        return None
    evidence_dir = Path(config.evidence_dir)
    evidence_dir.mkdir(parents=True, exist_ok=True)
    stem = f"{task.task_id}_{task.name}".replace("/", "_").replace(" ", "_")
    meta_path = evidence_dir / f"{stem}_error.json"
    meta_path.write_text(json.dumps({
        "task_id": task.task_id,
        "name": task.name,
        "url": task.url,
        "error": repr(error),
        "captured_at": _now(),
        "has_html": bool(last_html),
    }, indent=2), encoding="utf-8")
    if last_html:
        (evidence_dir / f"{stem}_page.html").write_text(last_html, encoding="utf-8")
    return str(meta_path)


def run_task(
    task: BrowserTask,
    config: WorkerConfig | None = None,
    fetcher=None,
    sleeper=time.sleep,
) -> dict:
    """Run one task with exponential-backoff retries; never raises."""
    config = config or WorkerConfig()
    fetcher = fetcher or default_fetcher
    # Re-clamp defensively in case a caller mutated the config after creation.
    total_attempts = max(1, min(10, int(config.max_retries)))
    # Deterministic per-task RNG: seeded by task_id so jittered delays are
    # reproducible across runs/restarts for the same task.
    rng = random.Random(zlib.crc32(str(task.task_id).encode("utf-8")))
    attempts = 0
    delays: list[float] = []
    headers_used: list[str] = []
    last_error: Exception | None = None
    last_html: str | None = None
    started_at = _now()

    for attempt in range(1, total_attempts + 1):
        attempts = attempt
        ua = config.user_agent_for(_next_rotation_index())
        headers_used.append(ua)
        try:
            html = fetcher(task.url, {"User-Agent": ua}, task.timeout)
            last_html = html
            extracted = extract_all(html, base_url=task.url, kinds=task.extract)
            return {
                "task_id": task.task_id,
                "name": task.name,
                "url": task.url,
                "status": "succeeded",
                "attempts": attempts,
                "delays": delays,
                "headers_used": headers_used,
                "extracted": extracted,
                "evidence_path": None,
                "error": None,
                "started_at": started_at,
                "finished_at": _now(),
            }
        except Exception as exc:  # retry with bounded exponential backoff + jitter
            last_error = exc
            last_html = getattr(exc, "html", getattr(fetcher, "last_html", None))
            if attempt < total_attempts:
                delay = _bounded_delay(config, attempt, rng)
                delays.append(delay)
                sleeper(delay)

    evidence_path = _capture_evidence(config, task, last_error, last_html)  # type: ignore[arg-type]
    return {
        "task_id": task.task_id,
        "name": task.name,
        "url": task.url,
        "status": "failed",
        "attempts": attempts,
        "delays": delays,
        "headers_used": headers_used,
        "extracted": {},
        "evidence_path": evidence_path,
        "error": repr(last_error),
        "started_at": started_at,
        "finished_at": _now(),
    }


def run_tasks(
    tasks: list[BrowserTask],
    config: WorkerConfig | None = None,
    fetcher=None,
    sleeper=time.sleep,
) -> list[dict]:
    """Run tasks with bounded concurrency; results preserve input order."""
    config = config or WorkerConfig()
    if not tasks:
        return []
    with ThreadPoolExecutor(max_workers=max(1, config.max_concurrency)) as pool:
        futures = [pool.submit(run_task, t, config, fetcher, sleeper) for t in tasks]
        return [f.result() for f in futures]
