"""The command `lakana mcp serve`: what it needs, and what it writes to standard output."""

from __future__ import annotations

import json
import os
import signal
import socket
import subprocess  # nosec B404 -- fixed argv in tests
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import anyio
import pytest
from conftest import TOKEN, FakeApi, invoke, make_state
from mcp import Client as Agent
from mcp import StdioServerParameters
from scripts.test_support.cli_env import CLEARED

from lakana.cli._state import CliState
from lakana.mcp._tools import TOOLS

_COMMAND = [sys.executable, "-c", "from lakana.cli.app import main; main()", "mcp", "serve"]


_ENVIRONMENT = {
    name: value
    for name, value in os.environ.items()
    if name not in CLEARED and not name.startswith(("COV_CORE_", "COVERAGE_"))
}
"""The environment of a child process: no settings of the caller, and no coverage measurement."""


class _Api(BaseHTTPRequestHandler):
    """A platform API with one environment."""

    def do_GET(self) -> None:
        """Answer every request with the list of environments."""
        environment = {
            "name": "dév",
            "storage_root": "s3://b",
            "storage_secret_ref": None,
            "is_protected": False,
            "properties": {},
        }
        body = json.dumps({"items": [environment], "next_cursor": None}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        """Write no log.

        Parameters
        ----------
        format
            The line's format.
        *args
            Its values.
        """


@pytest.fixture
def api_url(request: pytest.FixtureRequest) -> Iterator[str]:
    """Serve `_Api`, or the API a test names, on a free port of this machine.

    Parameters
    ----------
    request
        Holds the class of the API.

    Yields
    ------
    str
        Its address.
    """
    with ThreadingHTTPServer(("127.0.0.1", 0), getattr(request, "param", _Api)) as server:
        threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        yield f"http://127.0.0.1:{server.server_port}"
        server.shutdown()


def _request(number: int, method: str, params: dict[str, Any]) -> dict[str, Any]:
    """Build a request of the protocol.

    Parameters
    ----------
    number
        Its id.
    method
        Its method.
    params
        Its parameters.

    Returns
    -------
    dict
        The request.
    """
    return {"jsonrpc": "2.0", "id": number, "method": method, "params": params}


_HELLO = {
    "protocolVersion": "2025-06-18",
    "capabilities": {},
    "clientInfo": {"name": "test", "version": "1"},
}


class _QueryApi(_Api):
    """A platform API with one query, which runs until somebody cancels it."""

    running = threading.Event()
    cancelled = threading.Event()

    def _send(self, status: str) -> None:
        """Answer with the query.

        Parameters
        ----------
        status
            Its status.
        """
        body = json.dumps({"query_id": "q-1", "status": status}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        """Answer every request with the running query."""
        self._send("RUNNING")
        self.running.set()

    def do_POST(self) -> None:
        """Take the query, or its end."""
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if self.path.endswith("/cancel"):
            self.cancelled.set()
        self._send("QUEUED")


class _Agent:
    """An agent's program: it runs the command and talks to it line by line."""

    def __init__(self, url: str, home: Path) -> None:
        """Start the command and say hello.

        Parameters
        ----------
        url
            The API's address.
        home
            An empty home directory.
        """
        place = {"HOME": str(home), "XDG_CONFIG_HOME": str(home)}
        self.process = subprocess.Popen(  # nosec B603 -- fixed argv
            _COMMAND,
            env={**_ENVIRONMENT, **place, "LAKANA_URL": url, "LAKANA_TOKEN": TOKEN},
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self.hello = self.ask(1, "initialize", _HELLO)
        self.say({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def say(self, message: dict[str, Any]) -> None:
        """Send a message.

        Parameters
        ----------
        message
            The message.
        """
        assert self.process.stdin is not None
        self.process.stdin.write(json.dumps(message).encode() + b"\n")
        self.process.stdin.flush()

    def ask(self, number: int, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """Send a request and read its answer.

        Parameters
        ----------
        number
            Its id.
        method
            Its method.
        params
            Its parameters.

        Returns
        -------
        dict
            The result.
        """
        assert self.process.stdout is not None
        self.say(_request(number, method, params))
        answer = json.loads(self.process.stdout.readline())
        assert answer["id"] == number
        return answer["result"]

    def leave(self) -> tuple[int, bytes, bytes]:
        """Close the pipe to the command and wait for its end.

        Returns
        -------
        tuple
            Its exit code and the rest of its two outputs.
        """
        output, errors = self.process.communicate(timeout=20)
        return self.process.returncode, output, errors


def test_the_command_speaks_only_the_protocol_and_ends_with_its_input(
    api_url: str, tmp_path: Path
) -> None:
    """Initialize, list the tools, call one, and close the pipe."""
    agent = _Agent(api_url, tmp_path)
    listed = agent.ask(2, "tools/list", {})
    called = agent.ask(3, "tools/call", {"name": "list_environments", "arguments": {}})
    assert agent.leave() == (0, b"", b"")
    assert agent.hello["serverInfo"]["name"] == "lakana"
    assert [tool["name"] for tool in listed["tools"]] == [
        tool.name for tool in TOOLS if not tool.allow
    ]
    assert called["structuredContent"]["items"][0]["name"] == "dév"


def test_an_agent_that_leaves_during_a_call_leaves_no_process_behind(tmp_path: Path) -> None:
    """The API accepts the request and never answers; the agent stops reading and goes."""
    with socket.create_server(("127.0.0.1", 0)) as silent:
        agent = _Agent(f"http://127.0.0.1:{silent.getsockname()[1]}", tmp_path)
        agent.say(_request(2, "tools/call", {"name": "list_environments", "arguments": {}}))
        connection, _ = silent.accept()
        with connection:
            assert agent.process.stdout is not None
            agent.process.stdout.close()
            agent.say(_request(3, "tools/list", {}))
            assert agent.leave() == (0, b"", b"")


@pytest.mark.parametrize("api_url", [_QueryApi], indirect=True)
@pytest.mark.parametrize("signum", [None, signal.SIGINT, signal.SIGTERM])
def test_the_end_of_the_command_cancels_the_query_that_runs(
    signum: signal.Signals | None, api_url: str, tmp_path: Path
) -> None:
    """Nobody reads its result any more, and it would go on costing computing time.

    The command ends with its input, by Ctrl-C or because the agent's program ends it.
    """
    _QueryApi.running.clear()
    _QueryApi.cancelled.clear()
    agent = _Agent(api_url, tmp_path)
    query = {"name": "run_query", "arguments": {"environment": "dev", "sql": "SELECT 1"}}
    agent.say(_request(2, "tools/call", query))
    assert _QueryApi.running.wait(10)
    assert not _QueryApi.cancelled.is_set()
    if signum is not None:
        agent.process.send_signal(signum)
        agent.process.wait(20)  # with its input still open
    assert agent.leave()[0] == (0 if signum is None else -signum)
    assert _QueryApi.cancelled.is_set()


def test_the_librarys_own_client_starts_the_command_and_calls_a_tool(
    api_url: str, tmp_path: Path
) -> None:
    """As an agent's program does: the newest protocol both sides know, over the real pipes."""
    env = {"HOME": str(tmp_path), "XDG_CONFIG_HOME": str(tmp_path)}
    env |= {"LAKANA_URL": api_url, "LAKANA_TOKEN": TOKEN}
    command = StdioServerParameters(command=_COMMAND[0], args=_COMMAND[1:], env=env)

    async def run() -> tuple[int, Any]:
        async with Agent(command) as agent:
            tools = (await agent.list_tools()).tools
            return len(tools), await agent.call_tool("list_environments", {})

    count, result = anyio.run(run)
    assert (count, result.is_error) == (len([tool for tool in TOOLS if not tool.allow]), False)
    assert result.structured_content["items"] == [{"name": "dév", "is_protected": False}]


@pytest.mark.parametrize("missing", ["mcp", "mcp_types", "ServerRequestContext"])
def test_without_a_part_of_the_library_the_command_says_what_to_install(
    missing: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also when another package brought version 1, which has `mcp` but lacks names in it."""
    monkeypatch.delitem(sys.modules, "lakana.mcp._server", raising=False)
    if missing == "ServerRequestContext":
        monkeypatch.delattr("mcp.server.ServerRequestContext")
    else:
        parts = [name for name in sys.modules if name.startswith(f"{missing}.")]
        for name in (missing, *parts):
            monkeypatch.setitem(sys.modules, name, None)
    result = invoke(make_state(tmp_path, FakeApi()), "mcp", "serve")
    assert result.exit_code == 3
    assert "pip install 'lakana[mcp]'" in result.stderr
    assert result.stdout == ""


def test_without_a_sign_in_the_command_ends_before_the_protocol_starts(tmp_path: Path) -> None:
    result = invoke(CliState(config_path=tmp_path / "none.toml"), "mcp", "serve")
    assert result.exit_code == 3
    assert "No credentials" in result.stderr
    assert "lakana login" in result.stderr
    assert result.stdout == ""


def _serve(
    api: FakeApi, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *options: str
) -> tuple[Any, list[dict[str, Any]]]:
    """Run the command in a terminal, up to where it would serve.

    Parameters
    ----------
    api
        The fake platform API.
    tmp_path
        Pytest's per-test directory.
    monkeypatch
        Replaces the serving.
    *options
        The command's options.

    Returns
    -------
    tuple
        The command's result, and what each serving was started with.
    """
    served: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "lakana.mcp._server.serve_stdio", lambda client, **options: served.append(options)
    )
    state = make_state(tmp_path, api, interactive=True)
    return invoke(state, "mcp", "serve", *options), served


@pytest.mark.parametrize("options", [[], ["--metadata-only"]])
def test_a_person_in_a_terminal_is_told_what_the_command_waits_for(
    options: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without --allow nothing is allowed."""
    result, served = _serve(FakeApi(), tmp_path, monkeypatch, *options)
    started = {"metadata_only": bool(options), "allow": [], "protected": ()}
    assert (result.exit_code, result.stdout, served) == (0, "", [started])
    assert "Waiting for an agent" in result.stderr


_ALLOWED = ["--allow", "runs", "--allow", "deploys", "--allow-protected", "prod"]


def _knows(*names: str) -> FakeApi:
    """Build an API that lists environments.

    Parameters
    ----------
    *names
        Their names.

    Returns
    -------
    FakeApi
        The API.
    """
    api = FakeApi()
    items = [{"name": n, "storage_root": "s3://b", "storage_secret_ref": None} for n in names]
    listed = [{**item, "is_protected": True, "properties": {}} for item in items]
    api.on("GET", "/api/v1/environments", json={"items": listed, "next_cursor": None})
    return api


def test_what_is_allowed_reaches_the_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result, served = _serve(_knows("prod"), tmp_path, monkeypatch, *_ALLOWED)
    assert result.exit_code == 0, result.stderr
    assert served == [{"metadata_only": False, "allow": ["runs", "deploys"], "protected": ["prod"]}]


def test_a_misspelled_protected_environment_ends_the_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result, served = _serve(_knows("production"), tmp_path, monkeypatch, *_ALLOWED)
    assert (result.exit_code, served) == (2, [])
    assert "you see no environment named prod" in result.stderr


def test_a_server_that_is_down_does_not_keep_the_command_from_starting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each call reads the protection itself."""
    result, served = _serve(FakeApi(), tmp_path, monkeypatch, *_ALLOWED)
    assert (result.exit_code, len(served)) == (0, 1)
    assert "could not be asked" in result.stderr


@pytest.mark.parametrize("options", [["--allow-protected", "prod"], ["--allow", "everything"]])
def test_an_option_that_allows_nothing_is_a_mistake(
    options: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result, served = _serve(_knows("prod"), tmp_path, monkeypatch, *options)
    assert (result.exit_code, served) == (2, [])
    assert "--allow" in result.stderr


def test_only_the_command_loads_the_mcp_library() -> None:
    """`import lakana` and every other command start as fast as without the extra."""
    code = (
        "import sys, lakana, lakana.cli.app; "
        "print(sorted({'mcp', 'mcp_types', 'pydantic', 'lakana.mcp'} & set(sys.modules)))"
    )
    done = subprocess.run(  # nosec B603 -- fixed argv
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=True,
        env=_ENVIRONMENT,
    )
    assert done.stdout.strip() == "[]"
