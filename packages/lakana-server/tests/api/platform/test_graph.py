"""The metadata graph routes: shape, refusals, and what each reader may see (#374)."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from lakana_core.auth import AllowAllAuthorization
from lakana_core.catalog.descriptions import sync_project_descriptions
from lakana_core.catalog.graph_model import NO_NODE, ImpactReasonCode
from lakana_core.catalog.graph_service import GraphService
from lakana_core.connections.kinds import ConnectionKind
from lakana_core.models import (
    Connection,
    Environment,
    EnvironmentDeployment,
    JobVersion,
    Principal,
    Repository,
    RepositoryKind,
    Table,
    TableColumn,
)
from lakana_server.deps import get_graph_service
from tests.conftest import AUTH_HEADER
from tests.server_test_helpers import create_environment

_GRAPH = "/api/v1/environments/dev/graph"


def _table(client: TestClient, namespace: str, name: str, *columns: str) -> None:
    """Create `<namespace>.<name>` with long columns.

    Parameters
    ----------
    client
        The test client.
    namespace
        Its namespace.
    name
        Its name.
    *columns
        Its column names.
    """
    created = client.post(
        f"/api/v1/environments/dev/namespaces/{namespace}/tables",
        headers=AUTH_HEADER,
        json={
            "name": name,
            "schema": [{"name": c, "type": "long", "nullable": True} for c in columns],
        },
    )
    assert created.status_code == 201, created.text


def _entry(table: str, reads: list[str], model: dict[str, Any] | None = None) -> dict[str, Any]:
    """Build a SQL asset's manifest entry.

    Parameters
    ----------
    table
        Its table.
    reads
        What it reads.
    model
        Its model, if any.

    Returns
    -------
    dict
        The entry.
    """
    entry: dict[str, Any] = {
        "table": table,
        "kind": "sql",
        "references": reads,
        "key": ["store_id"],
    }
    if model is not None:
        entry["model"] = model
    return entry


def _deploy(session: Session, env_id: uuid.UUID, name: str, manifest: dict[str, Any]) -> None:
    """Make `manifest` the current project version of a new repository `name`.

    Parameters
    ----------
    session
        Database session; committed.
    env_id
        The environment.
    name
        The repository's name.
    manifest
        Its manifest.
    """
    repo = Repository(
        id=uuid.uuid4(), name=name, kind=RepositoryKind.HTTPS, url=f"https://h/{name}"
    )
    session.add(repo)
    session.flush()
    version = JobVersion(
        id=uuid.uuid4(),
        repository_id=repo.id,
        environment_id=env_id,
        commit_sha=uuid.uuid4().hex + "00000000",
        manifest_json=manifest,
        code_uri="u",
        code_sha256="0" * 64,
    )
    session.add(version)
    session.flush()
    session.add(
        EnvironmentDeployment(
            environment_id=env_id, repository_id=repo.id, current_job_version_id=version.id
        )
    )
    sync_project_descriptions(session, env_id, manifest)
    session.commit()


def _star(client: TestClient) -> None:
    """Create `dev`, the four tables, both repositories and a row filter.

    Parameters
    ----------
    client
        The test client.
    """
    create_environment(client)
    _table(client, "bronze", "stores_raw", "store_id")
    _table(client, "gold", "dim_store", "store_id")
    _table(client, "gold", "fact_sales", "store_id", "amount")
    reference = {"column": "store_id", "target": "gold.dim_store", "target_column": "store_id"}
    fact_model = {
        "kind": "fact",
        "grain": "g",
        "key_none": False,
        "checks": {},
        "references": [reference],
    }
    check = {
        "name": "gold.fact_sales/ref_store_id",
        "table": "gold.fact_sales",
        "check": "ref_store_id",
        "path": "p",
        "on_failure": "block",
        "description": None,
        "sql": "SELECT 1",
        "references": [],
        "generated": {
            "family": "references",
            "columns": ["store_id"],
            "target": "gold.dim_store",
            "target_column": "store_id",
        },
    }
    with Session(client.app.state.engine) as session:
        env_id = session.scalars(select(Environment.id).where(Environment.name == "dev")).one()
        _deploy(
            session,
            env_id,
            "stores",
            {"version": 13, "assets": [_entry("gold.dim_store", ["bronze.stores_raw"])]},
        )
        _deploy(
            session,
            env_id,
            "sales",
            {
                "version": 13,
                "assets": [_entry("gold.fact_sales", ["gold.dim_store"], fact_model)],
                "checks": [check],
                "jobs": {"nightly": {"select": ["gold.*"]}},
            },
        )
    client.post("/api/v1/principals", headers=AUTH_HEADER, json={"name": "alice", "type": "USER"})
    made = client.post(
        "/api/v1/row-filters",
        headers=AUTH_HEADER,
        json={
            "principal": "alice",
            "environment": "dev",
            "namespace": "gold",
            "table": "fact_sales",
            "expression": "store_id > 0",
        },
    )
    assert made.status_code == 201, made.text


def _user(client: TestClient, name: str, *grants: dict[str, str]) -> dict[str, str]:
    """Create a user (unless it exists) with the given grants, and return its headers.

    Parameters
    ----------
    client
        The test client.
    name
        The principal's name.
    *grants
        Grant bodies without `principal`.

    Returns
    -------
    dict
        The `Authorization` header.
    """
    client.post("/api/v1/principals", headers=AUTH_HEADER, json={"name": name, "type": "USER"})
    for grant in grants:
        granted = client.post(
            "/api/v1/grants", headers=AUTH_HEADER, json={"principal": name, **grant}
        )
        assert granted.status_code < 300, granted.text
    issued = client.post(
        f"/api/v1/principals/{name}/tokens", headers=AUTH_HEADER, json={"name": name}
    )
    return {"Authorization": f"Bearer {issued.json()['token']}"}


def _alice(client: TestClient) -> dict[str, str]:
    """Give `alice` `READ_ENVIRONMENT` and `VIEWER` on `gold.fact_sales` only.

    Parameters
    ----------
    client
        The test client.

    Returns
    -------
    dict
        Her headers.
    """
    return _user(
        client,
        "alice",
        {"action": "READ_ENVIRONMENT", "kind": "ENVIRONMENT", "environment": "dev"},
        {
            "role": "VIEWER",
            "kind": "TABLE",
            "environment": "dev",
            "namespace": "gold",
            "table": "fact_sales",
        },
    )


def test_lineage_and_neighbours_have_the_documented_shape(client: TestClient) -> None:
    _star(client)
    answer = client.get(f"{_GRAPH}/lineage", headers=AUTH_HEADER, params={"node": "gold.dim_store"})
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert set(body) == {"nodes", "edges", "next_cursor"}
    assert {(n["kind"], n["name"], n["distance"]) for n in body["nodes"]} == {
        ("table", "gold.dim_store", 0),
        ("asset", "gold.dim_store", 1),
        ("table", "bronze.stores_raw", 1),
        ("asset", "gold.fact_sales", 1),
        ("table", "gold.fact_sales", 1),
        ("job", "sales/nightly", 1),
    }
    root = body["nodes"][0]
    assert root["id"].startswith("table:") and root["repository"] == "stores"
    assert set(root) >= {
        "id",
        "kind",
        "name",
        "distance",
        "table_type",
        "model_kind",
        "grain",
        "key",
        "owner",
        "label",
    }
    assert {e["kind"] for e in body["edges"]} == {"builds", "reads", "runs"}
    near = client.get(
        f"{_GRAPH}/neighbours",
        headers=AUTH_HEADER,
        params={"node": "gold.fact_sales", "kinds": ["checks", "filters"]},
    ).json()
    assert {(n["kind"], n["name"]) for n in near["nodes"]} == {
        ("table", "gold.fact_sales"),
        ("check", "gold.fact_sales/ref_store_id"),
        ("row_filter", "row filter on gold.fact_sales"),
    }


def test_a_viewer_of_one_table_sees_what_she_may_and_nothing_counts_the_rest(
    client: TestClient,
) -> None:
    _star(client)
    alice = _alice(client)
    body = client.get(f"{_GRAPH}/lineage", headers=alice, params={"node": "gold.fact_sales"}).json()
    assert {(n["kind"], n["name"]) for n in body["nodes"]} == {
        ("table", "gold.fact_sales"),
        ("asset", "gold.fact_sales"),
        ("job", "sales/nightly"),
    }
    assert set(body) == {"nodes", "edges", "next_cursor"}
    near = client.get(
        f"{_GRAPH}/neighbours", headers=alice, params={"node": "gold.fact_sales"}
    ).json()
    kinds = {n["kind"] for n in near["nodes"]}
    assert (
        "row_filter" not in kinds and "check" not in kinds
    )  # no MANAGE_POLICY; the check's target is hidden
    hidden = client.get(f"{_GRAPH}/lineage", headers=alice, params={"node": "gold.dim_store"})
    missing = client.get(f"{_GRAPH}/lineage", headers=alice, params={"node": "gold.nope"})
    assert hidden.status_code == missing.status_code == 404
    assert hidden.json()["detail"] == NO_NODE.format(node="gold.dim_store", env="dev")
    assert missing.json()["detail"] == NO_NODE.format(node="gold.nope", env="dev")


def test_an_outsider_gets_the_same_404_for_any_start_or_environment(client: TestClient) -> None:
    _star(client)
    outsider = _user(client, "mallory")
    for env, node in (
        ("dev", "gold.fact_sales"),
        ("dev", "gold.nope"),
        ("prod", "gold.fact_sales"),
    ):
        answer = client.get(
            f"/api/v1/environments/{env}/graph/neighbours", headers=outsider, params={"node": node}
        )
        assert answer.status_code == 404
        assert answer.json()["detail"].startswith(
            f"There is no node `{node}` in environment `{env}` that you may see."
        )
    admin = client.get(
        "/api/v1/environments/prod/graph/neighbours", headers=AUTH_HEADER, params={"node": "gold.x"}
    )
    assert (
        admin.json()["detail"]
        == "Environment 'prod' does not exist. List them with 'lakana env list'."
    )


def test_bad_parameters_are_422_with_the_next_step(client: TestClient) -> None:
    _star(client)
    cases = [
        ("lineage", {"node": "gold.\x00x"}, "is not a node id. Give a table's dotted name"),
        ("lineage", {"node": "x" * 3000}, "is not a node id."),
        (
            "lineage",
            {"node": "gold.dim_store", "depth": 0},
            "depth must be between 1 and 10; got 0.",
        ),
        (
            "lineage",
            {"node": "gold.dim_store", "limit": 501},
            "limit: Input should be less than or equal to 500",
        ),
        ("neighbours", {"node": "gold.dim_store", "kinds": "nope"}, "`nope` is not an edge kind."),
        ("lineage", {"node": "term:x"}, "Lineage starts at a table, a column or an asset"),
    ]
    for route, params, text in cases:
        answer = client.get(f"{_GRAPH}/{route}", headers=AUTH_HEADER, params=params)
        assert answer.status_code == 422, (route, params, answer.text)
        assert text in answer.json()["detail"]
    foreign = "eyJrIjogInRlcm1zIiwgIm4iOiAieCJ9"  # {"k": "terms", "n": "x"}
    answer = client.get(
        f"{_GRAPH}/neighbours",
        headers=AUTH_HEADER,
        params={"node": "gold.dim_store", "cursor": foreign},
    )
    assert answer.status_code == 422 and "came from the `terms` list" in answer.json()["detail"]


@pytest.mark.parametrize("direction", ["sideways", "up", "down"])
def test_a_direction_the_lineage_does_not_have_is_422_and_names_the_three(
    client: TestClient, direction: str
) -> None:
    """`up` and `down` were the spelling before 0.26; nothing guesses what an old caller meant."""
    answer = client.get(
        f"{_GRAPH}/lineage",
        headers=AUTH_HEADER,
        params={"node": "gold.dim_store", "direction": direction},
    )
    assert answer.status_code == 422
    assert "'upstream', 'downstream' or 'both'" in answer.text


def test_a_walk_past_its_time_is_503_with_retry_after(client: TestClient) -> None:
    _star(client)
    ticks = iter([0.0, 100.0, 200.0, 300.0])

    def slow() -> Iterator[GraphService]:
        """Build a service whose clock runs out at once, and close its session after the request.

        Yields
        ------
        GraphService
            The service.
        """
        session = Session(client.app.state.engine)
        try:
            yield GraphService(session, AllowAllAuthorization(), clock=lambda: next(ticks))
        finally:
            session.close()

    client.app.dependency_overrides[get_graph_service] = slow
    try:
        answer = client.get(
            f"{_GRAPH}/neighbours", headers=AUTH_HEADER, params={"node": "gold.dim_store"}
        )
    finally:
        client.app.dependency_overrides.pop(get_graph_service)
    assert answer.status_code == 503 and answer.headers["Retry-After"] == "5"
    assert answer.json()["detail"].startswith(
        "The graph walk took longer than 10 s and was stopped."
    )


def test_the_next_cursor_after_a_long_column_name_is_accepted(client: TestClient) -> None:
    _star(client)
    long_name = "a" * 300
    _table(client, "gold", "wide", "b")
    # Longer than the REST API takes for a new column; an older or engine-written schema has it.
    with Session(client.app.state.engine) as session:
        wide = session.scalars(select(Table.id).where(Table.name == "wide")).one()
        session.add(
            TableColumn(id=uuid.uuid4(), table_id=wide, name=long_name, type="long", position=1)
        )
        session.commit()
    first = client.get(
        f"{_GRAPH}/neighbours", headers=AUTH_HEADER, params={"node": "gold.wide", "limit": 2}
    )
    assert first.status_code == 200, first.text
    assert first.json()["nodes"][-1]["name"] == f"gold.wide.{long_name}"
    cursor = first.json()["next_cursor"]
    assert len(cursor) > 512
    second = client.get(
        f"{_GRAPH}/neighbours",
        headers=AUTH_HEADER,
        params={"node": "gold.wide", "limit": 2, "cursor": cursor},
    )
    assert second.status_code == 200, second.text
    assert [n["name"] for n in second.json()["nodes"]] == ["gold.wide.b"]


def test_impact_has_the_documented_shape_and_follows_the_readers_grants(client: TestClient) -> None:
    _star(client)
    answer = client.get(f"{_GRAPH}/impact", headers=AUTH_HEADER, params={"node": "gold.dim_store"})
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert set(body) == {"nodes", "edges", "next_cursor"}
    listed = {(n["kind"], n["name"], n["reason"], n["may_use"]) for n in body["nodes"]}
    assert {
        (
            "reference",
            "gold.fact_sales.store_id → gold.dim_store.store_id",
            "references gold.dim_store.store_id",
            False,
        ),
        (
            "check",
            "gold.fact_sales/ref_store_id",
            "checks the reference gold.fact_sales.store_id",
            False,
        ),
        (
            "job",
            "sales/nightly",
            "runs gold.fact_sales",
            False,
        ),  # a whole table: downstream is certain
    } <= listed
    alice = _alice(client)
    hidden = client.get(f"{_GRAPH}/impact", headers=alice, params={"node": "gold.dim_store"})
    assert hidden.status_code == 404
    assert hidden.json()["detail"] == NO_NODE.format(node="gold.dim_store", env="dev")
    mine = client.get(f"{_GRAPH}/impact", headers=alice, params={"node": "gold.fact_sales"}).json()
    kinds = {n["kind"] for n in mine["nodes"]}
    assert "row_filter" not in kinds and "check" not in kinds and "reference" not in kinds
    assert not [n for n in mine["nodes"] if "dim_store" in (n["reason"] or "")]
    key = client.get(
        f"{_GRAPH}/impact", headers=AUTH_HEADER, params={"node": "gold.dim_store", "is_key": "true"}
    )
    assert key.status_code == 422 and "declares no key" in key.json()["detail"]


def test_impact_nodes_carry_a_reason_code_names_and_their_table(client: TestClient) -> None:
    _star(client)
    codes = {code.value for code in ImpactReasonCode}
    body = client.get(
        f"{_GRAPH}/impact", headers=AUTH_HEADER, params={"node": "gold.fact_sales"}
    ).json()
    reasoned = [n for n in body["nodes"] if n["reason"] is not None]
    assert reasoned
    assert all(n["reason_code"] in codes for n in reasoned)
    assert all(isinstance(n["reason_names"], str) for n in reasoned)
    check = next(n for n in body["nodes"] if n["kind"] == "check")
    assert check["table"] == "gold.fact_sales"
    assert {"table", "column"} <= set(check)
    lineage = client.get(
        f"{_GRAPH}/lineage", headers=AUTH_HEADER, params={"node": "gold.fact_sales"}
    ).json()
    assert all(n["reason_code"] is None for n in lineage["nodes"])


def test_join_path_has_the_documented_shape_and_hides_what_the_reader_may_not_see(
    client: TestClient,
) -> None:
    _star(client)
    pair = {"from": "gold.fact_sales", "to": "gold.dim_store"}
    answer = client.get(f"{_GRAPH}/join-path", headers=AUTH_HEADER, params=pair)
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert set(body) == {"paths", "reason", "more_paths"}
    (step,) = body["paths"][0]["steps"]
    assert (step["from_name"], step["to_name"], step["direction"], step["fans_out"]) == (
        "gold.fact_sales",
        "gold.dim_store",
        "many_to_one",
        False,
    )
    assert step["from_columns"] == ["store_id"] and step["reference"].startswith("reference:")
    assert (step["from_model_kind"], step["from_grain"]) == ("fact", "g")
    none = client.get(
        f"{_GRAPH}/join-path",
        headers=AUTH_HEADER,
        params={"from": "bronze.stores_raw", "to": "gold.dim_store"},
    ).json()
    assert none["paths"] == [] and none["reason"].startswith("No declared path")
    same = client.get(
        f"{_GRAPH}/join-path",
        headers=AUTH_HEADER,
        params={"from": "gold.dim_store", "to": "gold.dim_store"},
    )
    assert same.status_code == 422 and "same table" in same.json()["detail"]
    alice = _alice(client)
    hidden = client.get(f"{_GRAPH}/join-path", headers=alice, params=pair)
    assert hidden.status_code == 404
    assert hidden.json()["detail"] == NO_NODE.format(node="gold.dim_store", env="dev")


def test_table_out_uuid_is_the_graph_table_id(client: TestClient) -> None:
    create_environment(client)
    _table(client, "gold", "dim_store", "store_id")
    table = client.get(
        "/api/v1/environments/dev/namespaces/gold/tables/dim_store", headers=AUTH_HEADER
    )
    assert table.status_code == 200, table.text
    node = f"table:{table.json()['uuid']}"
    answer = client.get(f"{_GRAPH}/lineage", headers=AUTH_HEADER, params={"node": node})
    assert answer.status_code == 200, answer.text
    assert answer.json()["nodes"][0]["id"] == node


def _ingest(client: TestClient) -> None:
    """Deploy `ingest`: a Python asset building `bronze.stores_raw` through `pg-sales`.

    Parameters
    ----------
    client
        The test client; `_star` has run.
    """
    entry = {"table": "bronze.stores_raw", "kind": "python", "connections": ["pg-sales"]}
    with Session(client.app.state.engine) as session:
        env_id = session.scalars(select(Environment.id).where(Environment.name == "dev")).one()
        session.add(
            Connection(
                id=uuid.uuid4(),
                environment_id=env_id,
                name="pg-sales",
                kind=ConnectionKind.POSTGRESQL,
                address={"host": "db.example.com", "port": 5432, "database": "sales"},
                settings={"user": "reader", "tls": "verify-full"},
                created_by=session.scalars(select(Principal.id)).first(),
            )
        )
        _deploy(session, env_id, "ingest", {"version": 13, "assets": [entry]})


def test_a_connection_node_is_a_valid_start_through_the_route(client: TestClient) -> None:
    _star(client)
    _ingest(client)
    near = client.get(
        f"{_GRAPH}/neighbours", headers=AUTH_HEADER, params={"node": "connection:pg-sales"}
    )
    assert near.status_code == 200, near.text
    root = near.json()["nodes"][0]
    assert (root["id"], root["kind"], root["name"], root.get("connection_kind")) == (
        "connection:pg-sales",
        "connection",
        "pg-sales",
        "postgresql",
    )
    assert near.json()["edges"] == [
        {"kind": "uses", "source": "asset:ingest/bronze.stores_raw", "target": root["id"]}
    ]
    up = client.get(
        f"{_GRAPH}/lineage",
        headers=AUTH_HEADER,
        params={"node": "gold.dim_store", "direction": "upstream", "depth": 2},
    ).json()
    assert ("connection", "pg-sales", 2, "postgresql") in {
        (n["kind"], n["name"], n["distance"], n.get("connection_kind")) for n in up["nodes"]
    }
    only = client.get(
        f"{_GRAPH}/neighbours",
        headers=AUTH_HEADER,
        params={"node": "asset:ingest/bronze.stores_raw", "kinds": ["uses"]},
    ).json()
    assert [n["id"] for n in only["nodes"]] == [
        "asset:ingest/bronze.stores_raw",
        "connection:pg-sales",
    ]


def test_a_task_token_cannot_tell_a_declared_connection_from_an_undeclared_one(
    client: TestClient,
) -> None:
    _star(client)
    _ingest(client)
    minted = client.post(
        "/api/v1/task-tokens",
        headers=AUTH_HEADER,
        json={
            "principal": "admin",
            "environment": "dev",
            "asset_scope": ["bronze.stores_raw"],
            "ttl_seconds": 300,
        },
    )
    assert minted.status_code == 201, minted.text
    task = {"Authorization": f"Bearer {minted.json()['token']}"}
    declared, undeclared = (
        client.get(f"{_GRAPH}/neighbours", headers=task, params={"node": f"connection:{name}"})
        for name in ("pg-sales", "nobody-declared")
    )
    assert declared.status_code == undeclared.status_code == 404
    # The answer echoes the name that was asked for; with that one substitution the bodies are
    # byte for byte equal, so nothing tells a declared connection from an undeclared one.
    assert declared.content.replace(b"pg-sales", b"NAME") == undeclared.content.replace(
        b"nobody-declared", b"NAME"
    )


@pytest.mark.parametrize("value", ["true", "false"])
def test_impact_refuses_the_old_name_of_is_key(client: TestClient, value: str) -> None:
    """Ignored, `key=true` would get the impact of the whole table for the impact of its key."""
    _star(client)
    asked = {"node": "gold.dim_store", "key": value}
    answer = client.get(f"{_GRAPH}/impact", headers=AUTH_HEADER, params=asked)
    assert answer.status_code == 422
    assert answer.json() == {
        "detail": "The parameter `key` is now `is_key`; send that instead.",
        "code": "invalid",
        "field": "key",
    }
    assert client.get(f"{_GRAPH}/impact", params=asked).status_code == 401
