"""The command `lakana mcp serve`: what it needs, and what it writes to standard output."""

from __future__ import annotations

import contextlib
import json
import os
import re
import signal
import socket
import subprocess  # nosec B404 -- fixed argv in tests
import sys
import threading
from collections.abc import Generator, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import anyio
import httpx
import pytest
from conftest import TOKEN, FakeApi, invoke, make_state
from mcp import Client as Agent
from mcp import StdioServerParameters
from mcp_shared import ANA, BEN, instance
from packaging.specifiers import SpecifierSet
from scripts.test_support.cli_env import CLEARED
from scripts.test_support.mcp_http import call_of, message
from uvicorn.protocols.http.h11_impl import H11Protocol

from lakana.cli._state import CliState
from lakana.cli.mcp import _other_uvicorn
from lakana.mcp import _server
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

    def __init__(self, url: str, home: Path, first: str = "") -> None:
        """Start the command and say hello.

        Parameters
        ----------
        url
            The API's address.
        home
            An empty home directory.
        first
            Python code that the process runs before the command.
        """
        place = {"HOME": str(home), "XDG_CONFIG_HOME": str(home)}
        self.process = subprocess.Popen(  # nosec B603 -- fixed argv
            [*_COMMAND[:2], f"{first}\n{_COMMAND[2]}", *_COMMAND[3:]],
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


_KEEPS_THE_STREAMS = """
import anyio
kept, wrap = [], anyio.wrap_file
anyio.wrap_file = lambda file: kept.append(file) or wrap(file)
"""
"""Keeps the command's streams until Python ends, as a thread of anyio does now and then."""


def test_an_answer_that_nobody_reads_any_more_is_dropped_without_a_word(tmp_path: Path) -> None:
    """The open call gets a short answer when the agent goes, which stays in the output's buffer.

    Python writes out what a stream still holds when it frees it, and reports a broken pipe then.
    """
    with socket.create_server(("127.0.0.1", 0)) as silent:
        url = f"http://127.0.0.1:{silent.getsockname()[1]}"
        agent = _Agent(url, tmp_path, _KEEPS_THE_STREAMS)
        agent.say(_request(2, "tools/call", {"name": "list_environments", "arguments": {}}))
        connection, _ = silent.accept()
        with connection:
            assert agent.process.stdout is not None
            agent.process.stdout.close()
            assert agent.leave() == (0, b"", b"")


_PRINTS_DURING_A_CALL = """
import httpx
send = httpx.Client.send
httpx.Client.send = lambda *args, **more: print("stray") or send(*args, **more)
"""


def test_what_else_is_printed_during_a_call_does_not_reach_the_agent(
    api_url: str, tmp_path: Path
) -> None:
    agent = _Agent(api_url, tmp_path, _PRINTS_DURING_A_CALL)
    called = agent.ask(2, "tools/call", {"name": "list_environments", "arguments": {}})
    assert called["structuredContent"]["items"][0]["name"] == "dév"
    assert agent.leave() == (0, b"", b"stray\n")


@contextlib.contextmanager
def _standard_streams(monkeypatch: pytest.MonkeyPatch) -> Generator[tuple[int, int, int]]:
    """Give this process other standard streams, and take them back at the end.

    Parameters
    ----------
    monkeypatch
        Sets Python's own objects for them.

    Yields
    ------
    tuple of int
        The other ends: where to write the input, and where to read the output and the errors.
    """
    kept = [os.dup(number) for number in range(3)]
    (reads, to_input), (output, writes), (errors, writes_errors) = (os.pipe() for _ in range(3))
    for number, end in enumerate((reads, writes, writes_errors)):
        os.dup2(end, number)
        os.close(end)
    try:
        with (
            open(0, encoding="utf-8", closefd=False) as stdin,
            open(1, "w", encoding="utf-8", closefd=False) as stdout,
        ):
            monkeypatch.setattr(sys, "stdin", stdin)
            monkeypatch.setattr(sys, "stdout", stdout)
            yield to_input, output, errors
    finally:
        monkeypatch.undo()
        for number, old in enumerate(kept):
            os.dup2(old, number)
            os.close(old)
        for end in (output, errors):
            os.close(end)


def test_the_standard_output_is_back_once_the_agent_has_gone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Meanwhile it belongs to the protocol, and what is printed goes to standard error."""
    answers: list[bytes] = []

    with _standard_streams(monkeypatch) as (to_input, output, errors):

        def talk() -> None:
            with open(to_input, "wb") as agent:
                agent.write(json.dumps(_request(1, "initialize", _HELLO)).encode() + b"\n")
                agent.flush()
                answers.append(os.read(output, 1_000_000))
                print("stray")

        talking = threading.Thread(target=talk, daemon=True)
        talking.start()
        anyio.run(_server._serve, _server.build_server(FakeApi().client()))
        talking.join(10)
        os.write(1, b"back")
        assert os.read(output, 1_000) == b"back"
        assert os.read(errors, 1_000) == b"stray\n"
    assert json.loads(answers[0])["id"] == 1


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


@pytest.mark.parametrize("lacking", ["module", "on_response_complete", "cycle"])
def test_a_uvicorn_without_the_parts_that_guard_the_server_is_refused(
    lacking: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its next release may be built differently; slow clients would then never be cut off."""
    if lacking == "module":
        monkeypatch.delitem(sys.modules, "lakana.mcp._http")
        monkeypatch.setitem(sys.modules, "uvicorn.protocols.http.h11_impl", None)
    elif lacking == "cycle":
        monkeypatch.setattr(H11Protocol, "__init__", lambda self: None)
    else:
        monkeypatch.delattr(H11Protocol, lacking)

    def listen(address: str, port: int) -> socket.socket:
        raise AssertionError

    monkeypatch.setattr("lakana.cli.mcp._listen", listen)
    state = CliState(config_path=tmp_path / "none.toml")
    result = invoke(state, "--url", "https://lakana.test", "mcp", "serve", "--http")
    said = " ".join(result.stderr.split())
    assert (result.exit_code, "pip install 'uvicorn==0.58.0'" in said) == (3, True)
    assert "Serving" not in said
    assert lacking == "module" or lacking in said


def test_the_uvicorn_that_a_message_names_is_one_that_the_extra_takes() -> None:
    build = (Path(__file__).parents[2] / "hatch_build.py").read_text(encoding="utf-8")
    (taken,) = re.findall(r'"uvicorn([^"]+)"', build)
    (named,) = re.findall(r"uvicorn==([0-9.]+)", _other_uvicorn("cycle"))
    assert SpecifierSet(taken).contains(named)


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
    started["unattended"] = False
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
    (options,) = served
    assert options == {
        "metadata_only": False,
        "allow": ["runs", "deploys"],
        "protected": ["prod"],
        "unattended": False,
    }
    assert "--unattended" not in result.stderr
    result, served = _serve(_knows("prod"), tmp_path, monkeypatch, *_ALLOWED, "--unattended")
    assert served == [{**options, "unattended": True}]
    assert "no person confirms what --allow offers" in result.stderr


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


@pytest.mark.parametrize(
    "options", [["--allow-protected", "prod"], ["--unattended"], ["--allow", "everything"]]
)
def test_an_option_that_allows_nothing_is_a_mistake(
    options: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result, served = _serve(_knows("prod"), tmp_path, monkeypatch, *options)
    assert (result.exit_code, served) == (2, [])
    assert "--allow" in result.stderr


def _start_shared(url: str, home: Path, *options: str) -> tuple[subprocess.Popen[bytes], str]:
    """Run the command with ``--http`` on a free port, with a sign-in lying around everywhere.

    Parameters
    ----------
    url
        The address of Lakana.
    home
        A home directory, which gets a profile with a token.
    *options
        Further options.

    Returns
    -------
    tuple
        The process, and the address it says to serve agents at.
    """
    profile = home / "lakana" / "config.toml"
    profile.parent.mkdir()
    profile.write_text(f'default_profile = "me"\n[profiles.me]\nurl = "{url}"\ntoken = "{ANA}"\n')
    profile.chmod(0o600)
    place = {"HOME": str(home), "XDG_CONFIG_HOME": str(home)}
    process = subprocess.Popen(  # nosec B603 -- fixed argv
        [*_COMMAND, "--http", "--port", "0", *options],
        env={**_ENVIRONMENT, **place, "LAKANA_URL": url, "LAKANA_TOKEN": ANA},
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert process.stderr is not None
    said = process.stderr.readline().decode()
    assert said.startswith("Serving AI agents at http://127.0.0.1:"), said
    return process, said.split()[4].rstrip(".")


@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
def test_the_shared_command_uses_no_sign_in_of_its_own_and_ends_in_order(
    signum: signal.Signals, tmp_path: Path
) -> None:
    """A profile and `LAKANA_TOKEN` are there, and a request without a token gets nothing.

    The signal cancels the query that runs, with the token it was asked with.
    """
    with instance() as lakana:
        process, url = _start_shared(lakana.url, tmp_path)
        try:
            with httpx.Client(timeout=20) as http:
                refused = http.post(url, **message("tools/list"))
                assert (refused.status_code, lakana.asked) == (401, [])
                query = call_of("run_query", environment="dev", sql="SELECT 1")
                asked = message("tools/call", query)
                asked["headers"]["Authorization"] = f"Bearer {BEN}"
                threading.Thread(target=lambda: _post(url, asked), daemon=True).start()
                assert lakana.running.wait(10)
            process.send_signal(signum)
            process.wait(20)
            assert process.stdout is not None
            assert process.stderr is not None
            output, errors = process.stdout.read(), process.stderr.read()
        finally:
            process.kill()
            process.communicate()
    assert lakana.cancelled.is_set()
    assert {token for token, _, _ in lakana.asked} == {BEN}
    assert process.returncode == (130 if signum == signal.SIGINT else -signum)
    assert output == b""
    assert b"LAKANA_TOKEN is set and not used" in errors
    assert b"secretof" not in errors


def _post(url: str, request: dict[str, Any]) -> None:
    """Send a request whose answer may never come.

    Parameters
    ----------
    url
        Where to.
    request
        The arguments of the request.
    """
    with contextlib.suppress(httpx.HTTPError):
        httpx.post(url, timeout=20, **request)


@pytest.mark.parametrize(
    ("options", "said"),
    [
        (["--port", "9"], "need --http"),
        (["--public-url", "https://x.example.com"], "need --http"),
        (["--http"], "pass --url"),
        (["--http", "--host", "0.0.0.0"], "--public-url https://mcp.example.com"),
        (["--http", "--public-url", "mcp.example.com"], "--public-url takes an address"),
        (["--http", "--public-url", "https://*"], "--public-url takes an address"),
        (["--http", "--allow-origin", "*"], "--allow-origin takes an address"),
        (["--http", "--allow-origin", "https://a.example.com/x"], "--allow-origin takes"),
    ],
)
def test_an_option_that_would_open_the_server_wrongly_is_refused(
    options: list[str], said: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result, served = _shared(tmp_path, monkeypatch, *options, url=said != "pass --url")
    assert (result.exit_code, served) == (2, [])
    assert said in " ".join(result.stderr.split())


@pytest.mark.parametrize("host", ["127.0.0.1", "nowhere.invalid"])
def test_an_address_that_is_taken_or_unknown_ends_the_command(
    host: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def nowhere(host: str, *rest: object, **more: object) -> list[object]:
        raise socket.gaierror(socket.EAI_NONAME, "no such name")

    with socket.create_server(("127.0.0.1", 0)) as taken:
        port = str(taken.getsockname()[1])
        if host != "127.0.0.1":
            monkeypatch.setattr(socket, "getaddrinfo", nowhere)
        options = ["--http", "--host", host, "--port", port]
        public = ["--public-url", "https://mcp.example.com"]
        result, served = _shared(tmp_path, monkeypatch, *options, *public, listens=True)
    assert (result.exit_code, served) == (1, [])
    assert f"Could not listen on {host}, port {port}" in " ".join(result.stderr.split())


@pytest.mark.parametrize("before", [["--url", "http://ana:pw@lakana.test"], ["--profile", "me"]])
def test_the_shared_command_takes_no_sign_in(
    before: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result, served = _shared(tmp_path, monkeypatch, "--http", before=before)
    assert (result.exit_code, served) == (2, [])
    assert "pw" not in result.stderr


def _shared(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *options: str,
    url: bool = True,
    before: list[str] | None = None,
    listens: bool = False,
) -> tuple[Any, list[dict[str, Any]]]:
    """Run the command up to where it would serve over HTTP.

    Parameters
    ----------
    tmp_path
        Pytest's per-test directory.
    monkeypatch
        Replaces the serving.
    *options
        The command's options.
    url
        Whether the address of Lakana is given.
    before
        The options before the command, in place of that address.
    listens
        Whether it really listens where it is told to; otherwise on this machine only, and what it
        was told is in the result as ``listening``.

    Returns
    -------
    tuple
        The command's result, and what each serving was started with.
    """
    served: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "lakana.mcp._http.serve_http",
        lambda url, listening, **options: served.append({"url": url, **options, **told}),
    )
    told: dict[str, Any] = {}

    def listen(address: str, port: int) -> socket.socket:
        told["listening"] = address
        return socket.create_server(("127.0.0.1", 0))

    if not listens:
        monkeypatch.setattr("lakana.cli.mcp._listen", listen)
    place = before or (["--url", "https://lakana.test"] if url else [])
    state = CliState(config_path=tmp_path / "none.toml")
    return invoke(state, *place, "mcp", "serve", *options), served


@pytest.mark.parametrize(
    ("options", "warned"),
    [
        (["--public-url", "https://mcp.example.com:443/lakana"], None),
        (["--public-url", "http://mcp.example.com"], "tokens travel in clear text"),
        (["--public-url", "https://mcp.example.com", "--host", "0.0.0.0"], "without TLS"),
    ],
)
def test_the_shared_command_says_when_tokens_can_be_read_on_the_way(
    options: list[str],
    warned: str | None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    further = ["--allow-origin", "https://agents.example.com", "--allow", "runs", "--metadata-only"]
    further.append("--unattended")
    result, served = _shared(tmp_path, monkeypatch, "--http", *options, *further)
    assert result.exit_code == 0, result.stderr
    said = " ".join(result.stderr.split())
    assert ("Warning" in said) == (warned is not None)
    assert (warned or "Serving AI agents") in said
    (options_of,) = served
    assert options_of.pop("hosts") == [urlsplit(options[1]).netloc, "mcp.example.com"]
    listening = options_of.pop("listening")
    assert listening == ("0.0.0.0" if "0.0.0.0" in options else "127.0.0.1")  # nosec B104
    assert options_of == {
        "url": "https://lakana.test",
        "origins": ["https://agents.example.com"],
        "metadata_only": True,
        "allow": ["runs"],
        "protected": (),
        "unattended": True,
    }


@pytest.mark.parametrize(
    ("url", "warned"),
    [
        ("http://lakana.test:8000", True),
        ("https://lakana.test", False),
        ("http://localhost:8000", False),
        ("http://127.0.0.1:8000", False),
    ],
)
def test_the_shared_command_warns_of_the_way_to_lakana(
    url: str, warned: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every agent's token travels there."""
    result, served = _shared(tmp_path, monkeypatch, "--http", before=["--url", url])
    assert (result.exit_code, len(served)) == (0, 1)
    said = " ".join(result.stderr.split())
    assert ("the address of your Lakana begins with http://" in said) == warned


@pytest.mark.parametrize(
    ("host", "public", "said"),
    [
        ("::1", [], "Serving AI agents at http://[::1]:"),
        ("::", ["--public-url", "https://mcp.example.com"], "listens on [::]:"),
    ],
)
def test_the_shared_command_takes_an_ipv6_address(
    host: str, public: list[str], said: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    options = ["--http", "--host", host]
    result, served = _shared(tmp_path, monkeypatch, *options, *public)
    assert (result.exit_code, [one["listening"] for one in served]) == (0, [host])
    assert said in " ".join(result.stderr.split())
    if public:
        result, served = _shared(tmp_path, monkeypatch, *options)
        assert (result.exit_code, served) == (2, [])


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
