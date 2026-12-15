"""Staff QA/security audit edge cases (2026-02-14, fully offline).

Covers: bounded jittered backoff, clamped retries, idempotency across a
simulated restart (close + reopen the same SQLite file), malformed/absent
JSON-LD, and guaranteed Playwright cleanup via a mocked `sync_playwright`
(no browser is launched or downloaded).
"""

import inspect
import random
import sys
import types
import zlib

import pytest

from n8n_bridge.browser_worker import (
    BrowserTask,
    WorkerConfig,
    fetch_with_playwright,
    run_task,
)
from n8n_bridge.extractor import parse_page
from n8n_bridge.job_store import JobStore


def _always_fail(url, headers, timeout):
    raise RuntimeError("audit failure 2026-02-14")


# -- 1) Bounded exponential backoff with deterministic jitter + cap ---------

def test_jitter_within_bounds_and_seeded_reproducible(sleeper):
    recorded, fake_sleep = sleeper
    task_id = "audit-jitter-2026"
    config = WorkerConfig(
        max_retries=4, backoff_base=0.5, max_backoff=60.0, jitter_fraction=0.2)

    result = run_task(
        BrowserTask(name="jitter", url="https://example.com/x", task_id=task_id),
        config=config, fetcher=_always_fail, sleeper=fake_sleep)

    assert result["status"] == "failed"
    assert result["attempts"] == 4
    bases = [0.5, 1.0, 2.0]  # backoff_base * 2**(attempt-1), pre-cap
    assert len(result["delays"]) == len(bases)
    for delay, base in zip(result["delays"], bases):
        assert base <= delay <= base * (1 + 0.2) + 1e-12
        assert 0.0 <= delay <= 60.0
    # Deterministic: same seed (crc32(task_id)) reproduces the exact delays.
    rng = random.Random(zlib.crc32(task_id.encode("utf-8")))
    expected = [base * (1.0 + rng.random() * 0.2) for base in bases]
    assert result["delays"] == pytest.approx(expected)
    assert recorded == result["delays"]

    recorded2, fake_sleep2 = sleeper
    recorded2.clear()
    again = run_task(
        BrowserTask(name="jitter", url="https://example.com/x", task_id=task_id),
        config=WorkerConfig(
            max_retries=4, backoff_base=0.5, max_backoff=60.0, jitter_fraction=0.2),
        fetcher=_always_fail, sleeper=fake_sleep2)
    assert again["delays"] == result["delays"]


def test_backoff_cap_respected_with_huge_base(sleeper):
    _recorded, fake_sleep = sleeper
    config = WorkerConfig(
        max_retries=3, backoff_base=1e9, max_backoff=60.0, jitter_fraction=0.2)
    result = run_task(
        BrowserTask(name="huge", url="https://example.com/x", task_id="audit-cap-2026"),
        config=config, fetcher=_always_fail, sleeper=fake_sleep)
    assert result["attempts"] == 3
    assert result["delays"] == [60.0, 60.0]
    assert all(delay <= 60.0 for delay in result["delays"])


def test_max_retries_clamped_and_zero_means_single_attempt(sleeper):
    recorded, fake_sleep = sleeper
    assert WorkerConfig(max_retries=0).max_retries == 1
    assert WorkerConfig(max_retries=-5).max_retries == 1
    assert WorkerConfig(max_retries=99).max_retries == 10
    assert WorkerConfig().max_backoff == 60.0
    assert WorkerConfig().jitter_fraction == 0.2

    result = run_task(
        BrowserTask(name="zero", url="https://example.com/x", task_id="audit-zero-2026"),
        config=WorkerConfig(max_retries=0, jitter_fraction=0),
        fetcher=_always_fail, sleeper=fake_sleep)
    # Terminates after exactly one attempt (no infinite loop, no sleep).
    assert result["attempts"] == 1
    assert result["delays"] == []
    assert recorded == []


def test_sleeper_call_count_equals_attempts_minus_one(sample_html, sleeper):
    recorded, fake_sleep = sleeper
    calls = {"n": 0}

    def flaky(url, headers, timeout):
        calls["n"] += 1
        if calls["n"] < 3:
            raise RuntimeError("temporary 503 in 2026")
        return sample_html

    config = WorkerConfig(max_retries=3, backoff_base=0.01, jitter_fraction=0)
    ok = run_task(
        BrowserTask(name="flaky", url="https://example.com/x", task_id="audit-flaky-2026"),
        config=config, fetcher=flaky, sleeper=fake_sleep)
    assert ok["status"] == "succeeded" and ok["attempts"] == 3
    assert len(recorded) == ok["attempts"] - 1 == len(ok["delays"])

    recorded.clear()
    failed = run_task(
        BrowserTask(name="bad", url="https://example.com/x", task_id="audit-bad-2026"),
        config=WorkerConfig(max_retries=4, backoff_base=0.01, jitter_fraction=0),
        fetcher=_always_fail, sleeper=fake_sleep)
    assert failed["attempts"] == 4
    assert len(recorded) == failed["attempts"] - 1 == len(failed["delays"])


def test_negative_backoff_settings_never_produce_negative_delay(sleeper):
    _recorded, fake_sleep = sleeper
    config = WorkerConfig(
        max_retries=2, backoff_base=-1.0, max_backoff=-3.0, jitter_fraction=-0.5)
    assert config.backoff_base == 0.0
    assert config.max_backoff == 0.0
    assert config.jitter_fraction == 0.0
    result = run_task(
        BrowserTask(name="neg", url="https://example.com/x", task_id="audit-neg-2026"),
        config=config, fetcher=_always_fail, sleeper=fake_sleep)
    assert result["delays"] == [0.0]
    assert all(delay >= 0.0 for delay in result["delays"])


# -- 2) Idempotency across a simulated restart ------------------------------

def test_idempotency_across_restart(tmp_path, ok_fetcher):
    db_path = tmp_path / "restart-2026.db"
    payload = {"job_id": "restart-2026", "name": "competitor-monitor",
               "url": "https://example.com/catalog", "extract": "all"}
    calls = {"n": 0}

    def counting(url, headers, timeout):
        calls["n"] += 1
        return ok_fetcher(url, headers, timeout)

    store = JobStore(db_path)
    job, created = store.enqueue(payload)
    assert created is True
    done = store.process_job(job["job_id"], fetcher=counting)
    assert done["status"] == "succeeded"
    assert calls["n"] == 1
    store.close()  # simulate process restart

    reopened = JobStore(db_path)
    try:
        replay, created_after_restart = reopened.enqueue(payload)
        assert created_after_restart is False
        assert replay["job_id"] == "restart-2026"
        assert len(reopened.list_jobs()) == 1
        again = reopened.process_job("restart-2026", fetcher=counting)
        assert again["status"] == "succeeded"
        assert calls["n"] == 1  # fetcher NOT called again after restart
    finally:
        reopened.close()


# -- 3) JSON-LD: multiple blocks, malformed, empty, absent ------------------

def test_json_ld_multiple_blocks_one_bad_one_good():
    html = (
        '<script type="application/ld+json">{not valid json</script>'
        '<script type="application/ld+json">'
        '{"@type":"Product","name":"ACME 2026"}</script>'
        '<script type="application/ld+json">[broken,</script>'
    )
    page = parse_page(html)
    assert page["json_ld"] == [{"@type": "Product", "name": "ACME 2026"}]


def test_json_ld_empty_whitespace_and_absent():
    empty = (
        '<script type="application/ld+json"></script>'
        '<script type="application/ld+json">   \n\t </script><p>hi 2026</p>'
    )
    assert parse_page(empty)["json_ld"] == []
    assert parse_page("<p>no json-ld at all in 2026</p>")["json_ld"] == []
    assert parse_page("")["json_ld"] == []


# -- 4) Playwright guaranteed close (mocked sync_playwright, offline) -------

def _install_fake_playwright(monkeypatch, *, fail_goto=False, page_close_raises=False):
    state = {
        "page_closed": False, "context_closed": False,
        "browser_closed": False, "playwright_exited": False,
    }

    class FakePage:
        def goto(self, url, timeout=None, wait_until=None):
            if fail_goto:
                raise RuntimeError("goto failed 2026")

        def wait_for_load_state(self, state_name, timeout=None):
            return None

        def content(self):
            return "<html>fake 2026</html>"

        def close(self):
            state["page_closed"] = True
            if page_close_raises:
                raise RuntimeError("page close failed 2026")

    class FakeContext:
        def new_page(self):
            return FakePage()

        def close(self):
            state["context_closed"] = True

    class FakeBrowser:
        def new_context(self, user_agent=""):
            return FakeContext()

        def close(self):
            state["browser_closed"] = True

    class FakeChromium:
        def launch(self, headless=True):
            return FakeBrowser()

    class FakePlaywright:
        chromium = FakeChromium()

    class FakeSyncPlaywright:
        def __enter__(self):
            return FakePlaywright()

        def __exit__(self, *exc):
            state["playwright_exited"] = True
            return False

    fake_pkg = types.ModuleType("playwright")
    fake_sync_api = types.ModuleType("playwright.sync_api")
    fake_sync_api.sync_playwright = lambda: FakeSyncPlaywright()
    fake_pkg.sync_api = fake_sync_api
    monkeypatch.setitem(sys.modules, "playwright", fake_pkg)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", fake_sync_api)
    return state


def test_fetch_with_playwright_closes_all_on_success(monkeypatch):
    state = _install_fake_playwright(monkeypatch)
    html = fetch_with_playwright(
        "https://example.com/x", {"User-Agent": "audit-2026"}, timeout=5.0)
    assert html == "<html>fake 2026</html>"
    assert state["page_closed"] is True
    assert state["context_closed"] is True
    assert state["browser_closed"] is True
    assert state["playwright_exited"] is True


def test_fetch_with_playwright_closes_all_on_goto_error(monkeypatch):
    state = _install_fake_playwright(monkeypatch, fail_goto=True)
    with pytest.raises(RuntimeError, match="goto failed"):
        fetch_with_playwright(
            "https://example.com/x", {"User-Agent": "audit-2026"}, timeout=5.0)
    assert state["page_closed"] is True
    assert state["context_closed"] is True
    assert state["browser_closed"] is True
    assert state["playwright_exited"] is True


def test_fetch_with_playwright_guards_failing_close(monkeypatch):
    state = _install_fake_playwright(monkeypatch, page_close_raises=True)
    html = fetch_with_playwright(
        "https://example.com/x", {"User-Agent": "audit-2026"}, timeout=5.0)
    # A failing page.close() must neither mask the result nor leak the rest.
    assert html == "<html>fake 2026</html>"
    assert state["context_closed"] is True
    assert state["browser_closed"] is True
    assert state["playwright_exited"] is True


def test_fetch_with_playwright_source_uses_exitstack_and_finally():
    source = inspect.getsource(fetch_with_playwright)
    assert "ExitStack" in source
    assert "finally" in source
    assert ".close()" in source
