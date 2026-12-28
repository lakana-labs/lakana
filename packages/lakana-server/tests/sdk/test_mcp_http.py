"""One MCP server over HTTP before the real server: each token sees only its own rights."""

from __future__ import annotations

import socket
import threading
from collections.abc import Iterator
from pathlib import Path

import anyio
import httpx
import pyarrow as pa
import pytest
import uvicorn
from fastapi.testclient import TestClient
from scripts.test_support.mcp_http import Raw, agent_of, call_of, shared

import lakana
import lakana.types

_MODES = ["auto", "legacy"]


@pytest.fixture
def address(client: TestClient) -> Iterator[str]:
    """Serve the test's app on a free port of this machine.

    Parameters
    ----------
    client
        The test client, which has started the app.

    Yields
    ------
    str
        Its address.
    """
    config = uvicorn.Config(client.app, lifespan="off", log_level="warning")
    server = uvicorn.Server(config)
    with socket.create_server(("127.0.0.1", 0)) as listening:
        thread = threading.Thread(target=server.run, args=([listening],), daemon=True)
        thread.start()
        yield f"http://127.0.0.1:{listening.getsockname()[1]}"
        server.should_exit = True
        thread.join(10)


@pytest.fixture
def tokens(lakana_client: lakana.Client, tmp_path: Path) -> dict[str, lakana.types.IssuedToken]:
    """Make two identities, each with one environment it may read.

    Parameters
    ----------
    lakana_client
        The client of an administrator.
    tmp_path
        Pytest's per-test directory.

    Returns
    -------
    dict
        The token of each, by the name of its environment.
    """
    issued = {}
    for name, kind in (("sales", "USER"), ("finance", "SERVICE_ACCOUNT")):
        storage = {"scheme": "file", "root": f"file://{tmp_path}/{name}", "options": {}}
        lakana_client.environments.create(name, storage=storage)
        lakana_client.tables.create(name, "gold.orders", schema=pa.schema([("id", pa.int64())]))
        lakana_client.principals.create(f"of-{name}", kind)
        lakana_client.grants.grant(
            principal=f"of-{name}", role="ANALYST", kind="ENVIRONMENT", environment=name
        )
        issued[name] = lakana_client.tokens.issue(f"of-{name}", "agent")
    return issued


@pytest.mark.parametrize("mode", _MODES)
def test_two_tokens_on_one_process_see_only_their_own_rights(
    mode: str, address: str, tokens: dict[str, lakana.types.IssuedToken]
) -> None:
    """Their calls alternate; what one may not read is refused to it, not shown as the other."""

    async def run() -> None:
        async with (
            shared(address) as url,
            agent_of(tokens["sales"].token, url, mode) as sales,
            agent_of(tokens["finance"].token, url, mode) as finance,
        ):
            for _ in range(2):
                for own, agent in (("sales", sales), ("finance", finance)):
                    listed = (await agent.call_tool("list_environments", {})).structured_content
                    assert [one["name"] for one in listed["items"]] == [own]
                    for name in tokens:
                        of_it = {"environment": name, "table": "gold.orders"}
                        read = await agent.call_tool("describe_table", of_it)
                        assert read.is_error == (name != own)

    anyio.run(run)


def test_a_revoked_token_and_a_session_of_somebody_else_are_refused(
    address: str,
    lakana_client: lakana.Client,
    tokens: dict[str, lakana.types.IssuedToken],
) -> None:
    listing = {"id": 2, "method": "tools/call", "params": call_of("list_environments")}

    async def run() -> None:
        sales, finance = tokens["sales"].token, tokens["finance"].token
        async with shared(address) as url, httpx.AsyncClient(timeout=20) as http:
            raw = Raw(http, url)
            session = await raw.open(sales)
            assert (await raw.in_session(finance, session, listing)).status_code == 404
            assert "sales" in (await raw.in_session(sales, session, listing)).text
            lakana_client.tokens.revoke("of-sales", tokens["sales"].key_id)
            assert (await raw.in_session(sales, session, listing)).status_code == 401
            assert (await raw.ask(sales, "tools/list")).status_code == 401
            assert (await raw.ask(finance, "tools/list")).status_code == 200
            assert (await raw.ask("lakana_pat_unknown_secret", "tools/list")).status_code == 401

    anyio.run(run)
