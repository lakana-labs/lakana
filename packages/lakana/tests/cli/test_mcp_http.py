"""One MCP server over HTTP for several people: whose each answer is, and what one can take."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import socket
import threading
from collections.abc import Awaitable, Callable, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import anyio
import anyio.abc
import anyio.to_thread
import httpx
import pytest
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp_agent import error_of
from mcp_shared import ANA, ANA_TOO, BEN, Instance, instance
from mcp_types import ElicitResult
from scripts.test_support.mcp_http import Raw, agent_of, call_of, message, shared
from starlette.types import Message, Receive, Scope, Send

from lakana.mcp import _checks, _http
from lakana.mcp._checks import Incoming, Queue

_MODES = ["auto", "legacy"]
_WHO = call_of("list_environments")
"""Answers with one environment, named after whoever asks."""

_QUERY = call_of("run_query", environment="dev", sql="SELECT 1")
_RUN = call_of("start_run", environment="dev", repository="shop")


@pytest.fixture
def lakana() -> Iterator[Instance]:
    """Serve a Lakana with two people.

    Yields
    ------
    Instance
        The instance.
    """
    with instance() as one:
        yield one


def _with(
    lakana: Instance,
    act: Callable[[Raw], Awaitable[None]],
    **options: Any,  # ruff: ignore[any-type]
) -> None:
    """Run the server, and somebody who speaks HTTP to it.

    Parameters
    ----------
    lakana
        The instance behind it.
    act
        What they do.
    **options
        The options of the server.
    """

    async def run() -> None:
        async with shared(lakana.url, **options) as url, httpx.AsyncClient(timeout=20) as http:
            await act(Raw(http, url))

    anyio.run(run)


def _named(answer: httpx.Response) -> str:
    """Read whose environment an answer shows.

    Parameters
    ----------
    answer
        The answer to `_WHO`.

    Returns
    -------
    str
        The name.
    """
    text = answer.text.partition("data: ")[2] or answer.text
    return json.loads(text)["result"]["structuredContent"]["items"][0]["name"]


@pytest.mark.parametrize("mode", _MODES)
def test_each_request_is_answered_as_the_token_it_brings(lakana: Instance, mode: str) -> None:
    """Two people at once, their requests interleaved, on one process."""

    async def run() -> None:
        async with (
            shared(lakana.url) as url,
            agent_of(ANA, url, mode) as ana,
            agent_of(BEN, url, mode) as ben,
        ):
            seen: dict[str, set[str]] = {"ana": set(), "ben": set()}

            async def ask(name: str, agent: Any) -> None:  # ruff: ignore[any-type]
                for _ in range(5):
                    answer = (await agent.call_tool("list_environments", {})).structured_content
                    seen[name] |= {one["name"] for one in answer["items"]}

            async with anyio.create_task_group() as group:
                for name, agent in (("ana", ana), ("ben", ben), ("ana", ana), ("ben", ben)):
                    group.start_soon(ask, name, agent)
            assert seen == {"ana": {"ana"}, "ben": {"ben"}}

    anyio.run(run)


def test_a_session_is_of_no_use_with_another_token(lakana: Instance) -> None:
    """Not even with another one of the same person; it stays open for its own."""

    async def act(raw: Raw) -> None:
        session = await raw.open(ANA)
        body = {"id": 2, "method": "tools/call", "params": _WHO}
        for other in (BEN, ANA_TOO):
            refused = await raw.in_session(other, session, body)
            assert refused.status_code == 404
            headers = {"Authorization": f"Bearer {other}", "Mcp-Session-Id": session}
            assert (await raw.http.delete(raw.url, headers=headers)).status_code == 404
        assert _named(await raw.in_session(ANA, session, body)) == "ana"

    _with(lakana, act)
    assert lakana.by(BEN, "GET", "/environments") == 0


def test_a_revoked_token_ends_with_the_next_request(lakana: Instance) -> None:
    """Also in a session that it opened before."""

    async def act(raw: Raw) -> None:
        session = await raw.open(ANA)
        body = {"id": 2, "method": "tools/list", "params": {}}
        assert (await raw.in_session(ANA, session, body)).status_code == 200
        assert _named(await raw.ask(ANA, "tools/call", _WHO)) == "ana"
        del lakana.people[ANA]
        assert (await raw.in_session(ANA, session, body)).status_code == 401
        assert (await raw.ask(ANA, "tools/call", _WHO)).status_code == 401
        assert _named(await raw.ask(BEN, "tools/call", _WHO)) == "ben"

    _with(lakana, act)


@pytest.mark.parametrize(
    "given",
    [
        [],
        ["Bearer"],
        [ANA],
        [f"Basic {ANA}"],
        ["Bearer ghp_sometokenofanotherservice"],
        [f"Bearer {ANA} {BEN}"],
        [f"Bearer {ANA}", f"Bearer {BEN}"],
        [f"Bearer lakana_pat_a_{'x' * 600}"],
    ],
)
def test_without_one_usable_token_nobody_is_asked(lakana: Instance, given: list[str]) -> None:
    async def act(raw: Raw) -> None:
        for method in ("POST", "GET", "DELETE"):
            headers = [("Authorization", one) for one in given]
            answer = await raw.http.request(method, raw.url, headers=headers, content=b"{")
            assert answer.status_code == 401
            assert answer.headers["www-authenticate"] == 'Bearer realm="mcp"'
            assert "server" not in answer.headers
            assert "lakana" not in answer.text.lower()

    _with(lakana, act)
    assert lakana.asked == []


def test_a_token_that_lakana_refuses_is_refused(lakana: Instance) -> None:
    async def act(raw: Raw) -> None:
        answer = await raw.ask("lakana_pat_x_y", "tools/list")
        assert answer.status_code == 401
        assert "invalid_token" in answer.headers["www-authenticate"]

    _with(lakana, act)
    assert [path for _, _, path in lakana.asked] == ["/api/v1/whoami"]


def test_while_lakana_is_down_nobody_is_let_in(caplog: pytest.LogCaptureFixture) -> None:
    async def act(raw: Raw) -> None:
        answer = await raw.ask(ANA, "tools/list")
        assert (answer.status_code, answer.json()["error"]) == (503, "busy")

    nowhere = Instance()
    nowhere.url = "http://127.0.0.1:9"
    _with(nowhere, act)
    assert "secretofana" not in caplog.text


def test_names_that_were_not_given_are_refused(lakana: Instance) -> None:
    """A page whose name was made to point at this machine sends its own name (DNS rebinding)."""

    async def act(raw: Raw) -> None:
        async def status(**headers: str) -> int:
            return (await raw.ask(ANA, "tools/list", None, **headers)).status_code

        assert await status() == 200
        assert await status(Host="mcp.example.com") == 200
        assert await status(Host="localhost:1234") == 200
        assert await status(Host="evil.example.com") == 421
        assert await status(Host="mcp.example.com.evil.com") == 421
        assert await status(Origin="https://agents.example.com") == 200
        assert await status(Origin="https://evil.example.com") == 403
        assert await status(Origin="null") == 403
        assert await status(Origin="http://localhost:3000") == 403
        preflight = await raw.http.options(
            raw.url, headers={"Origin": "https://agents.example.com"}
        )
        assert not [name for name in preflight.headers if name.startswith("access-control")]

    _with(lakana, act, hosts=["mcp.example.com"], origins=["https://agents.example.com"])
    assert len(lakana.asked) == 4


def test_the_health_route_and_wrong_paths_tell_a_stranger_nothing(lakana: Instance) -> None:
    async def act(raw: Raw) -> None:
        root = raw.url.removesuffix("/mcp")
        health = await raw.http.get(f"{root}/healthz", headers={"Host": "10.0.0.7:80"})
        assert (health.status_code, health.json()) == (200, {"status": "ok"})
        for path in ("/", "/docs", "/.well-known/oauth-protected-resource"):
            answer = await raw.http.get(root + path)
            assert answer.status_code == 404
            assert "lakana" not in f"{answer.headers}{answer.text}".lower()

    _with(lakana, act)
    assert lakana.asked == []


def test_a_request_that_is_too_large_is_refused(lakana: Instance) -> None:
    async def act(raw: Raw) -> None:
        large = call_of("run_query", environment="dev", sql="x" * _http._MOST_BODY)
        assert (await raw.ask(ANA, "tools/call", large)).status_code == 413
        # In one piece it reaches the server whole; otherwise the library refuses it with 400.
        many = await raw.ask(ANA, "tools/list", X="x" * _http._MOST_HEADERS)
        assert many.status_code in {400, 431}
        assert (await raw.ask(ANA, "tools/list")).status_code == 200

    _with(lakana, act)
    assert lakana.by(ANA, "POST", "/queries") == 0


@pytest.mark.parametrize("sent", ["nothing", "half a head", "half a body"])
def test_a_client_that_sends_too_slowly_is_cut_off(
    lakana: Instance, monkeypatch: pytest.MonkeyPatch, sent: str
) -> None:
    monkeypatch.setattr(_http, "_HEADER_SECONDS", 0.05)
    monkeypatch.setattr(_http, "_BODY_SECONDS", 0.05)
    head = f"POST /mcp HTTP/1.1\r\nHost: localhost\r\nAuthorization: Bearer {ANA}\r\n"
    text = {
        "nothing": "",
        "half a head": head,
        "half a body": f"{head}Content-Type: application/json\r\nContent-Length: 9\r\n\r\n{{",
    }[sent]

    async def act(raw: Raw) -> None:
        port = httpx.URL(raw.url).port
        assert port is not None
        async with await anyio.connect_tcp("127.0.0.1", port) as stream:
            if text:
                await stream.send(text.encode())
            received = b""
            with pytest.raises((anyio.EndOfStream, anyio.BrokenResourceError)):
                while True:
                    received += await stream.receive()
            assert received.startswith(b"HTTP/1.1 408") == (sent == "half a body")

    _with(lakana, act)


def test_a_client_that_does_not_read_is_cut_off(
    lakana: Instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its connection and its place are free again, though it never closes."""
    monkeypatch.setattr(_http, "_WRITE_SECONDS", 0.05)
    lost = threading.Event()

    class Connection(_http._Connection):
        """Says when it is lost."""

        def connection_lost(self, exc: Exception | None) -> None:
            """Note it.

            Parameters
            ----------
            exc
                Why.
            """
            super().connection_lost(exc)
            lost.set()

    monkeypatch.setattr(_http, "_Connection", Connection)

    async def act(raw: Raw) -> None:
        built = raw.http.build_request("POST", raw.url, **_listing())
        head = "".join(f"{name}: {value}\r\n" for name, value in built.headers.items())
        request = f"POST /mcp HTTP/1.1\r\n{head}\r\n".encode() + built.content
        port = httpx.URL(raw.url).port
        assert port is not None
        async with await anyio.connect_tcp("127.0.0.1", port) as stream:
            for _ in range(400):  # each answered with the list of the tools, which nobody reads
                try:
                    await stream.send(request)
                except anyio.BrokenResourceError:
                    break
                if lost.is_set():
                    break
            assert await anyio.to_thread.run_sync(lost.wait, 10)

    _with(lakana, act)


def _bytes_of(raw: Raw, token: str, method: str, params: dict[str, Any]) -> bytes:
    """Write a request as it goes over the connection.

    Parameters
    ----------
    raw
        Knows the address.
    token
        The token.
    method
        The protocol's method.
    params
        Its parameters.

    Returns
    -------
    bytes
        The request.
    """
    built = message(method, params)
    built["headers"]["Authorization"] = f"Bearer {token}"
    request = raw.http.build_request("POST", raw.url, **built)
    head = "".join(f"{name}: {value}\r\n" for name, value in request.headers.items())
    return f"POST /mcp HTTP/1.1\r\n{head}\r\n".encode() + request.content


def _listing() -> dict[str, Any]:
    """Build a request for the list of the tools.

    Returns
    -------
    dict
        The arguments of an HTTP request.
    """
    built = message("tools/list")
    built["headers"]["Authorization"] = f"Bearer {ANA}"
    return built


@pytest.mark.parametrize("mode", _MODES)
def test_the_query_of_a_client_that_vanishes_is_cancelled(lakana: Instance, mode: str) -> None:
    """The older protocol has no word for it: only the connection breaks."""

    async def act(raw: Raw) -> None:
        async def query() -> None:
            if mode == "legacy":
                session = await raw.open(ANA)
                body = {"id": 2, "method": "tools/call", "params": _QUERY}
                await raw.in_session(ANA, session, body)
            else:
                await raw.ask(ANA, "tools/call", _QUERY)

        async with anyio.create_task_group() as group:
            group.start_soon(query)
            await anyio.to_thread.run_sync(lakana.running.wait)
            assert not lakana.cancelled.is_set()
            group.cancel_scope.cancel()
        assert await anyio.to_thread.run_sync(lakana.cancelled.wait, 10)

    _with(lakana, act)
    assert lakana.by(ANA, "POST", "/q-ana/cancel") == 1


def test_a_query_is_out_of_reach_for_another(lakana: Instance) -> None:
    async def act(raw: Raw) -> None:
        for tool in ("get_query_result", "cancel_query"):
            params = call_of(tool, environment="dev", query_id="q-ana")
            answer = (await raw.ask(BEN, "tools/call", params)).json()["result"]
            assert json.loads(answer["content"][0]["text"])["code"] == "not_found"

    _with(lakana, act)
    assert not lakana.cancelled.is_set()


def _error(answer: httpx.Response) -> str:
    """Read the code of a tool's error.

    Parameters
    ----------
    answer
        The answer.

    Returns
    -------
    str
        The code.
    """
    return json.loads(answer.json()["result"]["content"][0]["text"])["code"]


def test_a_question_can_only_be_answered_by_whom_it_was_put_to(lakana: Instance) -> None:
    async def act(raw: Raw) -> None:
        asked = (await raw.ask(ANA, "tools/call", _RUN)).json()["result"]
        assert asked["resultType"] == "input_required"
        yes = {
            **_RUN,
            "requestState": asked["requestState"],
            "inputResponses": {"confirm": {"action": "accept", "content": {}}},
        }
        for other in (BEN, ANA_TOO):
            assert _error(await raw.ask(other, "tools/call", yes)) == "question_closed"
        assert not [one for one in lakana.asked if one[1] == "POST"]
        done = (await raw.ask(ANA, "tools/call", yes)).json()["result"]["structuredContent"]
        assert done["run"]["id"] == "run-of-ana"

    _with(lakana, act, allow=["runs"])
    assert [one[0] for one in lakana.asked if one[1] == "POST"] == [ANA]


def test_a_question_in_a_session_can_only_be_answered_with_its_token(lakana: Instance) -> None:
    """Of the older protocol: the question is a request of the server within the call."""

    async def act(raw: Raw) -> None:
        session = await raw.open(ANA, asks=True)
        body = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": _RUN}
        headers = {
            "Authorization": f"Bearer {ANA}",
            "Accept": "application/json, text/event-stream",
            "Mcp-Session-Id": session,
        }
        async with raw.http.stream("POST", raw.url, json=body, headers=headers) as stream:
            lines = (line async for line in stream.aiter_lines() if line.startswith("data: {"))
            question = json.loads((await anext(lines)).removeprefix("data: "))
            assert question["method"] == "elicitation/create"
            yes = {"id": question["id"], "result": {"action": "accept", "content": {}}}
            for other in (BEN, ANA_TOO):
                assert (await raw.in_session(other, session, yes)).status_code == 404
            assert not [one for one in lakana.asked if one[1] == "POST"]
            assert (await raw.in_session(ANA, session, yes)).status_code == 202
            done = json.loads((await anext(lines)).removeprefix("data: "))
        assert done["result"]["structuredContent"]["run"]["id"] == "run-of-ana"

    _with(lakana, act, allow=["runs"])


def test_the_same_call_of_another_is_a_call_of_its_own(lakana: Instance) -> None:
    """Whoever repeats a call gets the answer of the first; nobody gets that of somebody else."""
    begun, go = threading.Event(), threading.Event()

    def hold(token: str, path: str) -> None:
        if (token, path.endswith("/runs")) == (ANA, True):
            begun.set()
            go.wait(10)

    lakana.hold = hold

    async def run() -> None:
        started: list[str] = []
        async with (
            shared(lakana.url, allow=["runs"]) as url,
            agent_of(ANA, url) as ana,
            agent_of(BEN, url) as ben,
        ):

            async def start() -> None:
                answer = await ana.call_tool("start_run", _RUN["arguments"])
                started.append(answer.structured_content["run"]["id"])

            async with anyio.create_task_group() as group:
                group.start_soon(start)
                await anyio.to_thread.run_sync(begun.wait)
                other = await ben.call_tool("start_run", _RUN["arguments"])
                assert other.structured_content["run"]["id"] == "run-of-ben"
                again = await ana.call_tool("start_run", _RUN["arguments"])
                assert error_of(again)["code"] == "already_running"
                go.set()
        assert started == ["run-of-ana"]

    anyio.run(run)


@pytest.mark.parametrize("mode", _MODES)
def test_unattended_holds_for_everybody_and_asks_nobody(lakana: Instance, mode: str) -> None:
    asked: list[object] = []

    async def closed(  # ruff: ignore[unused-async] (the library awaits it)
        context: object, params: object
    ) -> ElicitResult:
        asked.append(params)
        return ElicitResult(action="cancel")

    async def run() -> None:
        async with shared(lakana.url, allow=["runs"], unattended=True) as url:
            for token, person in ((ANA, "ana"), (BEN, "ben")):
                async with agent_of(token, url, mode, elicitation_callback=closed) as agent:
                    started = await agent.call_tool("start_run", _RUN["arguments"])
                    assert started.structured_content["run"]["id"] == f"run-of-{person}"

    anyio.run(run)
    assert asked == []


@pytest.mark.parametrize("unattended", [False, True])
@pytest.mark.parametrize("mode", _MODES)
def test_a_protected_environment_needs_the_yes_of_whoever_changes_it(
    lakana: Instance, mode: str, *, unattended: bool
) -> None:
    """One person's program can ask, the other's cannot: only the first one's run starts."""
    lakana.protected = True

    async def agreed(  # ruff: ignore[unused-async] (the library awaits it)
        context: object, params: object
    ) -> ElicitResult:
        return ElicitResult(action="accept")

    async def run() -> None:
        options = {"allow": ["runs"], "protected": ["dev"], "unattended": unattended}
        async with (
            shared(lakana.url, **options) as url,
            agent_of(ANA, url, mode, elicitation_callback=agreed) as ana,
            agent_of(BEN, url, mode) as ben,
        ):
            started = await ana.call_tool("start_run", _RUN["arguments"])
            assert started.structured_content["run"]["id"] == "run-of-ana"
            refused = await ben.call_tool("start_run", _RUN["arguments"])
            assert error_of(refused)["code"] == "confirmation_needed"

    anyio.run(run)
    assert [one[0] for one in lakana.asked if one[1] == "POST"] == [ANA]


def test_all_together_have_a_limit_too(lakana: Instance, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_http, "_MOST_REQUESTS", 1)
    held, go = threading.Event(), threading.Event()

    def hold(token: str, path: str) -> None:
        if token == ANA and path.partition("?")[0].endswith("/environments"):
            held.set()
            go.wait(10)

    lakana.hold = hold

    async def act(raw: Raw) -> None:
        async with anyio.create_task_group() as group:
            group.start_soon(raw.ask, ANA, "tools/call", _WHO)
            await anyio.to_thread.run_sync(held.wait)
            assert (await raw.ask(BEN, "tools/list")).status_code == 503
            go.set()
        assert (await raw.ask(BEN, "tools/list")).status_code == 200

    _with(lakana, act)


@pytest.fixture
def queue(monkeypatch: pytest.MonkeyPatch) -> Queue:
    """Let a test see the queue of the checks.

    Parameters
    ----------
    monkeypatch
        Puts it into the server.

    Returns
    -------
    Queue
        The queue that the server will use.
    """
    one = Queue()
    monkeypatch.setattr(_http, "Queue", lambda: one)
    return one


async def _until(so: Callable[[], bool]) -> None:
    """Let the server go on until something is so; `shared` ends a test that takes too long.

    Parameters
    ----------
    so
        What to wait for.
    """
    while not so():
        await anyio.sleep(0.001)


async def _vanish(raw: Raw, tokens: Iterable[str]) -> None:
    """Send a request with each token, and leave at once.

    Parameters
    ----------
    raw
        Knows the address.
    tokens
        The tokens.
    """
    parts = httpx.URL(raw.url)
    for token in tokens:
        async with await anyio.connect_tcp(parts.host, parts.port or 0) as stream:
            head = f"POST /mcp HTTP/1.1\r\nHost: localhost\r\nAuthorization: Bearer {token}\r\n"
            await stream.send(f"{head}Content-Length: 5\r\n\r\n12".encode())


@pytest.mark.parametrize("known", [True, False])
@pytest.mark.parametrize("who", ["strangers", "one identity"])
def test_nobody_can_hold_up_the_checks_of_others(
    lakana: Instance, queue: Queue, who: str, known: bool
) -> None:
    """Requests whose senders have left are not even asked about."""
    go = threading.Event()
    tokens = [f"lakana_pat_bad{n}_x" for n in range(64)] if who == "strangers" else [BEN] * 80
    lakana.hold = lambda token, path: token != ANA and go.wait(10)

    def checks() -> int:
        return sum(token != ANA for token, _, _ in lakana.asked)

    async def act(raw: Raw) -> None:
        if known:
            assert (await raw.ask(ANA, "tools/list")).status_code == 200
        at_once = 8 if who == "strangers" else 3
        await _vanish(raw, tokens)
        await _until(lambda: not queue._waiting and checks() == at_once)
        if known or who == "one identity":
            assert _named(await raw.ask(ANA, "tools/call", _WHO)) == "ana"
            assert checks() == at_once
        else:  # somebody new waits for a place like any stranger, and no longer than for one
            async with anyio.create_task_group() as group:
                group.start_soon(raw.ask, ANA, "tools/call", _WHO)
                await _until(lambda: len(queue._waiting) == 1)
                go.set()
        go.set()
        await _until(lambda: not queue._running)
        assert _named(await raw.ask(ANA, "tools/call", _WHO)) == "ana"
        assert checks() == at_once

    _with(lakana, act)


def test_a_newcomer_is_told_to_come_again_when_many_wait(
    lakana: Instance, queue: Queue, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_checks, "_PLACES", 1)
    monkeypatch.setattr(_checks, "_MOST_UNKNOWN_WAITING", 1)
    monkeypatch.setattr(_checks, "_LONGEST_WAIT", 99)
    go = threading.Event()
    lakana.hold = lambda token, path: token == BEN and go.wait(10)

    async def act(raw: Raw) -> None:
        assert (await raw.ask(ANA, "tools/list")).status_code == 200
        async with anyio.create_task_group() as group:
            group.start_soon(raw.ask, BEN, "tools/list")
            group.start_soon(raw.ask, "lakana_pat_other_x", "tools/list")
            await _until(lambda: len(queue._waiting) == 1 and len(queue._running) == 1)
            refused = await raw.ask(ANA_TOO, "tools/list")
            assert (refused.status_code, refused.headers["retry-after"]) == (503, "5")
            assert (await raw.ask(ANA, "tools/list")).status_code == 200
            go.set()
        assert lakana.by(ANA_TOO, "GET", "/whoami") == 0
        assert (await raw.ask(ANA_TOO, "tools/list")).status_code == 200

    _with(lakana, act)


def test_who_is_known_stays_so_while_lakana_falters(
    lakana: Instance, queue: Queue, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only a refusal makes a token unknown; else strangers would lock out those who work."""
    monkeypatch.setattr(_checks, "_MOST_UNKNOWN_WAITING", 1)
    go, answer = threading.Event(), lakana.answer
    lakana.hold = lambda token, path: token != ANA and go.wait(10)

    async def act(raw: Raw) -> None:
        assert (await raw.ask(ANA, "tools/list")).status_code == 200
        busy = {"code": "busy", "detail": "Try again later."}
        for status in (429, 500, 503):
            monkeypatch.setattr(lakana, "answer", lambda *asked, status=status: (status, busy))
            assert (await raw.ask(ANA, "tools/list")).status_code == 503
        monkeypatch.setattr(lakana, "answer", answer)
        async with anyio.create_task_group() as group:
            for number in range(9):
                group.start_soon(raw.ask, f"lakana_pat_bad{number}_x", "tools/list")
            await _until(lambda: len(queue._waiting) == 1)
            assert (await raw.ask(ANA, "tools/list")).status_code == 200
            monkeypatch.setattr(lakana, "answer", lambda *asked: (403, busy))
            assert (await raw.ask(ANA, "tools/list")).status_code == 403
            assert not queue._known
            go.set()

    _with(lakana, act)


def test_one_unknown_token_cannot_fill_the_queue(
    lakana: Instance, queue: Queue, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Once Lakana knows it, all that wait with it have the places of those who are known."""
    monkeypatch.setattr(_checks, "_PLACES", 1)
    monkeypatch.setattr(_checks, "_MOST_WAITING_OF_A_TOKEN", 2)
    go, last = threading.Event(), threading.Event()

    def hold(token: str, path: str) -> None:
        nth = lakana.by(BEN, "GET", "/whoami")
        if token != BEN or nth == 2:  # the second is held up like a stranger's
            last.wait(10)
        elif nth == 1:
            go.wait(10)

    lakana.hold = hold

    async def act(raw: Raw) -> None:
        async with anyio.create_task_group() as group:
            for _ in range(3):
                group.start_soon(raw.ask, BEN, "tools/list")
            await _until(lambda: len(queue._waiting) == 2)
            assert (await raw.ask(BEN, "tools/list")).status_code == 503
            group.start_soon(raw.ask, ANA, "tools/list")
            await _until(lambda: len(queue._waiting) == 3)
            go.set()
            await _until(lambda: lakana.by(BEN, "GET", "/whoami") == 3)
            last.set()
        assert lakana.by(ANA, "GET", "/whoami") == 1

    _with(lakana, act)


def test_a_check_does_not_wait_for_ever(
    lakana: Instance, queue: Queue, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_checks, "_MOST_AT_ONCE", 1)
    monkeypatch.setattr(_checks, "_LONGEST_WAIT", 0.05)
    go = threading.Event()
    lakana.hold = lambda token, path: go.wait(10)

    async def act(raw: Raw) -> None:
        async with anyio.create_task_group() as group:
            group.start_soon(raw.ask, BEN, "tools/list")
            await _until(lambda: len(queue._running) == 1)
            assert (await raw.ask(BEN, "tools/list")).status_code == 503
            go.set()
        assert not queue._waiting

    _with(lakana, act)


def test_a_request_that_had_to_wait_is_answered_whole(lakana: Instance, queue: Queue) -> None:
    """Its body arrives while it waits; a token that was revoked meanwhile is refused."""
    go = threading.Event()
    lakana.hold = lambda token, path: path.endswith("whoami") and go.wait(10)
    answers: list[httpx.Response] = []

    async def act(raw: Raw) -> None:
        async def ask() -> None:
            answers.append(await raw.ask(ANA, "tools/call", _WHO))

        for _ in range(2):  # unknown the first time, known the second
            go.clear()
            async with anyio.create_task_group() as group:
                for _ in range(8):
                    group.start_soon(ask)
                await _until(lambda: len(queue._waiting) == 5)
                go.set()
        del lakana.people[ANA]
        assert (await raw.ask(ANA, "tools/list")).status_code == 401
        assert not queue._known

    _with(lakana, act)
    assert [_named(answer) for answer in answers] == ["ana"] * 16


def test_what_is_known_of_tokens_has_an_end(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_checks, "_MOST_KNOWN", 2)
    now = [100.0]
    monkeypatch.setattr(_checks, "_clock", lambda: now[0])

    async def run() -> None:
        async def never() -> Message:
            await anyio.sleep_forever()
            raise AssertionError

        queue = Queue()
        for mark in ("a", "b", "a", "c"):
            queue.learn(mark, f"USER {mark}")
        kinds = {mark: await queue.turn(mark, Incoming(never)) for mark in "abc"}
        assert {mark: one.known for mark, one in kinds.items() if one} == {
            "a": True,
            "b": False,
            "c": True,
        }
        now[0] += _checks._KNOWN_SECONDS
        later = await queue.turn("a", Incoming(never))
        assert later is not None
        assert not later.known
        queue.learn("d", None)
        assert not queue._known

    anyio.run(run)


def test_strangers_cannot_keep_a_connection_from_others(
    lakana: Instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Of the accepted, the one that was quiet for longest makes room; never one being answered."""
    monkeypatch.setattr(_http, "_MOST_OPEN", 2)
    go = {ANA: threading.Event(), BEN: threading.Event()}

    async def act(raw: Raw) -> None:
        parts = httpx.URL(raw.url)

        async def connect() -> anyio.abc.SocketStream:
            return await anyio.connect_tcp(parts.host, parts.port or 0)

        async def health(stream: anyio.abc.SocketStream) -> None:
            await stream.send(b"GET /healthz HTTP/1.1\r\nHost: localhost\r\n\r\n")
            received = b""
            while b'{"status":"ok"}' not in received:
                received += await stream.receive()

        async with await connect() as first, await connect() as second, await connect() as third:
            await health(third)
            await health(second)
            with pytest.raises((anyio.EndOfStream, anyio.BrokenResourceError)):
                await first.receive()
            lakana.hold = lambda token, path: "/environments" in path and go[token].wait(10)
            for stream, token in ((second, ANA), (third, BEN)):
                await stream.send(_bytes_of(raw, token, "tools/call", _WHO))
                await _until(lambda token=token: lakana.by(token, "GET", "/environments") == 1)
            async with await connect() as fourth:
                with pytest.raises((anyio.EndOfStream, anyio.BrokenResourceError)):
                    await fourth.receive()
            for stream, token in ((third, BEN), (second, ANA)):
                go[token].set()
                assert (await stream.receive()).startswith(b"HTTP/1.1 200")
            async with await connect() as fifth:  # the third was asked last, and answered first
                await health(fifth)
                await health(second)
                with pytest.raises((anyio.EndOfStream, anyio.BrokenResourceError)):
                    while True:
                        await third.receive()

    _with(lakana, act)


class _Crowd:
    """Clients that connect one after the other, each of which can leave its answers unread.

    Parameters
    ----------
    made
        The server's side of their connections, in order.
    raw
        Knows the address; set when the server runs.
    """

    def __init__(self) -> None:
        self.made: list[_http._Connection] = []
        self.raw: Raw | None = None
        self._clients: list[socket.socket] = []

    async def connect(self) -> socket.socket:
        """Connect, and send nothing.

        Returns
        -------
        socket.socket
            The connection.
        """
        assert self.raw is not None
        client = socket.socket()
        self._clients.append(client)
        client.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 2048)
        client.setblocking(False)
        parts, number = httpx.URL(self.raw.url), len(self.made)
        await asyncio.get_running_loop().sock_connect(client, (parts.host, parts.port))
        await _until(lambda: len(self.made) > number)
        return client

    async def unread(self, client: socket.socket, token: str | None) -> None:
        """Ask for a long answer, and wait until a part of it cannot be sent.

        Parameters
        ----------
        client
            The connection.
        token
            The token, if it sends one.
        """
        await self.send(client, token)
        served = self.made[self._clients.index(client)]
        await _until(lambda: served.transport.get_write_buffer_size() > 0)

    async def send(self, client: socket.socket, token: str | None) -> None:
        """Ask for an answer.

        Parameters
        ----------
        client
            The connection.
        token
            The token, if it sends one.
        """
        assert self.raw is not None
        request = b"POST /mcp HTTP/1.1\r\nHost: localhost\r\nContent-Length: 0\r\n\r\n"
        if token is not None:
            request = _bytes_of(self.raw, token, "tools/call", _WHO)
        await asyncio.get_running_loop().sock_sendall(client, request)

    async def read(self, client: socket.socket) -> dict[str, Any]:
        """Read a whole answer.

        Parameters
        ----------
        client
            The connection.

        Returns
        -------
        dict
            Its body.
        """
        received, size = b"", 0
        while not size or len(received) < size:
            part = await asyncio.get_running_loop().sock_recv(client, 65536)
            assert part, "cut"
            received += part
            head, ended, _ = received.partition(b"\r\n\r\n")
            found = re.search(rb"content-length: (\d+)", head)
            size = len(head) + 4 + int(found[1]) if ended and found else 0
        return json.loads(received.partition(b"\r\n\r\n")[2])

    async def name(self, client: socket.socket) -> str:
        """Read an answer to `_WHO`.

        Parameters
        ----------
        client
            The connection.

        Returns
        -------
        str
            The name of the environment it shows.
        """
        body = await self.read(client)
        return body["result"]["structuredContent"]["items"][0]["name"]

    def cut(self) -> list[int]:
        """Say who had to make room.

        Returns
        -------
        list of int
            Their numbers, in the order in which they connected.
        """
        return [number for number, one in enumerate(self.made) if one._cut]

    def close(self) -> None:
        """Close every connection."""
        for client in self._clients:
            client.close()


@pytest.fixture
def crowd(lakana: Instance, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Crowd]:
    """Let clients leave answers unread: Ana's and strangers' are longer than the buffers.

    Parameters
    ----------
    lakana
        Gives Ana an environment with a long name.
    monkeypatch
        Makes the refusal without a token long, and the buffers of the server small.

    Yields
    ------
    _Crowd
        The clients.
    """
    one, refusal = _Crowd(), "x" * 200_000
    monkeypatch.setattr(_http, "_no_token", lambda: _http._refusal(401, "missing_token", refusal))
    lakana.people[ANA] = "n" * 60_000
    connection_made = _http._Connection.connection_made

    def noted(self: _http._Connection, transport: asyncio.Transport) -> None:
        small = transport.get_extra_info("socket")
        small.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
        connection_made(self, transport)
        one.made.append(self)

    monkeypatch.setattr(_http._Connection, "connection_made", noted)
    yield one
    one.close()


def test_strangers_make_room_before_anybody_whose_token_was_accepted(
    lakana: Instance, crowd: _Crowd, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first of them goes, though it is busy and reads a little; a newcomer has some time."""
    monkeypatch.setattr(_http, "_MOST_OPEN", 5)

    async def act(raw: Raw) -> None:
        crowd.raw = raw
        slow = await crowd.connect()
        await crowd.unread(slow, ANA)
        idle = await crowd.connect()
        await crowd.send(idle, BEN)
        assert await crowd.name(idle) == "ben"
        reader = await crowd.connect()
        await crowd.unread(reader, None)
        await crowd.unread(await crowd.connect(), None)
        newcomer = await crowd.connect()
        while crowd.made[2]._busy():  # it reads all of it, and asks again
            assert await asyncio.get_running_loop().sock_recv(reader, 65536)
        await crowd.unread(reader, None)
        await crowd.connect()
        assert crowd.cut() == [2]
        await crowd.connect()
        assert crowd.cut() == [2, 3]
        for client in (newcomer, idle):
            await crowd.send(client, BEN)
            assert await crowd.name(client) == "ben"
        assert await crowd.name(slow) == lakana.people[ANA]

    _with(lakana, act)


def test_a_token_that_is_known_keeps_its_place_while_lakana_is_slow(
    lakana: Instance, crowd: _Crowd, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its connection is safe before the check ends; that of an unknown token is not."""
    monkeypatch.setattr(_http, "_MOST_OPEN", 2)
    go = threading.Event()

    async def act(raw: Raw) -> None:
        crowd.raw = raw
        assert (await raw.ask(BEN, "tools/list", Connection="close")).status_code == 200
        lakana.hold = lambda token, path: path.endswith("/whoami") and go.wait(10)
        known, unknown = await crowd.connect(), await crowd.connect()
        await crowd.send(known, BEN)
        await crowd.send(unknown, ANA)
        await _until(
            lambda: lakana.by(BEN, "GET", "/whoami") == 2 and lakana.by(ANA, "GET", "/whoami") == 1
        )
        await crowd.connect()
        await crowd.connect()
        assert crowd.cut() == [2, 3]
        go.set()
        assert await crowd.name(known) == "ben"

    _with(lakana, act)


def test_a_refused_token_protects_its_connection_no_longer(
    lakana: Instance, crowd: _Crowd, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It was known, and accepted here before. A Lakana that is busy refuses nobody."""
    monkeypatch.setattr(_http, "_MOST_OPEN", 2)

    async def act(raw: Raw) -> None:
        crowd.raw = raw
        client = await crowd.connect()
        await crowd.send(client, BEN)
        assert await crowd.name(client) == "ben"
        with monkeypatch.context() as patch:
            patch.setattr(lakana, "answer", lambda *asked: (503, {"code": "busy", "detail": "x"}))
            await crowd.send(client, BEN)
            assert (await crowd.read(client))["error"] == "busy"
        await crowd.connect()
        await crowd.connect()
        assert crowd.cut() == [1]
        del lakana.people[BEN]
        await crowd.send(client, BEN)
        assert (await crowd.read(client))["error"] == "invalid_token"
        await crowd.connect()
        assert crowd.cut() == [0, 1]

    _with(lakana, act)


def test_an_answer_that_was_read_slowly_ends_when_it_was_read(
    lakana: Instance, crowd: _Crowd, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its client is quiet from then on, so another that was answered before makes room."""
    monkeypatch.setattr(_http, "_MOST_OPEN", 2)

    async def act(raw: Raw) -> None:
        crowd.raw = raw
        slow = await crowd.connect()
        await crowd.unread(slow, ANA)
        other = await crowd.connect()
        await crowd.send(other, BEN)
        assert await crowd.name(other) == "ben"
        assert await crowd.name(slow) == lakana.people[ANA]
        await _until(lambda: not crowd.made[0]._busy())
        await crowd.connect()
        assert crowd.cut() == [1]

    _with(lakana, act)


def test_sessions_that_open_at_the_same_time_count_too(
    lakana: Instance, queue: Queue, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_http, "_MOST_SESSIONS", 2)
    monkeypatch.setattr(_checks, "_MOST_AT_ONCE", 8)
    go = threading.Event()
    lakana.hold = lambda token, path: go.wait(10)
    hello = {"protocolVersion": "2025-11-25", "capabilities": {}}
    hello["clientInfo"] = {"name": "test", "version": "1"}
    opened: list[str] = []

    async def act(raw: Raw) -> None:
        async def begin() -> None:
            body = {"id": 1, "method": "initialize", "params": hello}
            answer = await raw.in_session(ANA, None, body)
            assert answer.status_code in {200, 429}
            opened.extend(answer.headers.get_list("mcp-session-id"))

        async with anyio.create_task_group() as group:
            for _ in range(8):
                group.start_soon(begin)
            await _until(lambda: len(queue._running) == 8)
            go.set()
        listing = {"id": 2, "method": "tools/list", "params": {}}
        alive = [(await raw.in_session(ANA, one, listing)).status_code for one in opened]
        assert 1 <= alive.count(200) <= 2
        # Nothing is counted for ever: there is room again for another.
        await raw.open(ANA)

    _with(lakana, act)


def test_a_stranger_cannot_fill_the_log(
    lakana: Instance, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    now = [100.0]
    monkeypatch.setattr(_http, "_clock", lambda: now[0])

    async def act(raw: Raw) -> None:
        for minute in range(2):
            now[0] += 61 * minute
            for number in range(5):
                await raw.ask(None, "tools/list", None, Host=f"evil{number}.example.com")
                await raw.ask(None, "tools/list", None, Origin=f"https://evil{number}.com")

    _with(lakana, act)
    lines = [one for one in caplog.messages if "evil" in one]
    assert len(lines) == 4
    assert [one.partition(" (")[2] for one in lines] == [
        "",
        "",
        *["4 more like it since the last)"] * 2,
    ]


def test_an_error_is_always_written(caplog: pytest.LogCaptureFixture) -> None:
    """Only what a stranger can cause is counted."""
    with _http._few_lines():
        for _ in range(3):
            logging.getLogger("uvicorn.error").error("something broke")
    assert caplog.messages == ["something broke"] * 3


def test_a_proxy_of_the_environment_reads_no_token(
    lakana: Instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It would, for an address with http://; with https:// it passes on what it cannot read."""
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    with socket.create_server(("127.0.0.1", 0)) as proxy, ThreadPoolExecutor(1) as pool:
        proxy.settimeout(10)
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            monkeypatch.setenv(name, f"http://127.0.0.1:{proxy.getsockname()[1]}")
            monkeypatch.setenv(name.lower(), f"http://127.0.0.1:{proxy.getsockname()[1]}")

        async def act(raw: Raw) -> None:
            assert _named(await raw.ask(ANA, "tools/call", _WHO)) == "ana"

        async def run() -> None:
            async with (
                shared(lakana.url) as url,
                httpx.AsyncClient(timeout=20, trust_env=False) as http,
            ):
                await act(Raw(http, url))

        anyio.run(run)

        def listen() -> bytes:
            stream, _ = proxy.accept()
            with stream:
                return stream.recv(4096)

        seen = pool.submit(listen)
        with (
            _http._http_client("https://lakana.invalid", 5) as client,
            pytest.raises(httpx.HTTPError),
        ):
            client.get("/api/v1/whoami", headers={"Authorization": f"Bearer {ANA}"})
        said = seen.result(10)
    assert said.startswith(b"CONNECT lakana.invalid:443 ")
    assert ANA.encode() not in said


@pytest.mark.parametrize("limit", ["calls", "requests"])
def test_one_identity_cannot_take_every_place(
    lakana: Instance, monkeypatch: pytest.MonkeyPatch, limit: str
) -> None:
    """Its tokens count together; another identity is answered meanwhile."""
    if limit == "calls":
        monkeypatch.setattr("lakana.mcp._caller.AT_ONCE", 2)
    else:
        monkeypatch.setattr(_http, "_MOST_OF_ONE", 2)
    both, go = threading.Barrier(3), threading.Event()

    def hold(token: str, path: str) -> None:
        if token != BEN and path.partition("?")[0].endswith("/environments"):
            both.wait(10)
            go.wait(10)

    lakana.hold = hold

    async def act(raw: Raw) -> None:
        async with anyio.create_task_group() as group:
            group.start_soon(raw.ask, ANA, "tools/call", _WHO)
            group.start_soon(raw.ask, ANA_TOO, "tools/call", _WHO)
            await anyio.to_thread.run_sync(both.wait)
            assert _named(await raw.ask(BEN, "tools/call", _WHO)) == "ben"
            if limit == "requests":
                assert (await raw.ask(ANA, "tools/list")).status_code == 429
            else:
                with anyio.move_on_after(0.2) as waiting:
                    await raw.ask(ANA, "tools/call", _WHO)
                assert waiting.cancelled_caught
                assert lakana.by(ANA, "GET", "/environments") == 1
            go.set()

    _with(lakana, act)


def test_a_further_session_ends_the_one_that_was_not_used_for_longest(
    lakana: Instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Programs often leave without a word; that must not lock their person out."""
    monkeypatch.setattr(_http, "_MOST_SESSIONS", 2)
    body = {"id": 2, "method": "tools/list", "params": {}}

    async def act(raw: Raw) -> None:
        other = await raw.open(BEN)
        first, second = await raw.open(ANA), await raw.open(ANA_TOO)
        assert (await raw.in_session(ANA, first, body)).status_code == 200
        third = await raw.open(ANA)
        found = [
            (await raw.in_session(token, session, body)).status_code
            for token, session in ((ANA, first), (ANA_TOO, second), (ANA, third), (BEN, other))
        ]
        assert found == [200, 404, 200, 200]

    _with(lakana, act)


def test_nothing_of_one_answer_goes_with_the_request_of_another(lakana: Instance) -> None:
    """All share the connections to Lakana, and a proxy before it may set cookies."""
    lakana.answer_headers = lambda token: {"Set-Cookie": f"who={token[-3:]}; Path=/"}

    async def act(raw: Raw) -> None:
        assert _named(await raw.ask(ANA, "tools/call", _WHO)) == "ana"
        assert _named(await raw.ask(BEN, "tools/call", _WHO)) == "ben"

    _with(lakana, act)
    assert not [
        headers for headers in lakana.headers if "cookie" in {key.lower() for key in headers}
    ]


def test_the_library_never_sees_a_token(lakana: Instance, monkeypatch: pytest.MonkeyPatch) -> None:
    """What it does not have, it cannot log or pass on."""
    seen: list[str] = []
    handle = StreamableHTTPSessionManager.handle_request

    async def noted(
        manager: StreamableHTTPSessionManager, scope: Scope, receive: Receive, send: Send
    ) -> None:
        seen.append(repr({**scope, _http._CALLER: None}))
        await handle(manager, scope, receive, send)

    monkeypatch.setattr(StreamableHTTPSessionManager, "handle_request", noted)

    async def act(raw: Raw) -> None:
        assert _named(await raw.ask(ANA, "tools/call", _WHO)) == "ana"

    _with(lakana, act)
    assert len(seen) == 1
    assert ANA not in seen[0]


def test_a_redirect_takes_the_token_nowhere(lakana: Instance) -> None:
    with instance() as elsewhere:
        lakana.answer_headers = lambda token: {"Location": f"{elsewhere.url}/api/v1/whoami"}

        async def act(raw: Raw) -> None:
            assert (await raw.ask(ANA, "tools/list")).status_code == 503

        _with(lakana, act)
        assert elsewhere.asked == []


def test_a_token_revoked_during_a_call_says_whom_to_tell(lakana: Instance) -> None:
    def hold(token: str, path: str) -> None:
        if path.partition("?")[0].endswith("/environments"):
            lakana.people.pop(token, None)

    lakana.hold = hold

    async def act(raw: Raw) -> None:
        answer = (await raw.ask(ANA, "tools/call", _WHO)).json()["result"]
        error = json.loads(answer["content"][0]["text"])
        assert (error["status"], "lakana login" in error["detail"]) == (401, False)
        assert "give it a new one" in error["detail"]

    _with(lakana, act)
