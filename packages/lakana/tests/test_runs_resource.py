"""The SDK's runs resource: the figures an attempt used."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from test_resources_jobs import _RUN

from lakana._config import ResolvedConfig
from lakana._http import HttpTransport
from lakana._models import Failure
from lakana.errors import RunFailed
from lakana.resources.queries import _status_from_json
from lakana.resources.runs import Runs, _run_from_json

_CONFIG = ResolvedConfig(url="http://api.example", token="lakana_pat_abc_supersecret")
_TASK: dict[str, Any] = {
    "asset": "silver.clean",
    "status": "succeeded",
    "attempt": 2,
    "max_attempts": 3,
    "timeout_seconds": 900,
    "next_attempt_at": None,
    "started_at": "2026-10-14T12:00:00+00:00",
    "finished_at": "2026-10-14T12:00:02+00:00",
    "error_message": None,
    "query_run_id": None,
    "rows_written": 2,
}
_ATTEMPT: dict[str, Any] = {
    "attempt": 1,
    "worker": "w1",
    "started_at": "2026-10-14T12:00:00+00:00",
    "finished_at": "2026-10-14T12:00:02+00:00",
    "outcome": "succeeded",
    "rows_written": 2,
    "error_message": None,
}


def test_a_task_carries_the_figures_of_each_attempt() -> None:
    """The run detail's `attempts` become `AttemptResources`, unknown figures `None`."""
    attempts = [
        {"attempt": 1, "peak_memory_bytes": None, "cpu_seconds": None, "bytes_read": None},
        {
            "attempt": 2,
            "peak_memory_bytes": 432013312,
            "cpu_seconds": 3.1,
            "bytes_read": 1288490188,
            "engine_version": "2.0.1",
            "lakana_version": "0.26.0",
        },
    ]
    run = _run_from_json({**_RUN, "tasks": [{**_TASK, "attempts": attempts}]})
    first, second = run.tasks[0].attempts
    assert (first.attempt, first.peak_memory_bytes, first.cpu_seconds, first.bytes_read) == (
        1,
        None,
        None,
        None,
    )
    assert (first.engine_version, first.lakana_version) == (None, None)
    assert (second.engine_version, second.lakana_version) == ("2.0.1", "0.26.0")
    assert (second.peak_memory_bytes, second.cpu_seconds, second.bytes_read) == (
        432013312,
        3.1,
        1288490188,
    )


def test_a_task_from_an_older_server_has_no_attempts() -> None:
    """A body without the key reads as an empty tuple."""
    assert _run_from_json({**_RUN, "tasks": [_TASK]}).tasks[0].attempts == ()


def _log(attempt: dict[str, Any]) -> Any:  # ruff: ignore[any-type]
    """Read a task log whose only attempt is `attempt`.

    Parameters
    ----------
    attempt
        The attempt body.

    Returns
    -------
    TaskLog
        The parsed log.
    """
    body = {
        "run_id": _RUN["id"],
        "asset": "silver.clean",
        "text": "",
        "attempts": [attempt],
        "next_offset": 0,
        "more": False,
        "complete": True,
        "reset": False,
    }
    client = httpx.Client(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=body)),
        base_url=_CONFIG.url,
    )
    return Runs(HttpTransport(_CONFIG, http_client=client)).log("dev", _RUN["id"], "silver.clean")


def test_a_logged_attempt_parses_the_figures_and_defaults_missing_keys_to_none() -> None:
    """`TaskAttempt` has the figures; an older server's attempt has `None`."""
    measured = _log(
        {
            **_ATTEMPT,
            "peak_memory_bytes": 5,
            "cpu_seconds": 0.5,
            "bytes_read": 0,
            "lakana_version": "0.26.0",
        }
    ).attempts[0]
    assert (measured.peak_memory_bytes, measured.cpu_seconds, measured.bytes_read) == (5, 0.5, 0)
    assert (measured.engine_version, measured.lakana_version) == (None, "0.26.0")
    older = _log(_ATTEMPT).attempts[0]
    assert (older.peak_memory_bytes, older.cpu_seconds, older.bytes_read) == (None, None, None)


def test_a_query_status_parses_the_figures() -> None:
    """`QueryStatus` carries the three figures; an older server's status has `None`."""
    base = {"query_id": "q1", "status": "SUCCEEDED"}
    older = _status_from_json(base)
    assert (older.peak_memory_bytes, older.cpu_seconds, older.bytes_read) == (None, None, None)
    status = _status_from_json(
        {
            **base,
            "peak_memory_bytes": 7,
            "cpu_seconds": 1.5,
            "bytes_read": 9,
            "engine_version": "2.0.1",
            "lakana_version": "0.26.0",
            "second_try_threads": 2,
        }
    )
    assert (older.second_try_threads, status.second_try_threads) == (None, 2)
    assert (older.engine_version, older.lakana_version) == (None, None)
    assert (status.engine_version, status.lakana_version) == ("2.0.1", "0.26.0")
    assert (status.peak_memory_bytes, status.cpu_seconds, status.bytes_read) == (7, 1.5, 9)


def test_task_history_asks_for_a_page_and_parses_the_entries() -> None:
    """The route, the query and the entries (`None` for a figure not measured)."""
    seen: list[httpx.Request] = []
    entry = {
        "run_id": _RUN["id"],
        "attempt": 2,
        "status": "failed",
        "started_at": "2026-11-01T12:00:00+00:00",
        "finished_at": "2026-11-01T12:00:12+00:00",
        "duration_seconds": 12.0,
        "peak_memory_bytes": 432013312,
        "cpu_seconds": 3.1,
        "bytes_read": None,
        "engine_version": "2.0.1",
        "failure_code": "out_of_memory",
    }
    running = {**entry, "attempt": 3, "status": "running", "finished_at": None}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"items": [running, entry], "next_cursor": "abc"})

    client = httpx.Client(transport=httpx.MockTransport(handler), base_url=_CONFIG.url)
    page = Runs(HttpTransport(_CONFIG, http_client=client)).task_history(
        "dev", "nightly", "silver.clean", repository="analytics", limit=2, cursor="c0"
    )
    (request,) = seen
    assert request.url.path == "/api/v1/environments/dev/jobs/nightly/tasks/silver.clean/attempts"
    assert dict(request.url.params) == {"repository": "analytics", "limit": "2", "cursor": "c0"}
    assert page.next_cursor == "abc"
    newest, older = page.items
    assert (newest.status, newest.finished_at, newest.duration_seconds) == ("running", None, 12.0)
    assert (older.run_id, older.attempt, older.failure_code) == (_RUN["id"], 2, "out_of_memory")
    assert (older.engine_version, older.lakana_version) == ("2.0.1", None)
    assert (older.peak_memory_bytes, older.cpu_seconds, older.bytes_read) == (
        432013312,
        3.1,
        None,
    )
    assert older.started_at.isoformat() == "2026-11-01T12:00:00+00:00"


def test_a_listed_run_reads_actions_and_an_older_server_gives_none() -> None:
    assert _run_from_json(_RUN).actions == ()
    assert _run_from_json({**_RUN, "actions": ["cancel"]}).actions == ("cancel",)


def test_run_reads_task_counts_and_an_older_server_gives_zero() -> None:
    older = _run_from_json(_RUN)
    assert (older.total_tasks, older.ended_tasks) == (0, 0)
    counted = _run_from_json({**_RUN, "total_tasks": 5, "ended_tasks": 3})
    assert (counted.total_tasks, counted.ended_tasks) == (5, 3)


def test_failed_reads_items_task_failure_and_the_cursor() -> None:
    seen: list[httpx.Request] = []
    failure = {"code": "timeout", "cause": "It ran too long.", "next_step": "Raise the timeout."}
    body = {
        "items": [
            {"run": {**_RUN, "status": "failed"}, "task": "silver.clean", "failure": failure},
            {
                "run": {**_RUN, "status": "failed", "error_message": "Code changed."},
                "task": None,
                "failure": None,
            },
        ],
        "next_cursor": "f1",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=body)

    client = httpx.Client(transport=httpx.MockTransport(handler), base_url=_CONFIG.url)
    failed = Runs(HttpTransport(_CONFIG, http_client=client)).failed(environment="prod", limit=7)
    assert seen[0].url.path == "/api/v1/runs/failed"
    assert dict(seen[0].url.params) == {"environment": "prod", "limit": "7"}
    assert failed.next_cursor == "f1"
    first, second = failed.items
    assert (first.task, first.failure) == (
        "silver.clean",
        Failure("timeout", "It ran too long.", "Raise the timeout."),
    )
    assert first.run.status == "failed"
    assert (second.task, second.failure, second.run.error_message) == (None, None, "Code changed.")


def test_wait_raises_for_a_failed_run_once_its_drift_is_judged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed run's succeeded tasks may have queued drift too: it is waited for first (#1069)."""
    bodies = iter(
        [{**_RUN, "status": "failed", "drift_due": 1}, {**_RUN, "status": "failed", "drift_due": 0}]
    )
    seen: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=next(bodies))

    monkeypatch.setattr("lakana.resources.runs.time.sleep", lambda _: None)
    client = httpx.Client(transport=httpx.MockTransport(handler), base_url=_CONFIG.url)
    runs = Runs(HttpTransport(_CONFIG, http_client=client))
    with pytest.raises(RunFailed, match="failed"):
        runs.wait("dev", _RUN["id"], on_update=lambda r: seen.append(r.drift_due))
    assert seen == [1, 0]
    assert _run_from_json(_RUN).drift_due == 0
