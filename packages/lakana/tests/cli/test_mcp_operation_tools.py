"""The MCP tools that show runs, checks, deploys, models and logs, over a fake platform API."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from conftest import TOKEN, FakeApi
from mcp_agent import assert_shows, call, error_of, page_of, walk, wire_size

from lakana.mcp._operations import MAX_LOG_BYTES
from lakana.mcp._tools import TOOLS

_ENV = "/api/v1/environments/dev"
_RUN_ID = "00000000-0000-0000-0000-0000000000aa"
_RUN_PATH = f"{_ENV}/runs/{_RUN_ID}"
_AT = "2026-10-03T12:00:00Z"
_FAILURE = {
    "code": "conversion",
    "cause": "A value does not fit the type of its column.",
    "next_step": "Look at the task's error.",
    "error_type": "ConversionException",
}
_TASK = {
    "asset": "gold.orders",
    "kind": "asset",
    "status": "failed",
    "attempt": 2,
    "max_attempts": 3,
    "timeout_seconds": 900,
    "next_attempt_at": None,
    "started_at": _AT,
    "finished_at": _AT,
    "error_message": "Could not convert 'Ada Lovelace' to INT32",
    "query_run_id": None,
    "rows_written": None,
    "snapshot_id": None,
    "failure": _FAILURE,
}
_RUN = {
    "id": _RUN_ID,
    "environment": "dev",
    "repository": "shop",
    "project_version_id": "00000000-0000-0000-0000-0000000000bb",
    "commit_sha": "a" * 40,
    "kind": "full",
    "job": "nightly",
    "status": "failed",
    "cancel_requested": False,
    "trigger": "schedule",
    "triggered_by": "admin",
    "run_as": "admin",
    "resumed_from_run_id": None,
    "selection": {"patterns": [], "upstream": False, "downstream": False},
    "error_message": None,
    "created_at": _AT,
    "started_at": _AT,
    "finished_at": _AT,
    "failed_tasks": 1,
    "ended_tasks": 2,
    "total_tasks": 2,
    "tasks": [_TASK, {**_TASK, "asset": "gold.stores", "status": "succeeded", "attempt": 1}],
}
_CHECK = {
    "run_id": _RUN_ID,
    "task": "gold.orders",
    "name": "gold.orders/not_null_id",
    "check": "not_null_id",
    "path": "models/orders.yaml",
    "table": "gold.orders",
    "table_id": None,
    "on_failure": "block",
    "outcome": "failed",
    "failing_rows": 3,
    "error": None,
    "checked_snapshot_id": "1",
    "restored_to_snapshot_id": None,
    "rollback_outcome": None,
    "policy_applied": True,
    "policy_note": None,
    "query_run_id": None,
    "started_at": _AT,
    "finished_at": _AT,
}
_DEPLOY = {
    "id": "d-1",
    "environment": "dev",
    "repository": "shop",
    "kind": "deploy",
    "status": "failed",
    "requested_ref": "main",
    "resolved_sha": "b" * 40,
    "rollback_to_project_version_id": None,
    "error_message": "models/orders.sql: unknown column",
    "diff": {"added": ["gold.orders"], "removed": [], "sql_changed": ["gold.stores"]},
    "project_version_id": None,
    "principal_id": None,
    "warnings": ["gold.old is no longer built."],
    "jobs": ["nightly"],
    "created_at": _AT,
    "started_at": _AT,
    "finished_at": _AT,
}
_MODEL = {
    "name": "churn",
    "namespace": "models",
    "uuid": "u",
    "current_version": 2,
    "versions": 2,
    "latest_format": "pickle",
    "runs_code_versions": 1,
    "defined_by": {"repository": "shop", "path": "assets/m.py"},
}

_CALLS: dict[str, tuple[dict[str, Any], str, dict[str, Any]]] = {
    "list_runs": ({}, f"{_ENV}/runs", page_of(_RUN)),
    "get_run": ({"run_id": _RUN_ID}, _RUN_PATH, _RUN),
    "list_failed_tasks": (
        {},
        "/api/v1/runs/failed",
        page_of({"run": _RUN, "task": "gold.orders", "failure": _FAILURE}),
    ),
    "get_check_results": ({}, f"{_ENV}/checks", {**page_of(_CHECK), "hidden": 0}),
    "list_deploys": ({}, f"{_ENV}/deploys", page_of(_DEPLOY)),
    "get_deploy": ({"deploy_id": "d-1"}, f"{_ENV}/deploys/d-1", _DEPLOY),
    "list_models": ({}, f"{_ENV}/models", page_of(_MODEL)),
}
"""The arguments, the route and its body for each tool but the one that reads a log."""


@pytest.mark.parametrize("tool", list(_CALLS))
def test_a_tool_answers_with_what_the_api_says(tool: str) -> None:
    """Every field shown has the API's value; the client checks the answer against the schema."""
    arguments, path, body = _CALLS[tool]
    api = FakeApi()
    api.on("GET", path, json=body)
    result = call(api, tool, {"environment": "dev", **arguments})
    assert not result.is_error, result.content
    answer = result.structured_content
    assert json.loads(result.content[0].text) == answer
    assert (answer["next_cursor"], answer["truncated"], answer["note"]) == (None, False, None)
    assert_shows(answer, body)


def test_the_filters_reach_the_api_under_its_names() -> None:
    api = FakeApi()
    for _, path, body in _CALLS.values():
        api.on("GET", path, json=body)
    asked: list[tuple[str, dict[str, Any]]] = [
        (
            "list_runs",
            {"repository": "shop", "status": "failed,running", "trigger": "deploy", "job": "n"},
        ),
        ("list_runs", {"limit": 7, "cursor": "c"}),
        ("list_failed_tasks", {"limit": 7, "cursor": "c"}),
        ("get_check_results", {"table": "gold.orders", "limit": 7, "cursor": "c"}),
        ("list_deploys", {"repository": "shop", "limit": 7, "cursor": "c"}),
        ("list_models", {"namespace": "models", "q": "ch", "limit": 7, "cursor": "c"}),
    ]
    for tool, arguments in asked:
        result = call(api, tool, {"environment": "dev", **arguments})
        assert not result.is_error, result.content
        sent = dict(api.requests[-1].url.params)
        assert {key: str(value) for key, value in arguments.items()}.items() <= sent.items()
    assert call(
        api, "list_runs", {"environment": "dev", "since": "2026-12-01T00:00:00Z"}
    ).structured_content["items"]
    assert api.requests[-1].url.params["since"].startswith("2026-12-01T00:00:00")
    refused = call(api, "list_runs", {"environment": "dev", "since": "2026-12-01T00:00:00"})
    assert error_of(refused)["code"] == "invalid_arguments"


def test_a_long_error_of_a_task_is_shortened_and_marked() -> None:
    """A run of many failed tasks would otherwise be all traceback."""
    api = FakeApi()
    api.on("GET", _RUN_PATH, json={**_RUN, "tasks": [{**_TASK, "error_message": "ü" * 5000}]})
    result = call(api, "get_run", {"environment": "dev", "run_id": _RUN_ID})
    (task,) = result.structured_content["tasks"]
    assert task["error_message"] == "ü" * 1000 + "... (cut)"


def test_a_run_of_very_many_tasks_is_paged_while_it_runs() -> None:
    """Each task once, although their states change between two pages."""
    names = [f"gold.t{i:04}" for i in range(1500)]
    api, states = FakeApi(), iter(["pending", "running", "failed", *["succeeded"] * 50])

    def respond(request: httpx.Request) -> httpx.Response:
        status = next(states)
        tasks = [{**_TASK, "asset": name, "status": status} for name in names]
        return httpx.Response(200, json={**_RUN, "tasks": tasks})

    api.routes["GET", _RUN_PATH] = respond
    pages = walk(api, "get_run", {"environment": "dev", "run_id": _RUN_ID})
    assert len(pages) > 1
    assert [task["asset"] for page in pages for task in page["tasks"]] == names


def test_the_checks_of_one_run_are_paged_and_only_counts_are_shown() -> None:
    checks = [{**_CHECK, "name": f"n{i}", "check": f"c{i}"} for i in range(7)]
    other = {**_CHECK, "name": "other", "table": "gold.stores"}
    api = FakeApi()
    tasks = [{**_TASK, "checks": checks}, {**_TASK, "asset": "gold.stores", "checks": [other]}]
    api.on("GET", _RUN_PATH, json={**_RUN, "tasks": tasks})
    asked = {"environment": "dev", "run_id": _RUN_ID, "table": "gold.orders", "limit": 3}
    pages = walk(api, "get_check_results", asked)
    shown = [item for page in pages for item in page["items"]]
    assert [item["check"] for item in shown] == [f"c{i}" for i in range(7)]
    assert {item["failing_rows"] for item in shown} == {3}
    assert not any(page["note"] for page in pages[-1:])
    moved = {**asked, "table": "gold.stores", "cursor": pages[0]["next_cursor"]}
    assert error_of(call(api, "get_check_results", moved))["code"] == "cursor_mismatch"


def test_results_the_person_may_not_see_are_mentioned() -> None:
    api = FakeApi()
    api.on("GET", f"{_ENV}/checks", json={**page_of(_CHECK), "hidden": 4})
    answer = call(api, "get_check_results", {"environment": "dev"}).structured_content
    assert answer["note"].startswith("4 check results of this page may not be shown")


def test_results_of_a_run_the_person_may_not_see_are_counted_by_its_tasks() -> None:
    """With `table` only that table's task counts."""
    tasks = [
        {**_TASK, "checks": [_CHECK], "hidden_checks": 1},
        {**_TASK, "asset": "gold.stores", "hidden_checks": 2},
    ]
    api = FakeApi()
    api.on("GET", _RUN_PATH, json={**_RUN, "tasks": tasks})
    asked = {"environment": "dev", "run_id": _RUN_ID}
    run = call(api, "get_run", asked).structured_content
    assert [task["hidden_checks"] for task in run["tasks"]] == [1, 2]
    checks = call(api, "get_check_results", asked).structured_content
    for answer in (run, checks):
        assert answer["note"].startswith("3 check results of this run may not be shown")
    one = call(api, "get_check_results", {**asked, "table": "gold.orders"}).structured_content
    assert one["note"].startswith("1 check result of this run may not be shown")


def test_metadata_only_withholds_the_errors_that_may_quote_a_value() -> None:
    """And says so where an agent reads what the field is."""
    api = FakeApi()
    api.on("GET", _RUN_PATH, json=_RUN)
    api.on("GET", f"{_ENV}/checks", json={**page_of({**_CHECK, "error": "bad 'Ada'"}), "hidden": 0})
    runs = {"environment": "dev", "run_id": _RUN_ID}
    whole = call(api, "get_run", runs).structured_content
    assert "Ada" in whole["tasks"][0]["error_message"]
    result = call(api, "get_run", runs, metadata_only=True)
    assert "Ada" not in result.model_dump_json()
    task = result.structured_content["tasks"][0]
    assert (task["error_message"], task["failure"]["cause"]) == (None, _FAILURE["cause"])
    result = call(api, "get_check_results", {"environment": "dev"}, metadata_only=True)
    assert "Ada" not in result.model_dump_json()
    assert result.structured_content["items"][0]["error"] is None
    for tool in TOOLS:
        assert all("--metadata-only" in tool.notes[path] for path in tool.quoting)


_LOG = {"environment": "dev", "run_id": _RUN_ID, "asset": "gold.orders"}


def _logged(stored: list[bytes], *, complete: bool = False) -> FakeApi:
    """Build an API that serves a log as the server does.

    Parameters
    ----------
    stored
        The log's bytes, its only element; a test may put a longer log in its place.
    complete
        Whether the task has ended.

    Returns
    -------
    FakeApi
        The API.
    """

    def respond(request: httpx.Request) -> httpx.Response:
        data = stored[0]
        offset = int(request.url.params.get("offset", 0))
        start = min(offset, len(data))
        while 0 < start < len(data) and data[start] & 0xC0 == 0x80:
            start -= 1  # not inside a character
        end = min(len(data), start + (1 << 20))
        while end < len(data) and data[end] & 0xC0 == 0x80:
            end -= 1
        body = {
            "run_id": _RUN_ID,
            "asset": "gold.orders",
            "text": data[start:end].decode(),
            "attempts": [],
            "next_offset": end,
            "more": end < len(data),
            "complete": complete and end == len(data),
            "reset": offset > len(data),
        }
        return httpx.Response(200, json=body)

    api = FakeApi()
    api.routes["GET", f"{_RUN_PATH}/tasks/gold.orders/log"] = respond
    return api


@pytest.mark.parametrize("complete", [True, False])
def test_a_short_log_is_shown_whole(complete: bool) -> None:
    api = _logged(["first\nzweite Zeile: für 日本\n".encode()], complete=complete)
    answer = call(api, "read_task_log", _LOG).structured_content
    assert answer == {
        "text": "first\nzweite Zeile: für 日本\n",
        "complete": complete,
        "next_cursor": None,
        "truncated": False,
        "note": None,
    }


def test_a_task_that_printed_nothing_has_an_empty_log() -> None:
    answer = call(_logged([b""]), "read_task_log", _LOG).structured_content
    assert (answer["text"], answer["next_cursor"]) == ("", None)


@pytest.mark.parametrize(
    "line",
    ["{} plain text of a line\n", "{} 日本語ü\n", "{}日本語ü", "{}\x1b[31m\x00\x01\n"],
    ids=["ascii", "wide", "one endless line", "control characters"],
)
def test_the_pages_of_a_growing_log_lose_and_repeat_nothing(line: str) -> None:
    """The first page is the end; the older text follows, whatever the task writes meanwhile."""
    log = "".join(line.format(i) for i in range(20_000))
    stored = [log.encode()]
    api = _logged(stored)
    pages: list[str] = []
    cursor: dict[str, str] = {}
    while True:
        result = call(api, "read_task_log", {**_LOG, **cursor})
        assert not result.is_error, result.content
        assert wire_size(result) < 256 * 1024
        answer = result.structured_content
        assert len(answer["text"].encode()) <= MAX_LOG_BYTES
        assert len(answer["text"]) > 1000 or answer["next_cursor"] is None
        pages.append(answer["text"])
        if answer["next_cursor"] is None:
            break
        cursor = {"cursor": answer["next_cursor"]}
        stored[0] += "später\n".encode()
    assert len(pages) > 3
    assert "".join(reversed(pages)) == log


def test_a_log_that_cannot_be_read_is_an_error_and_not_an_empty_log() -> None:
    api = FakeApi()

    def respond(request: httpx.Request) -> httpx.Response:
        offset = int(request.url.params["offset"])
        body = {
            "run_id": _RUN_ID,
            "asset": "gold.orders",
            "text": "",
            "attempts": [],
            "next_offset": offset,
            "more": False,
            "complete": False,
            "reset": False,
        }
        return httpx.Response(200, json=body)

    api.routes["GET", f"{_RUN_PATH}/tasks/gold.orders/log"] = respond
    error = error_of(call(api, "read_task_log", _LOG))
    assert (error["code"], error["status"]) == (None, None)
    assert "could not read the log" in error["detail"]


def test_a_cursor_past_the_end_of_a_log_that_was_replaced_is_refused() -> None:
    stored = [b"a line\n" * 30_000]
    api = _logged(stored)
    cursor = call(api, "read_task_log", _LOG).structured_content["next_cursor"]
    stored[0] = b"new\n"
    error = error_of(call(api, "read_task_log", {**_LOG, "cursor": cursor}))
    assert error["code"] == "cursor_mismatch"


@pytest.mark.parametrize("tool", [*_CALLS, "read_task_log"])
def test_a_refusal_keeps_its_code_and_shows_no_secret(tool: str) -> None:
    arguments, path, _ = _CALLS.get(tool, ({**_LOG}, f"{_RUN_PATH}/tasks/gold.orders/log", {}))
    api = FakeApi()
    refusal = {"code": "permission_denied", "detail": f"Not for {TOKEN}."}
    api.on("GET", path, status=403, json=refusal)
    error = error_of(call(api, tool, {"environment": "dev", **arguments}))
    assert error == {"code": "permission_denied", "detail": "Not for ***.", "status": 403}
