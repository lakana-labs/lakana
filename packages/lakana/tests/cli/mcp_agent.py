"""An agent for the tests of the MCP server: it calls tools in memory over the fake API."""

from __future__ import annotations

import json
from typing import Any

import anyio
from conftest import FakeApi
from mcp import Client as Agent
from mcp_types import CallToolResult, TextContent

from lakana.mcp._answers import MAX_ANSWER_BYTES
from lakana.mcp._server import build_server


def page_of(*items: object, following: str | None = None) -> dict[str, Any]:
    """Build the body of a list route.

    Parameters
    ----------
    *items
        The entries.
    following
        The cursor of the next page.

    Returns
    -------
    dict
        The body.
    """
    return {"items": list(items), "next_cursor": following}


def call(
    api: FakeApi,
    tool: str,
    *several: dict[str, Any],
    mode: str = "auto",
    metadata_only: bool = False,
) -> Any:  # ruff: ignore[any-type]
    """Call a tool as an agent does.

    Parameters
    ----------
    api
        The fake platform API.
    tool
        The tool.
    *several
        The arguments of each call, all on one connection.
    mode
        How the client connects: ``legacy`` with the handshake of the 2025 protocol.
    metadata_only
        Whether the server runs with ``--metadata-only``.

    Returns
    -------
    CallToolResult or list of CallToolResult
        The result, or one per call.
    """

    async def run() -> list[CallToolResult]:
        server = build_server(api.client(), metadata_only=metadata_only)
        async with Agent(server, mode=mode) as agent:
            return [await agent.call_tool(tool, arguments) for arguments in several]

    results = anyio.run(run)
    return results if len(results) > 1 else results[0]


def wire_size(result: CallToolResult) -> int:
    """Count the bytes of a result as it is sent.

    Parameters
    ----------
    result
        The result.

    Returns
    -------
    int
        Its size as JSON.
    """
    return len(result.model_dump_json(by_alias=True, exclude_unset=True).encode())


def error_of(result: CallToolResult) -> dict[str, Any]:
    """Read the error of a failed call.

    Parameters
    ----------
    result
        The result.

    Returns
    -------
    dict
        Its ``code``, ``detail`` and ``status``.
    """
    assert result.is_error
    (content,) = result.content
    assert isinstance(content, TextContent)
    return json.loads(content.text)


def assert_shows(answer: Any, body: Any) -> None:  # ruff: ignore[any-type]
    """Check that an answer says what the API said, value by value.

    Parameters
    ----------
    answer
        The answer, or a part of it.
    body
        The API's body, or the same part of it; a field it does not send is not compared.
    """
    if isinstance(answer, dict):
        assert set(answer) & set(body)
        for key in set(answer) & set(body):
            assert_shows(answer[key], body[key])
    elif isinstance(answer, list):
        assert len(answer) == len(body)
        for one, other in zip(answer, body, strict=True):
            assert_shows(one, other)
    else:
        assert answer == body


def walk(api: FakeApi, tool: str, arguments: dict[str, Any]) -> list[dict[str, Any]]:
    """Follow ``next_cursor`` to the end, as the notes tell an agent to.

    Parameters
    ----------
    api
        The fake platform API.
    tool
        The tool.
    arguments
        Its arguments.

    Returns
    -------
    list of dict
        Every answer.
    """
    pages: list[dict[str, Any]] = []
    cursor: dict[str, Any] = {}
    while True:
        result = call(api, tool, {**arguments, **cursor})
        assert not result.is_error, result.content
        assert wire_size(result) < MAX_ANSWER_BYTES
        pages.append(result.structured_content)
        if pages[-1]["next_cursor"] is None:
            return pages
        assert len(pages) < 50
        cursor = {"cursor": pages[-1]["next_cursor"]}
