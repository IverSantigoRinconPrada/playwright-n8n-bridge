"""Browser worker: retries/backoff, header rotation, evidence, concurrency."""

import json

from n8n_bridge.browser_worker import (
    BrowserTask,
    WorkerConfig,
    fetch_local_or_file,
    run_task,
    run_tasks,
)


def test_run_task_success_first_try(sample_html, sleeper):
    delays, fake_sleep = sleeper
    task = BrowserTask(name="catalog", url="https://example.com/x", task_id="t1")
    result = run_task(task, fetcher=lambda u, h, t: sample_html, sleeper=fake_sleep)
    assert result["status"] == "succeeded"
    assert result["attempts"] == 1
    assert result["delays"] == [] and delays == []
    assert result["extracted"]["tables"][0][0][0] == "Product"


def test_retry_exponential_backoff_then_success(sample_html, sleeper):
    delays, fake_sleep = sleeper
    calls = {"n": 0}

    def flaky(url, headers, timeout):
        calls["n"] += 1
        if calls["n"] < 3:
            raise RuntimeError("temporary 503")
        return sample_html

    config = WorkerConfig(max_retries=3, backoff_base=0.5, jitter_fraction=0)
    task = BrowserTask(name="flaky", url="https://example.com/x", task_id="t2")
    result = run_task(task, config=config, fetcher=flaky, sleeper=fake_sleep)
    assert result["status"] == "succeeded"
    assert result["attempts"] == 3
    assert result["delays"] == [0.5, 1.0]
    assert delays == [0.5, 1.0]


def test_failure_captures_evidence(tmp_path, sleeper):
    _delays, fake_sleep = sleeper
    evidence = tmp_path / "evidence"

    def always_fail(url, headers, timeout):
        raise RuntimeError("connection refused 2026-02-14")

    config = WorkerConfig(max_retries=2, backoff_base=0.01, jitter_fraction=0, evidence_dir=str(evidence))
    task = BrowserTask(name="broken job", url="https://example.com/x", task_id="t3")
    result = run_task(task, config=config, fetcher=always_fail, sleeper=fake_sleep)
    assert result["status"] == "failed"
    assert result["attempts"] == 2
    assert result["delays"] == [0.01]
    assert "connection refused" in result["error"]
    assert result["evidence_path"] and result["evidence_path"].endswith("_error.json")
    meta = json.loads(open(result["evidence_path"], encoding="utf-8").read())
    assert meta["task_id"] == "t3"
    assert meta["error"]


def test_header_rotation_is_deterministic(sample_html, sleeper):
    _d, fake_sleep = sleeper
    seen: list[str] = []

    def recording(url, headers, timeout):
        seen.append(headers["User-Agent"])
        return sample_html

    config = WorkerConfig(user_agents=["UA-A", "UA-B", "UA-C"])
    for i in range(3):
        run_task(BrowserTask(name=f"t{i}", url="https://e.com", task_id=f"r{i}"),
                 config=config, fetcher=recording, sleeper=fake_sleep)
    assert seen == ["UA-A", "UA-B", "UA-C"] or len(set(seen)) == 3
    # Rotation helper itself cycles deterministically:
    assert [config.user_agent_for(i) for i in range(4)] == ["UA-A", "UA-B", "UA-C", "UA-A"]


def test_run_tasks_concurrency_preserves_order(sample_html, sleeper):
    _d, fake_sleep = sleeper
    tasks = [BrowserTask(name=f"job-{i}", url="https://e.com", task_id=f"c{i}") for i in range(5)]
    config = WorkerConfig(max_concurrency=2)
    results = run_tasks(tasks, config=config,
                        fetcher=lambda u, h, t: sample_html, sleeper=fake_sleep)
    assert [r["task_id"] for r in results] == [f"c{i}" for i in range(5)]
    assert all(r["status"] == "succeeded" for r in results)


def test_local_file_fetch_and_run(tmp_path, sample_html, sleeper):
    _d, fake_sleep = sleeper
    page = tmp_path / "page.html"
    page.write_text(sample_html, encoding="utf-8")
    assert "ACME Catalog" in fetch_local_or_file(page.as_uri())
    assert "ACME Catalog" in fetch_local_or_file(str(page))
    result = run_task(BrowserTask(name="local", url=page.as_uri(), task_id="loc1"),
                      config=WorkerConfig(), sleeper=fake_sleep)
    assert result["status"] == "succeeded"
    assert result["extracted"]["title"] == "ACME Catalog 2026-02-14"
