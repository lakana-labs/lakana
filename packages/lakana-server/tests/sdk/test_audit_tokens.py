"""The audit log names the personal access token behind an event, also of work done later."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import anyio
import httpx
import pytest
from fastapi.testclient import TestClient
from mcp import Client as Agent
from mcp_types import ElicitResult
from sqlalchemy import text
from sqlalchemy.orm import Session

import lakana
import lakana.types
from lakana.mcp._server import build_server
from lakana_server.settings import Settings
from tests.conftest import PUBLIC
from tests.sdk.deployable import make_project, work
from tests.server_test_helpers import session_headers, signed_in

_ADMIN = "lakana_pat_testkey_testsecret"


@pytest.fixture
def settings(settings: Settings, tmp_path: Path) -> Settings:
    """Trust the repositories below `tmp_path`.

    Parameters
    ----------
    settings
        The shared settings.
    tmp_path
        Pytest's per-test directory.

    Returns
    -------
    Settings
        With `repo_roots` set.
    """
    (tmp_path / "repos").mkdir()
    return settings.model_copy(update={"repo_roots": [str(tmp_path / "repos")]})


@pytest.fixture
def as_token(client: TestClient) -> Callable[[str], lakana.Client]:
    """Give a function that makes the client of a token.

    Parameters
    ----------
    client
        The test client that every request goes through.

    Returns
    -------
    callable
        The function.
    """
    return lambda token: lakana.Client(url="http://testserver", token=token, http_client=client)


def test_two_tokens_of_one_person_are_told_apart(
    lakana_client: lakana.Client,
    client: TestClient,
    tmp_path: Path,
    as_token: Callable[[str], lakana.Client],
) -> None:
    """In what the server writes at once and in what the worker writes later."""
    sha = make_project(lakana_client, tmp_path, "dev")
    issued = {name: lakana_client.tokens.issue("admin", name) for name in ("agent", "laptop")}
    for number, token in enumerate(issued.values()):
        person = as_token(token.token)
        person.queries.submit("dev", f"SELECT {number} AS n")
        person.deploys.create("dev", "analytics", ref=sha)
        work(client, tmp_path)
        run = person.runs.start("dev", "analytics")
        person.runs.cancel("dev", run.id)
        person.deploys.create("dev", "analytics", kind="dry_run", ref=sha)
        work(client, tmp_path)
        with Session(client.app.state.engine) as session:
            session.execute(text("UPDATE runs SET status = 'CANCELLED'"))
            session.commit()

    done = {
        "QUERY_COMPLETED",
        "DEPLOYED",
        "DEPLOY_DRY_RUN",
        "RUN_STARTED",
        "RUN_CANCEL_REQUESTED",
        "AUTHENTICATION_SUCCEEDED",
    }
    for number, token in enumerate(issued.values()):
        events = list(lakana_client.audit_events.iter(token_key_id=token.key_id))
        assert {event.token_key_id for event in events} == {token.key_id}
        assert {event.event_type for event in events} == done
        assert len(events) == len(done)
        query = next(event for event in events if event.event_type == "QUERY_COMPLETED")
        assert query.detail["sql_text"] == f"SELECT {number} AS n"
    everything = client.get(
        "/api/v1/audit-events?limit=1000", headers={"Authorization": f"Bearer {_ADMIN}"}
    ).text
    for token in issued.values():
        assert token.token.split("_", 3)[3] not in everything  # the secret may hold a "_" itself


def test_a_task_token_and_a_browser_session_have_no_token_of_their_own(
    ui_client: TestClient, as_token: Callable[[str], lakana.Client], tmp_path: Path
) -> None:
    """Both still work; the event of the task token's minting names the token behind it."""
    admin = lakana.Client(url=PUBLIC, token=_ADMIN, http_client=ui_client)
    make_project(admin, tmp_path, "dev")
    minted = admin.task_tokens.mint(
        "dev", principal="admin", asset_scope=["bronze.*"], ttl_seconds=600
    )
    task = lakana.Client(url=PUBLIC, token=minted.token, http_client=ui_client)
    task.queries.submit("dev", "SELECT 1 AS by_task")
    name, value, csrf = signed_in(ui_client, "admin")
    sent = ui_client.post(
        "/api/v1/environments/dev/queries",
        json={"sql": "SELECT 1 AS by_browser"},
        headers=session_headers(name, value, csrf),
    )
    assert sent.status_code == 202, sent.text
    work(ui_client, tmp_path)

    by_type = {event.event_type: event for event in admin.audit_events.iter()}
    mint = by_type["TASK_TOKEN_MINTED"]
    assert (mint.token_key_id, mint.detail["pat_key_id"]) == ("testkey", "testkey")
    queries = list(admin.audit_events.iter(event_type="QUERY_COMPLETED"))
    assert {q.detail["sql_text"]: q.token_key_id for q in queries} == {
        "SELECT 1 AS by_task": None,
        "SELECT 1 AS by_browser": None,
    }


def _agent(client: lakana.Client, *calls: tuple[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Call tools as an agent does whose server was started with every option, and who gets a yes.

    Parameters
    ----------
    client
        The client of the agent's token.
    *calls
        Each tool with its arguments.

    Returns
    -------
    list of dict
        What each answers; for an error, its text under ``error``.
    """

    async def yes(  # ruff: ignore[unused-async] (the library awaits it)
        context: object, params: object
    ) -> ElicitResult:
        return ElicitResult(action="accept")

    async def run() -> list[Any]:
        server = build_server(client, allow=["dry-runs", "runs", "deploys"], protected=["prod"])
        async with Agent(server, elicitation_callback=yes) as agent:
            return [await agent.call_tool(tool, arguments) for tool, arguments in calls]

    return [
        {"error": one.content[0].text} if one.is_error else one.structured_content
        for one in anyio.run(run)
    ]


def test_what_an_agent_does_stands_under_its_own_token(
    lakana_client: lakana.Client,
    client: TestClient,
    tmp_path: Path,
    as_token: Callable[[str], lakana.Client],
) -> None:
    """A person's agent and the person, each with a token: a query, a deploy, a run each."""
    sha = make_project(lakana_client, tmp_path, "dev")
    mine, its = (lakana_client.tokens.issue("admin", name) for name in ("laptop", "agent"))
    as_token(mine.token).queries.submit("dev", "SELECT 'person' AS who")
    as_token(mine.token).deploys.create("dev", "analytics", ref=sha)
    work(client, tmp_path)

    def carry_out(response: httpx.Response) -> None:
        if response.status_code == 202:
            work(client, tmp_path)

    client.event_hooks = {"request": [], "response": [carry_out]}
    commit = {"environment": "dev", "repository": "analytics", "commit": sha}
    query, dry, deploy, run, refused = _agent(
        as_token(its.token),
        ("run_query", {"environment": "dev", "sql": "SELECT 'agent' AS who"}),
        ("dry_run_deploy", commit),
        ("deploy", commit),
        ("start_run", {"environment": "dev", "repository": "analytics"}),
        ("deploy", {**commit, "environment": "nowhere"}),
    )
    client.event_hooks = {"request": [], "response": []}
    assert (query["rows"], dry["status"]) == ([["agent"]], "succeeded")
    assert run["run"]["commit_sha"] == sha
    assert '"code":"not_found"' in refused["error"]
    assert lakana_client.deploys.get("dev", deploy["id"]).status == "succeeded"

    def seen(token: lakana.types.IssuedToken) -> dict[str, dict[str, Any]]:
        events = lakana_client.audit_events.iter(token_key_id=token.key_id)
        return {event.event_type: event.detail for event in events}

    agent, person = seen(its), seen(mine)
    assert {"QUERY_COMPLETED", "DEPLOYED", "DEPLOY_DRY_RUN", "RUN_STARTED"} <= agent.keys()
    assert {"QUERY_COMPLETED", "DEPLOYED"} == person.keys() - {"AUTHENTICATION_SUCCEEDED"}
    assert "agent" in agent["QUERY_COMPLETED"]["sql_text"]
    assert "person" in person["QUERY_COMPLETED"]["sql_text"]


def test_the_options_add_no_right_to_a_reader(
    lakana_client: lakana.Client,
    client: TestClient,
    tmp_path: Path,
    as_token: Callable[[str], lakana.Client],
) -> None:
    """Every changing tool answers a reader with the refusal the API gives them."""
    sha = make_project(lakana_client, tmp_path, "dev", "prod")
    lakana_client.environments.set_protection("prod", True)
    lakana_client.deploys.create("dev", "analytics", ref=sha)
    work(client, tmp_path)
    run = lakana_client.runs.start("dev", "analytics")
    lakana_client.principals.create("bob", "USER")
    for name in ("dev", "prod"):
        lakana_client.grants.grant(
            principal="bob", role="ANALYST", kind="ENVIRONMENT", environment=name
        )
    bob = as_token(lakana_client.tokens.issue("bob", "agent").token)
    project = {"environment": "dev", "repository": "analytics"}
    commit, one_run = {**project, "commit": sha}, {"environment": "dev", "run_id": run.id}
    answers = _agent(
        bob,
        ("dry_run_deploy", commit),
        ("deploy", commit),
        ("deploy", {**commit, "environment": "prod"}),
        ("rollback", commit),
        ("start_run", project),
        ("cancel_run", one_run),
        ("resume_run", one_run),
    )
    assert all('"status":403' in answer.get("error", "") for answer in answers), answers
    assert lakana_client.runs.get("dev", run.id).cancel_requested is False
    assert len(lakana_client.deploys.list("dev").items) == 1
