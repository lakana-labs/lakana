"""The MCP server over HTTP on a free port, and programs that talk to it, for tests."""

from __future__ import annotations

import contextlib
import socket
from collections.abc import AsyncGenerator
from typing import Any

import anyio
import httpx
import httpx2
from mcp import Client as Agent
from mcp.client.streamable_http import streamable_http_client

from lakana.mcp._http import http_server, serve

VERSION = "2026-07-28"
"""The protocol without sessions."""


@contextlib.asynccontextmanager
async def shared(url: str, **options: Any) -> AsyncGenerator[str]:  # ruff: ignore[any-type]
    """Run the MCP server over HTTP on a free port of this machine.

    Parameters
    ----------
    url
        The address of Lakana.
    **options
        Those of `http_server`.

    Yields
    ------
    str
        The address for agents.
    """
    front, server = http_server(url, **options)
    listening = socket.create_server(("127.0.0.1", 0))
    async with anyio.create_task_group() as group:
        group.start_soon(serve, front, server, listening)
        try:
            with anyio.fail_after(20):
                yield f"http://127.0.0.1:{listening.getsockname()[1]}/mcp"
        finally:
            server.should_exit = True


@contextlib.asynccontextmanager
async def agent_of(
    token: str,
    url: str,
    mode: str = "auto",
    **options: Any,  # ruff: ignore[any-type]
) -> AsyncGenerator[Agent]:
    """Connect the library's own client.

    Parameters
    ----------
    token
        The token it sends.
    url
        The address of the MCP server.
    mode
        ``legacy`` for a program of the 2025 protocol.
    **options
        Those of the client.

    Yields
    ------
    Agent
        The client.
    """
    headers = {"Authorization": f"Bearer {token}"}
    async with (
        httpx2.AsyncClient(headers=headers, timeout=20) as http,
        Agent(streamable_http_client(url, http_client=http), mode=mode, **options) as agent,
    ):
        yield agent


def message(method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    """Build a request of the protocol without sessions.

    Parameters
    ----------
    method
        Its method.
    params
        Its parameters.

    Returns
    -------
    dict
        The arguments of an HTTP request, but for the token.
    """
    meta = {
        "io.modelcontextprotocol/protocolVersion": VERSION,
        "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "1"},
        "io.modelcontextprotocol/clientCapabilities": {"elicitation": {"form": {}}},
    }
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": method,
        "params": {**(params or {}), "_meta": meta},
    }
    headers = {
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": VERSION,
        "Mcp-Method": method,
    }
    if params and "name" in params:
        headers["Mcp-Name"] = params["name"]
    return {"json": body, "headers": headers}


class Raw:
    """A program that speaks HTTP itself.

    Parameters
    ----------
    http
        Its connections.
    url
        The address of the MCP server.
    """

    def __init__(self, http: httpx.AsyncClient, url: str) -> None:
        self.http, self.url = http, url

    async def ask(
        self, token: str | None, method: str, params: dict[str, Any] | None = None, **more: str
    ) -> httpx.Response:
        """Send a request of the protocol without sessions.

        Parameters
        ----------
        token
            The token, if it sends one.
        method
            The protocol's method.
        params
            Its parameters.
        **more
            Further headers.

        Returns
        -------
        httpx.Response
            The answer.
        """
        built = message(method, params)
        built["headers"] |= more
        if token is not None:
            built["headers"]["Authorization"] = f"Bearer {token}"
        return await self.http.post(self.url, **built)

    async def in_session(
        self, token: str, session: str | None, body: dict[str, Any]
    ) -> httpx.Response:
        """Send a message of the older protocol.

        Parameters
        ----------
        token
            The token.
        session
            The session's id; `None` before there is one.
        body
            The message.

        Returns
        -------
        httpx.Response
            The answer.
        """
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json, text/event-stream",
        }
        if session is not None:
            headers |= {"Mcp-Session-Id": session, "MCP-Protocol-Version": "2025-11-25"}
        return await self.http.post(self.url, json={"jsonrpc": "2.0", **body}, headers=headers)

    async def open(self, token: str, *, asks: bool = False) -> str:
        """Open a session of the older protocol.

        Parameters
        ----------
        token
            The token.
        asks
            Whether the program can ask its person.

        Returns
        -------
        str
            Its id.
        """
        hello = {
            "protocolVersion": "2025-11-25",
            "capabilities": {"elicitation": {}} if asks else {},
            "clientInfo": {"name": "test", "version": "1"},
        }
        opened = await self.in_session(
            token, None, {"id": 1, "method": "initialize", "params": hello}
        )
        assert opened.status_code == 200, opened.text
        session = opened.headers["mcp-session-id"]
        await self.in_session(token, session, {"method": "notifications/initialized"})
        return session


def call_of(tool: str, **arguments: object) -> dict[str, Any]:
    """Build the parameters of a tool call.

    Parameters
    ----------
    tool
        The tool.
    **arguments
        Its arguments.

    Returns
    -------
    dict
        The parameters.
    """
    return {"name": tool, "arguments": arguments}
