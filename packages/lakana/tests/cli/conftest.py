"""Helpers for the CLI unit tests: a fake platform API and a CLI invoker."""

from __future__ import annotations

import functools
import io
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest import mock

import httpx
import pyarrow as pa
import pyarrow.ipc
import typer
import typer.main
import typer.testing
from scripts.test_support.cli_env import clean_cli_env
from typer.testing import CliRunner, Result

import lakana
from lakana.cli._state import CliState, selected_url
from lakana.cli.app import build_app

TOKEN = "lakana_pat_k1_supersecret"
"""The token every fake client authenticates with; `supersecret` must never be printed."""

BASE_URL = "http://lakana.test"


@dataclass
class FakeApi:
    """A table of canned responses keyed by `(method, path)`, recording every request.

    Parameters
    ----------
    routes
        Canned responses; each value builds a fresh `httpx.Response`.
    requests
        Every request received, in order.
    """

    routes: dict[tuple[str, str], Callable[[httpx.Request], httpx.Response]] = field(
        default_factory=dict
    )
    requests: list[httpx.Request] = field(default_factory=list)

    def on(
        self,
        method: str,
        path: str,
        *,
        status: int = 200,
        json: Any = None,  # ruff: ignore[any-type]
        content: bytes | None = None,
    ) -> None:
        """Register a canned response.

        Parameters
        ----------
        method
            HTTP method, e.g. `"GET"`.
        path
            Request path, e.g. `"/api/v1/environments"`.
        status
            Response status code.
        json
            A JSON body, if any.
        content
            A raw body, if any (used instead of `json`).
        """

        def respond(request: httpx.Request) -> httpx.Response:
            if content is not None:
                return httpx.Response(status, content=content)
            if json is None:
                return httpx.Response(status)
            return httpx.Response(status, json=json)

        self.routes[method, path] = respond

    def handle(self, request: httpx.Request) -> httpx.Response:
        """Answer a request from the table, or with a 404 naming what was missing.

        Parameters
        ----------
        request
            The incoming request.

        Returns
        -------
        httpx.Response
            The canned response.
        """
        self.requests.append(request)
        respond = self.routes.get((request.method, request.url.path))
        if respond is None:
            return httpx.Response(
                404,
                json={"detail": f"no fake for {request.method} {request.url.path}"},
            )
        return respond(request)

    def client(self, url: str = BASE_URL, token: str = TOKEN) -> lakana.Client:
        """Build an SDK client that talks to this fake.

        Parameters
        ----------
        url
            The base URL the client is configured with.
        token
            The bearer token the client sends.

        Returns
        -------
        lakana.Client
            A client over `httpx.MockTransport(self.handle)`.
        """
        http = httpx.Client(transport=httpx.MockTransport(self.handle), base_url=url)
        return lakana.Client(url=url, token=token, http_client=http)


def make_state(tmp_path: Path, api: FakeApi, *, interactive: bool = False) -> CliState:
    """Build a `CliState` wired to `api`, with its profile file under `tmp_path`.

    Parameters
    ----------
    tmp_path
        Pytest's per-test directory.
    api
        The fake platform API.
    interactive
        What `CliState.is_interactive` reports.

    Returns
    -------
    CliState
        The state to pass as `obj=` to the CLI.
    """
    return CliState(
        client_factory=lambda state: api.client(),
        login_client_factory=lambda url, token: api.client(url, token),
        is_interactive=lambda: interactive,
        config_path=tmp_path / "lakana" / "config.toml",
    )


def aim(state: CliState, api: FakeApi) -> None:
    """Let the clients of `state` have the address the command chose, and still reach `api`.

    Parameters
    ----------
    state
        A state of `make_state`.
    api
        Its fake platform API.
    """

    def client(url: str, token: str = TOKEN) -> lakana.Client:
        http = httpx.Client(transport=httpx.MockTransport(api.handle), base_url=BASE_URL)
        return lakana.Client(url=url, token=token, http_client=http)

    state.client_factory = lambda chosen: client(
        selected_url(chosen, include_default=True) or BASE_URL
    )
    state.login_client_factory = client


def arrow_bytes(table: pa.Table) -> bytes:
    """Serialize a table as an Arrow IPC file.

    `QueryRun.result` reads the server's response with `pyarrow.ipc.open_file`,
    which needs the Arrow IPC **file** format (magic bytes and footer), not
    the stream format — a fake built with `pyarrow.ipc.new_stream` fails with
    `ArrowInvalid: Not an Arrow file`.

    Parameters
    ----------
    table
        The table.

    Returns
    -------
    bytes
        The serialized file.
    """
    sink = io.BytesIO()
    with pyarrow.ipc.new_file(sink, table.schema) as writer:
        writer.write_table(table)
    return sink.getvalue()


@functools.cache
def _app() -> typer.Typer:
    """Build the CLI app once per process.

    Typer resolves the type hints of every command each time it turns an app into a click
    command, and with ``from __future__ import annotations`` each resolution compiles a
    snippet (about 1.7 million code objects over the unit suite, #101). Nothing reads state
    from the app or its command between invocations: the state comes in through `obj`, the
    environment through `env`. A test that needs an app of its own (a changed registrar, a
    patched command) calls `build_app` itself and runs it with its own runner.

    Returns
    -------
    typer.Typer
        The shared app.
    """
    return build_app()


@functools.cache
def _command() -> Any:  # ruff: ignore[any-type]
    """Turn the shared app into its command, once per process.

    Returns
    -------
    Any
        The root group (Typer's own vendored click type, which it does not export).
    """
    return typer.main.get_command(_app())


def invoke(
    state: CliState, *args: str, input: str | None = None, env: dict[str, str] | None = None
) -> Result:
    """Run the CLI in-process with a clean environment.

    Parameters
    ----------
    state
        The state object the root callback fills in.
    *args
        The command line, without the program name.
    input
        Text fed to stdin (prompts, `--token-stdin`, `-`).
    env
        Environment variables to set on top of the clean environment,
        e.g. `{"LAKANA_PROFILE": "ci"}`.

    Returns
    -------
    typer.testing.Result
        Exit code, stdout, stderr and any exception.
    """
    clean = clean_cli_env(env)
    # `CliRunner.invoke` turns the app into a command on every call: hand it the cached one.
    with mock.patch.object(typer.testing, "_get_command", lambda _app_: _command()):
        return CliRunner().invoke(_app(), list(args), obj=state, input=input, env=clean)


def write_profile_file(path: Path, text: str) -> None:
    """Write a profile file with the permissions the SDK requires.

    Parameters
    ----------
    path
        Where to write it; parent directories are created.
    text
        The TOML content.
    """
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.write_text(text)
    os.chmod(path, 0o600)
