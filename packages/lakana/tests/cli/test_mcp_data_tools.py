"""The MCP tools that show rows, over a fake platform API."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from typing import Any

import anyio
import anyio.to_thread
import httpx
import pytest
from conftest import TOKEN, FakeApi
from mcp import Client as Agent
from mcp import MCPError
from mcp_agent import call, error_of, wire_size

from lakana.mcp import _data
from lakana.mcp._answers import MAX_ANSWER_BYTES
from lakana.mcp._server import Calls, build_server

_QUERIES = "/api/v1/environments/dev/queries"
_QUERY = f"{_QUERIES}/q-1"
_PREVIEW = "/api/v1/environments/dev/namespaces/gold/tables/orders/preview"
_SQL = {"environment": "dev", "sql": "SELECT 1"}
_READ = {"environment": "dev", "query_id": "q-1"}


def _status(status: str, **more: object) -> dict[str, Any]:
    """Build the body of a query's status.

    Parameters
    ----------
    status
        The status.
    **more
        Further fields.

    Returns
    -------
    dict
        The body.
    """
    return {"query_id": "q-1", "status": status, **more}


def _served(rows: list[list[Any]], columns: list[str], *, offset: int, limit: int) -> dict:
    """Build a result page as the API does.

    Parameters
    ----------
    rows
        Every row of the result.
    columns
        The names of the columns.
    offset
        The first row of the page.
    limit
        The most rows of the page.

    Returns
    -------
    dict
        The body.
    """
    end = offset + limit
    return {
        "columns": [{"name": name, "type": "string"} for name in columns],
        "columns_cut": 0,
        "masked_columns": [{"table": "gold.orders", "column": "email"}],
        "masked_columns_cut": 0,
        "rows": rows[offset:end],
        "row_cut": [],
        "row_count": len(rows),
        "next_offset": end if end < len(rows) else None,
        "duration_ms": 12,
        "preview": None,
    }


def _api(
    rows: list[list[Any]], columns: list[str], statuses: tuple[str, ...] = ("SUCCEEDED",)
) -> FakeApi:
    """Build an API with one query, `q-1`.

    Parameters
    ----------
    rows
        The rows of its result.
    columns
        The names of its columns.
    statuses
        Its status at each look; the last stays.

    Returns
    -------
    FakeApi
        The API.
    """
    left = list(statuses)

    def status(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_status(left.pop(0) if len(left) > 1 else left[0]))

    def result(request: httpx.Request) -> httpx.Response:
        asked = request.url.params
        assert asked["format"] == "json"
        page = _served(rows, columns, offset=int(asked["offset"]), limit=int(asked["limit"]))
        return httpx.Response(200, json=page)

    api = FakeApi()
    api.on("POST", _QUERIES, status=202, json={"query_id": "q-1"})
    api.on("POST", _PREVIEW, status=202, json={"query_id": "q-1"})
    api.on("POST", f"{_QUERY}/cancel", json=_status("CANCELLED"))
    api.routes["GET", _QUERY] = status
    api.routes["GET", f"{_QUERY}/result"] = result
    return api


def _asked(api: FakeApi, method: str, path: str) -> int:
    """Count the requests an API got.

    Parameters
    ----------
    api
        The API.
    method
        Their method.
    path
        Their path.

    Returns
    -------
    int
        How many.
    """
    return sum((r.method, r.url.path) == (method, path) for r in api.requests)


@pytest.fixture
def late(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let every look at the clock find that the 30 seconds are over.

    Parameters
    ----------
    monkeypatch
        Restores the clock.
    """
    times = iter(range(0, 100_000, 31))
    monkeypatch.setattr(_data, "_clock", lambda: float(next(times)))


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("run_query", _SQL),
        ("preview_table", {"environment": "dev", "table": "gold.orders"}),
        ("get_query_result", _READ),
    ],
)
def test_the_rows_are_those_of_the_sdk_cell_by_cell(
    tool: str, arguments: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """As the API spells them, after a wait in which the query was queued and then ran."""
    monkeypatch.setattr(_data, "_FIRST_PAUSE", 0.0)
    values = [
        ["9223372036854775807", "1.10", "2026-12-26T08:00:00+00:00", "NaN", None, True, 1.5],
        ["-1", "0.00", "x", {"binary": 3}, ["a", {"cut": True}], {"k": {"ü": "日本"}}, 7],
    ]
    api = _api(values, list("abcdefg"), ("QUEUED", "RUNNING", "SUCCEEDED"))
    result = call(api, tool, arguments)
    assert not result.is_error, result.content
    answer = result.structured_content
    assert json.loads(result.content[0].text) == answer
    page = api.client().queries.get("dev", "q-1").page(limit=50)
    assert [tuple(row) for row in answer["rows"]] == list(page.rows)
    assert answer["columns"] == [{"name": c.name, "type": c.type} for c in page.columns]
    assert answer["masked_columns"] == [{"table": "gold.orders", "column": "email"}]
    assert (answer["query_id"], answer["status"], answer["row_count"]) == ("q-1", "SUCCEEDED", 2)
    assert answer["next_cursor"] is None
    # The API cut the list in the fifth column, which is as much a cut as one made here.
    assert answer["truncated"]
    assert answer["note"].startswith("Cells of `e` are cut")


def test_a_query_sends_the_sql_and_nothing_that_could_write() -> None:
    api = _api([["1"]], ["n"])
    call(api, "run_query", _SQL)
    assert json.loads(api.requests[0].content) == {"sql": "SELECT 1"}
    for name in ("into", "mode", "break_glass_reason", "evolve_schema"):
        error = error_of(call(api, "run_query", {**_SQL, name: "gold.x"}))
        assert error["code"] == "invalid_arguments"
    assert _asked(api, "POST", _QUERIES) == 1


@pytest.mark.parametrize("tool", ["run_query", "get_query_result"])
@pytest.mark.parametrize(
    ("ended", "expected"),
    [
        (
            _status("FAILED", error_message="Only reads.", error_cause="invalid_query"),
            {"code": "invalid_query", "detail": "Only reads.", "status": None},
        ),
        (
            _status("FAILED", error_message=f"Boom {TOKEN}"),
            {"code": None, "detail": "Boom ***", "status": None},
        ),
        (
            _status("CANCELLED"),
            {
                "code": "cancelled",
                "detail": "The query ended without a result (CANCELLED).",
                "status": None,
            },
        ),
    ],
)
def test_a_query_that_failed_is_an_error_with_the_cause_of_the_api(
    tool: str, ended: dict[str, Any], expected: dict[str, Any]
) -> None:
    api = _api([], [])
    api.on("GET", _QUERY, json=ended)
    error = error_of(call(api, tool, _SQL if tool == "run_query" else _READ))
    assert error == expected


def test_a_query_that_takes_longer_than_the_wait_answers_with_its_id(late: None) -> None:
    api = _api([["1"]], ["n"], ("RUNNING", "SUCCEEDED"))
    answer = call(api, "run_query", _SQL).structured_content
    assert (answer["query_id"], answer["status"], answer["rows"]) == ("q-1", "RUNNING", None)
    assert "get_query_result" in answer["note"]
    assert _asked(api, "POST", f"{_QUERY}/cancel") == 0
    later = call(api, "get_query_result", _READ).structured_content
    assert (later["status"], later["rows"]) == ("SUCCEEDED", [["1"]])
    assert _asked(api, "POST", _QUERIES) == 1


def test_a_queued_query_says_what_it_waits_for(late: None) -> None:
    api = _api([], [])
    reason = {"code": "no_worker", "message": "No worker is running."}
    api.on("GET", _QUERY, json=_status("QUEUED", waiting_for=reason))
    answer = call(api, "run_query", _SQL).structured_content
    assert answer["waiting_for"] == {"message": "No worker is running."}


@pytest.mark.parametrize("path", [_QUERY, f"{_QUERY}/result"])
def test_an_api_that_fails_after_the_submission_does_not_lose_the_query(
    path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without the id an agent would run the query, and pay for it, once more."""
    monkeypatch.setattr("lakana._http._RETRY_BACKOFFS_SECONDS", (0.0,))
    api = _api([["1"]], ["n"])
    api.on("GET", path, status=502, content=b"<html>Bad gateway</html>")
    answer = call(api, "run_query", _SQL).structured_content
    assert (answer["query_id"], answer["status"], answer["rows"]) == ("q-1", None, None)
    assert "do not run it again" in answer["note"]
    api.on("GET", path, status=403, json={"code": "permission_denied", "detail": "No."})
    assert error_of(call(api, "run_query", _SQL))["code"] == "permission_denied"


def _cancel_during(tool: str, arguments: dict[str, Any], api: FakeApi, seen: Callable) -> None:
    """Call a tool, and cancel the call while the query runs.

    Parameters
    ----------
    tool
        The tool.
    arguments
        Its arguments.
    api
        The API, whose query never ends.
    seen
        Waits until the API saw what the test waits for.
    """
    looked = threading.Event()

    def running(request: httpx.Request) -> httpx.Response:
        looked.set()
        return httpx.Response(200, json=_status("RUNNING"))

    api.routes["GET", _QUERY] = running

    async def run() -> None:
        async with Agent(build_server(api.client())) as agent:
            with anyio.fail_after(5):
                async with anyio.create_task_group() as group:
                    group.start_soon(agent.call_tool, tool, arguments)
                    await anyio.to_thread.run_sync(looked.wait)
                    group.cancel_scope.cancel()
                await anyio.to_thread.run_sync(seen)

    anyio.run(run)


def test_an_agent_that_cancels_the_call_cancels_the_query(monkeypatch: pytest.MonkeyPatch) -> None:
    """Also when a worker is just starting it, and the API refuses at first."""
    monkeypatch.setattr(_data, "_CANCEL_PAUSE", 0.0)
    api, tries, cancelled = _api([], []), [], threading.Event()

    def cancel(request: httpx.Request) -> httpx.Response:
        tries.append(1)
        if len(tries) == 1:
            return httpx.Response(409, json={"code": "conflict", "detail": "Being started."})
        cancelled.set()
        return httpx.Response(200, json=_status("CANCELLED"))

    api.routes["POST", f"{_QUERY}/cancel"] = cancel
    _cancel_during("run_query", _SQL, api, lambda: cancelled.wait(5))
    assert len(tries) == 2


def test_an_agent_that_stops_waiting_for_a_result_does_not_cancel_the_query() -> None:
    """The query is the one of an earlier call, which may still be wanted."""
    api = _api([], [])
    ended = threading.Event()
    _cancel_during("get_query_result", _READ, api, lambda: ended.wait(0.05))
    assert _asked(api, "POST", f"{_QUERY}/cancel") == 0


def test_cancel_query_stops_only_a_query_of_the_person() -> None:
    """The API lets an administrator cancel anybody's; it shows the status to its owner only."""
    api = _api([], [], ("RUNNING",))
    answer = call(api, "cancel_query", _READ).structured_content
    assert (answer["query_id"], answer["status"]) == ("q-1", "CANCELLED")
    api.on("GET", _QUERY, status=404, json={"code": "not_found", "detail": "No query run q-1."})
    assert error_of(call(api, "cancel_query", _READ))["code"] == "not_found"
    assert _asked(api, "POST", f"{_QUERY}/cancel") == 1


@pytest.mark.parametrize(
    "kind", [{"write_mode": "append"}, {"maintenance": {"request": {}}}, {"origin": "task"}]
)
def test_cancel_query_refuses_a_query_that_does_more_than_read(kind: dict[str, object]) -> None:
    api = _api([], [])
    api.on("GET", _QUERY, json=_status("RUNNING", **kind))
    error = error_of(call(api, "cancel_query", _READ))
    assert (error["code"], error["status"]) == ("not_a_read", None)
    assert _asked(api, "POST", f"{_QUERY}/cancel") == 0


def test_calls_that_wait_for_queries_leave_room_for_others_and_are_bounded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With one place, two queries that run on, and room for no third."""
    monkeypatch.setattr("lakana.mcp._server._AT_ONCE", 1)
    monkeypatch.setattr("lakana.mcp._server._MOST_WAITING", 2)
    api = _api([], [])
    api.on("GET", "/api/v1/environments", json={"items": [], "next_cursor": None})
    looks, both = [], threading.Event()

    def running(request: httpx.Request) -> httpx.Response:
        looks.append(1)
        if _asked(api, "POST", _QUERIES) == 2:
            both.set()
        return httpx.Response(200, json=_status("RUNNING"))

    api.routes["GET", _QUERY] = running

    async def run() -> list[Any]:
        async with Agent(build_server(api.client())) as agent:
            with anyio.fail_after(5):
                async with anyio.create_task_group() as group:
                    for _ in range(2):
                        group.start_soon(agent.call_tool, "run_query", _SQL)
                    await anyio.to_thread.run_sync(both.wait)
                    results = [
                        await agent.call_tool("run_query", _SQL),
                        await agent.call_tool("cancel_query", _READ),
                        await agent.call_tool("list_environments", {}),
                    ]
                    group.cancel_scope.cancel()
                return results

    refused, cancelled, listed = anyio.run(run)
    assert error_of(refused)["code"] == "too_many_calls"
    assert _asked(api, "POST", _QUERIES) == 2
    assert not cancelled.is_error
    assert not listed.is_error


@pytest.mark.parametrize("ended", ["the agent cancels the call", "the process ends"])
def test_slow_calls_do_not_hold_up_the_cancelling_of_a_query(
    ended: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Eight calls hang and hold every place while the query is waited for."""
    monkeypatch.setattr(_data, "_FIRST_PAUSE", 0.01)
    monkeypatch.setattr(_data, "_LONGEST_PAUSE", 0.01)
    api = _api([], [])
    hanging = threading.Barrier(9)
    looked, release, cancelled = threading.Event(), threading.Event(), threading.Event()

    def running(request: httpx.Request) -> httpx.Response:
        looked.set()
        return httpx.Response(200, json=_status("RUNNING"))

    def hang(request: httpx.Request) -> httpx.Response:
        hanging.wait(5)
        release.wait(5)
        return httpx.Response(200, json={"items": [], "next_cursor": None})

    def cancel(request: httpx.Request) -> httpx.Response:
        cancelled.set()
        return httpx.Response(200, json=_status("CANCELLED"))

    api.routes["GET", _QUERY] = running
    api.routes["GET", "/api/v1/environments"] = hang
    api.routes["POST", f"{_QUERY}/cancel"] = cancel
    calls = Calls()

    arrived: list[bool] = []

    async def wait_for_it() -> None:
        arrived.append(await anyio.to_thread.run_sync(cancelled.wait, 3))

    async def run() -> None:
        async with (
            Agent(build_server(api.client(), calls=calls)) as agent,
            anyio.create_task_group() as others,
        ):
            async with anyio.create_task_group() as group:
                group.start_soon(agent.call_tool, "run_query", _SQL)
                await anyio.to_thread.run_sync(looked.wait, 5)
                for _ in range(8):
                    others.start_soon(agent.call_tool, "list_environments", {})
                await anyio.to_thread.run_sync(hanging.wait, 5)
                if ended == "the process ends":
                    calls.end()
                    await wait_for_it()
                else:
                    group.cancel_scope.cancel()
            if not arrived:
                await wait_for_it()
            release.set()

    anyio.run(run)
    assert arrived == [True]


_CUT_LIST = [1, {"cut": True}]


@pytest.mark.parametrize(
    ("kind", "cell", "advice"),
    [
        ("string", {"cut": True, "text": "abc"}, "substr("),
        ("dictionary<values=string, indices=int32, ordered=0>", {"cut": True}, "(column, 1, "),
        ("list<item: int64>", _CUT_LIST, "list_slice(column, 101, "),
        ("list<item: string>", ["a", {"cut": True, "text": "b"}], "list_slice(column, 1, "),
        ("list<item: string>", {"cut": True}, "list_slice(column, 1, "),
        ("struct<a: list<item: int64>>", {"a": _CUT_LIST}, "column.field"),
        ("map<string, string>", {"cut": True}, "column['key']"),
        ("int64", {"cut": True}, "fewer columns"),
    ],
)
def test_what_the_api_cut_is_said_with_the_column_and_how_to_read_on(
    kind: str, cell: object, advice: str
) -> None:
    page = _served([["1", cell]], ["id", "wide"], offset=0, limit=50)
    page["columns"][1]["type"] = kind
    api = _api([], [])
    api.on("GET", f"{_QUERY}/result", json=page)
    answer = call(api, "run_query", _SQL).structured_content
    assert answer["rows"] == [["1", cell]]
    assert answer["truncated"]
    assert answer["note"].startswith("Cells of `wide` are cut")
    assert advice in answer["note"]


def test_a_column_s_type_that_the_api_cut_is_named() -> None:
    page = _served([["1"]], ["id"], offset=0, limit=50)
    page["columns"][0] |= {"type": "struct<a: int64, b", "type_cut": True}
    api = _api([], [])
    api.on("GET", f"{_QUERY}/result", json=page)
    answer = call(api, "run_query", _SQL).structured_content
    assert answer["truncated"]
    assert answer["note"].startswith("The type of `id` is cut")


def test_a_row_the_api_ended_early_is_marked_as_cut() -> None:
    page = _served([["1"]], ["id", "a", "b"], offset=0, limit=50)
    api = _api([], [])
    api.on("GET", f"{_QUERY}/result", json={**page, "row_cut": [0]})
    answer = call(api, "run_query", _SQL).structured_content
    assert answer["rows"] == [["1", {"cut": True}, {"cut": True}]]
    assert answer["truncated"]
    assert "Cells of `a`, `b` are cut" in answer["note"]


@pytest.mark.parametrize(("listed", "left_out"), [(1, 5), (5000, 0)])
def test_masked_columns_that_are_not_named_are_counted(listed: int, left_out: int) -> None:
    """Whether the API left them out or this server did."""
    masked = [{"table": "gold.orders", "column": f"c{i}" * 10} for i in range(listed)]
    page = _served([["1"]], ["id"], offset=0, limit=50)
    page |= {"masked_columns": masked, "masked_columns_cut": left_out}
    api = _api([], [])
    api.on("GET", f"{_QUERY}/result", json=page)
    answer = call(api, "run_query", _SQL).structured_content
    missing = listed + left_out - len(answer["masked_columns"])
    assert answer["masked_columns_cut"] == missing > 0
    assert answer["truncated"]
    assert f"{missing} further masked columns" in answer["note"]


def _pages(api: FakeApi, limit: int) -> list[dict[str, Any]]:
    """Run a query and follow its rows to the end, as the notes tell an agent to.

    Parameters
    ----------
    api
        The API.
    limit
        The rows of each page.

    Returns
    -------
    list of dict
        Every answer.
    """
    pages: list[dict[str, Any]] = []
    result = call(api, "run_query", {**_SQL, "limit": limit})
    while True:
        assert not result.is_error, result.content
        assert wire_size(result) < MAX_ANSWER_BYTES
        pages.append(result.structured_content)
        if pages[-1]["next_cursor"] is None:
            return pages
        assert len(pages) < 50
        more = {"cursor": pages[-1]["next_cursor"], "limit": limit}
        result = call(api, "get_query_result", {**_READ, **more})


def test_the_cursor_leads_to_the_rest_without_running_the_query_again() -> None:
    rows = [[str(i)] for i in range(5)]
    api = _api(rows, ["n"])
    pages = _pages(api, 2)
    assert [page["rows"] for page in pages] == [rows[:2], rows[2:4], rows[4:]]
    assert "The result has 5 rows" in pages[0]["note"]
    assert not any(page["truncated"] for page in pages)
    assert _asked(api, "POST", _QUERIES) == 1


def test_wide_rows_are_cut_between_rows_and_none_is_lost_or_repeated() -> None:
    """200 rows of 3 KB each are more than one answer holds."""
    rows = [[str(i), 'ü"\n日' * 400] for i in range(200)]
    pages = _pages(_api(rows, ["id", "text"]), 200)
    assert len(pages) > 1
    assert [row for page in pages for row in page["rows"]] == rows
    assert all(page["truncated"] and "rows fit" in page["note"] for page in pages[:-1])


@pytest.mark.parametrize("value", ["日" * 3000, {"cut": True, "text": "日" * 10_000}])
def test_a_long_text_is_cut_between_characters_and_marked(value: object) -> None:
    api = _api([["1", value]], ["id", "text"])
    answer = call(api, "run_query", _SQL).structured_content
    cell = answer["rows"][0][1]
    assert cell == {"cut": True, "text": "日" * (_data.MAX_CELL_BYTES // 3)}
    assert answer["truncated"]
    assert "substr" in answer["note"]


def test_a_long_value_that_is_no_text_is_only_marked() -> None:
    api = _api([[{"a": ["x" * 50] * 100}, "whole"]], ["nested", "text"])
    answer = call(api, "run_query", _SQL).structured_content
    assert answer["rows"] == [[{"cut": True}, "whole"]]


@pytest.mark.parametrize("cell", ['"' * 5000, "\u0001" * 5000, "1234567890", {"a": "b" * 5000}])
def test_a_row_of_very_many_columns_fits_and_says_what_is_missing(cell: object) -> None:
    """Every row has one cell per column shown, however large the header and the cells are."""
    names = [f"spalte_{i}_{'größe' * 20}" for i in range(2_000)]
    api = _api([[cell] * len(names)], names)
    result = call(api, "run_query", _SQL)
    assert wire_size(result) < MAX_ANSWER_BYTES
    answer = result.structured_content
    shown = len(answer["columns"])
    assert 0 < shown < len(names)
    assert answer["columns_cut"] == len(names) - shown
    assert answer["rows"]
    assert {len(row) for row in answer["rows"]} == {shown}
    assert answer["truncated"]
    assert f"{len(names) - shown} columns do not fit" in answer["note"]


def test_a_cursor_of_another_query_is_refused() -> None:
    api = _api([["1"], ["2"]], ["n"])
    cursor = call(api, "run_query", {**_SQL, "limit": 1}).structured_content["next_cursor"]
    other = {"environment": "dev", "query_id": "q-2", "cursor": cursor}
    assert error_of(call(api, "get_query_result", other))["code"] == "cursor_mismatch"


_DATA_TOOLS = {
    "preview_table",
    "run_query",
    "get_query_result",
    "cancel_query",
    "read_task_log",
}


def test_metadata_only_lists_no_tool_that_shows_rows_and_refuses_them_by_name() -> None:
    api = _api([["secret-value"]], ["n"])

    async def run() -> tuple[set[str], str]:
        async with Agent(build_server(api.client(), metadata_only=True)) as agent:
            for name in sorted(_DATA_TOOLS):
                with pytest.raises(MCPError, match=f"{name} is not offered.*--metadata-only"):
                    await agent.call_tool(name, _SQL)
            listed = {tool.name for tool in (await agent.list_tools()).tools}
            return listed, agent.instructions or ""

    listed, instructions = anyio.run(run)
    assert "get_run" in listed
    assert not _DATA_TOOLS & listed
    assert "--metadata-only" in instructions
    assert api.requests == []
