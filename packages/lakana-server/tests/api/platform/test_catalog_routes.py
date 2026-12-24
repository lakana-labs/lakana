"""The catalog list: `GET /api/v1/tables` and `GET /api/v1/tables/tree`."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from lakana_core.models import AuditEvent, AuditEventType, Principal, Table
from lakana_core.pagination import encode_sorted_cursor
from tests.api.platform.test_tables_descriptions import _person
from tests.api.platform.test_tables_health import _add_reads, _health, _table
from tests.conftest import AUTH_HEADER
from tests.server_test_helpers import create_environment, create_table, deploy_file, sealed_like

_TABLE = "/api/v1/environments/dev/namespaces/gold/tables/t"


def _activity_viewed(client: TestClient) -> list[AuditEvent]:
    """Read the `ACTIVITY_VIEWED` audit events.

    Parameters
    ----------
    client
        The test client.

    Returns
    -------
    list[AuditEvent]
        The events, oldest first.
    """
    with Session(client.app.state.engine) as session:
        return list(
            session.scalars(
                select(AuditEvent)
                .where(AuditEvent.event_type == AuditEventType.ACTIVITY_VIEWED)
                .order_by(AuditEvent.occurred_at)
            )
        )


def _principal_id(client: TestClient, name: str) -> uuid.UUID:
    """Look up a principal's id.

    Parameters
    ----------
    client
        The test client.
    name
        The principal's name.

    Returns
    -------
    uuid.UUID
        The id.
    """
    with Session(client.app.state.engine) as session:
        return session.scalars(select(Principal.id).where(Principal.name == name)).one()


def test_a_search_text_with_a_hidden_character_is_422(client: TestClient) -> None:
    _table(client, "a")
    for text in ("a%00b", "a%E2%80%8Bb", "%20%20"):
        answer = client.get(f"/api/v1/tables?q={text}", headers=AUTH_HEADER)
        assert answer.status_code == 422, (text, answer.text)


def test_the_list_pages_with_next_cursor_and_capped(client: TestClient) -> None:
    _table(client, "a")
    _table(client, "b")
    body = client.get("/api/v1/tables", params={"limit": 1}, headers=AUTH_HEADER).json()
    assert set(body) == {"items", "next_cursor", "capped"} and len(body["items"]) == 1
    assert {
        "environment",
        "namespace",
        "name",
        "uuid",
        "kind",
        "owner",
        "health_summary",
        "row_count",
        "size_bytes",
        "last_write_at",
        "last_read_at",
        "readers_7d",
        "created_at",
        "match",
        "state",
        "model_kind",
        "defined_by",
        "actions",
    } == set(body["items"][0])
    second = client.get(
        "/api/v1/tables",
        params={"limit": 1, "cursor": body["next_cursor"]},
        headers=AUTH_HEADER,
    ).json()
    assert second["items"][0]["name"] == "b" and second["next_cursor"] is None


@pytest.mark.parametrize(
    ("params", "needle"),
    [
        ({"sort": "colour"}, "name, owner, health, rows, size, last_write, last_read, created"),
        ({"limit": 1001}, "1000"),
        ({"q": " "}, "between 1 and 200 characters"),
        ({"cursor": "not-a-cursor"}, "The cursor is not valid"),
        ({"environment": "a\x00b"}, "environment"),
        ({"namespace": "a\x00b"}, "namespace"),
        ({"q": "a\x00b"}, "`q`"),
        ({"name": "a\x00b"}, "`name`"),
        ({"name": " "}, "The name to look for must be between 1 and 255 characters"),
    ],
)
def test_a_bad_parameter_is_422_naming_the_next_step(
    client: TestClient, params: dict[str, object], needle: str
) -> None:
    r = client.get("/api/v1/tables", params=params, headers=AUTH_HEADER)
    assert r.status_code == 422 and needle in r.text


def test_a_cursor_of_another_sort_is_422(client: TestClient) -> None:
    _table(client, "a")
    _table(client, "b")
    c = client.get(
        "/api/v1/tables", params={"sort": "rows", "limit": 1}, headers=AUTH_HEADER
    ).json()["next_cursor"]
    r = client.get("/api/v1/tables", params={"sort": "size", "cursor": c}, headers=AUTH_HEADER)
    assert r.status_code == 422 and r.json()["code"] == "cursor_mismatch"


@pytest.mark.parametrize(
    ("sort", "value"), [("health:asc", 2**15), ("rows:desc", 2**63), ("size:desc", -(2**63) - 1)]
)
def test_a_forged_integer_cursor_is_422(client: TestClient, sort: str, value: int) -> None:
    _table(client, "a")
    key, order = sort.split(":")
    forged = encode_sorted_cursor("tables", sort, (value,), uuid.uuid4())
    _table(client, "b")
    asked = {"sort": key, "order": order, "limit": 1}
    issued = client.get("/api/v1/tables", params=asked, headers=AUTH_HEADER).json()["next_cursor"]
    cursor = sealed_like(issued, forged)
    r = client.get(
        "/api/v1/tables",
        params={"sort": key, "order": order, "cursor": cursor},
        headers=AUTH_HEADER,
    )
    assert r.status_code == 422 and r.json()["code"] == "cursor_invalid"


def test_reader_names_stay_with_administrators(client: TestClient) -> None:
    _table(client)
    _person(client, "bob", "READ_TABLE")
    rita = _person(client, "rita", "READ_TABLE")
    _add_reads(client, _principal_id(client, "bob"), 0, 2)
    with Session(client.app.state.engine) as session:
        session.execute(update(Table).values(last_read_at=datetime.now(UTC)))
        session.commit()
    for headers in (rita, AUTH_HEADER):
        for url in ("/api/v1/tables", _TABLE):
            r = client.get(url, headers=headers)
            assert r.status_code == 200 and "bob" not in r.text
    assert client.get(_TABLE, headers=rita).json()["readers_7d"] == 1
    assert client.get(_TABLE, headers=rita).json()["last_read_at"] is not None
    assert _health(client, headers=rita).json()["readers"] is None
    assert [x["principal"] for x in _health(client).json()["readers"]] == ["bob"]


def test_the_owner_is_shown_to_anyone_who_may_read_the_table(client: TestClient) -> None:
    _table(client)
    rita = _person(client, "rita", "READ_TABLE")
    for url in ("/api/v1/tables", _TABLE):
        body = client.get(url, headers=rita).json()
        body = body["items"][0] if url == "/api/v1/tables" else body
        assert body["owner"] == {"name": "admin", "kind": "USER"}


def test_the_last_read_and_its_count_are_not_audited_as_activity_viewed(
    client: TestClient,
) -> None:
    _table(client)
    _person(client, "bob", "READ_TABLE")
    _add_reads(client, _principal_id(client, "bob"), 0, 2)
    client.get("/api/v1/tables", headers=AUTH_HEADER)
    client.get(_TABLE, headers=AUTH_HEADER)
    assert _activity_viewed(client) == []
    _health(client)
    assert [e.detail["view"] for e in _activity_viewed(client)] == ["table_readers"]


NAMESPACE_ACTIONS = ["create_namespace", "create_external_table", "drop"]


def test_the_tree_answers_counts_per_node(client: TestClient) -> None:
    _table(client, "a")
    _table(client, "b")
    tree = client.get("/api/v1/tables/tree", headers=AUTH_HEADER).json()
    assert tree == {
        "count": 2,
        "environments": [
            {
                "name": "dev",
                "count": 2,
                "actions": ["create_namespace"],
                "namespaces": [
                    {"path": "bronze", "count": 0, "actions": NAMESPACE_ACTIONS},
                    {"path": "gold", "count": 2, "actions": NAMESPACE_ACTIONS},
                    {"path": "silver", "count": 0, "actions": NAMESPACE_ACTIONS},
                ],
            }
        ],
    }


def test_the_tree_carries_each_nodes_actions(client: TestClient) -> None:
    _table(client, "a")
    tree = client.get("/api/v1/tables/tree", headers=AUTH_HEADER).json()
    (dev,) = tree["environments"]
    assert dev["actions"] == ["create_namespace"]
    assert {n["path"]: n["actions"] for n in dev["namespaces"]} == {
        path: ["create_namespace", "create_external_table", "drop"]
        for path in ("bronze", "gold", "silver")
    }


def test_a_reader_who_may_change_no_place_gets_no_actions_in_the_tree(client: TestClient) -> None:
    _table(client, "a")
    rita = _person(client, "rita", "READ_TABLE")
    tree = client.get("/api/v1/tables/tree", headers=rita).json()
    (dev,) = tree["environments"]
    assert dev["actions"] == []
    assert dev["namespaces"] == [{"path": "gold", "count": 1, "actions": []}]


def test_an_environment_seen_only_through_a_namespace_grant_offers_nothing_but_its_namespace_does(
    client: TestClient,
) -> None:
    _table(client, "a")
    rita = _person(client, "rita")
    for action in ("READ_TABLE", "DROP_NAMESPACE"):
        granted = client.post(
            "/api/v1/grants",
            headers=AUTH_HEADER,
            json={
                "principal": "rita",
                "action": action,
                "kind": "NAMESPACE",
                "environment": "dev",
                "namespace": "gold",
            },
        )
        assert granted.status_code < 300, granted.text
    tree = client.get("/api/v1/tables/tree", headers=rita).json()
    (dev,) = tree["environments"]
    assert dev["name"] == "dev" and dev["actions"] == []
    assert dev["namespaces"] == [{"path": "gold", "count": 1, "actions": ["drop"]}]


def test_a_missing_environment_is_404_for_an_administrator(client: TestClient) -> None:
    r = client.get("/api/v1/tables", params={"environment": "nope"}, headers=AUTH_HEADER)
    assert r.status_code == 404 and "lakana env list" in r.text


def test_a_grant_added_between_two_requests_is_seen_by_the_second(client: TestClient) -> None:
    _table(client)
    rita = _person(client, "rita")
    assert client.get("/api/v1/tables", headers=rita).json()["items"] == []
    granted = client.post(
        "/api/v1/grants",
        headers=AUTH_HEADER,
        json={
            "principal": "rita",
            "action": "READ_TABLE",
            "kind": "ENVIRONMENT",
            "environment": "dev",
        },
    )
    assert granted.status_code < 300, granted.text
    assert [i["name"] for i in client.get("/api/v1/tables", headers=rita).json()["items"]] == ["t"]
    assert client.get("/api/v1/tables/tree", headers=rita).json()["count"] == 1


def test_the_list_items_say_which_file_owns_each_and_what_the_caller_may_do(
    client: TestClient,
) -> None:
    create_environment(client)
    create_table(client, "dev", "silver", "clean")
    create_table(client, "dev", "silver", "free")
    with Session(client.app.state.engine) as session:
        deploy_file(session, "dev", "silver.clean", "SELECT 1")

    items = {
        i["name"]: i for i in client.get("/api/v1/tables", headers=AUTH_HEADER).json()["items"]
    }

    assert items["clean"]["defined_by"] == {
        "repository": "analytics",
        "path": "assets/silver/clean.sql",
    }
    assert items["clean"]["actions"] == ["drop", "rebuild", "maintain", "set_retention"]
    assert items["free"]["defined_by"] is None
    assert items["free"]["actions"] == ["drop", "maintain", "set_retention"]


def test_name_finds_tables_by_their_own_name_alone(client: TestClient) -> None:
    _table(client, "daily_orders")
    _table(client, "stations")
    found = client.get("/api/v1/tables", params={"name": "ORDERS"}, headers=AUTH_HEADER)
    assert [i["name"] for i in found.json()["items"]] == ["daily_orders"]
    # `gold` is the namespace of both, never a table's name
    nothing = client.get("/api/v1/tables", params={"name": "gold"}, headers=AUTH_HEADER)
    assert nothing.json()["items"] == []


def test_name_gives_no_hint_of_a_table_the_caller_may_not_read(client: TestClient) -> None:
    _table(client, "daily_orders")
    rita = _person(client, "rita")
    r = client.get("/api/v1/tables", params={"name": "daily_orders"}, headers=rita)
    assert r.status_code == 200 and r.json() == {"items": [], "next_cursor": None, "capped": False}


def _tag(client: TestClient, name: str, **keys: object) -> None:
    """Set the language columns of a table.

    Parameters
    ----------
    client
        The test client.
    name
        The table's name.
    **keys
        `text_language` and `text_languages`.
    """
    with Session(client.app.state.engine) as session:
        session.execute(update(Table).where(Table.name == name).values(**keys))
        session.commit()


def test_the_languages_route_answers_the_readers_languages(client: TestClient) -> None:
    _table(client, "a")
    _table(client, "b")
    _tag(client, "a", text_language="en", text_languages=["fr", "de"])
    rita = _person(client, "rita", "READ_TABLE")
    assert client.get("/api/v1/tables/languages", headers=AUTH_HEADER).json() == {
        "main_language": "en",
        "items": ["de", "en", "fr"],
        "next_cursor": None,
    }
    assert client.get("/api/v1/tables/languages", headers=rita).json() == {
        "main_language": "en",
        "items": ["de", "en", "fr"],
        "next_cursor": None,
    }
    nobody = _person(client, "nobody")
    assert client.get("/api/v1/tables/languages", headers=nobody).json() == {
        "main_language": "en",
        "items": ["en"],
        "next_cursor": None,
    }


def test_the_languages_route_writes_no_audit_event(client: TestClient) -> None:
    _table(client, "a")

    def events() -> int:
        with Session(client.app.state.engine) as session:
            return len(list(session.scalars(select(AuditEvent))))

    before = events()
    assert client.get("/api/v1/tables/languages", headers=AUTH_HEADER).status_code == 200
    assert events() == before


def test_an_unknown_environment_is_404(client: TestClient) -> None:
    r = client.get("/api/v1/tables/languages", params={"environment": "nope"}, headers=AUTH_HEADER)
    assert r.status_code == 404 and "lakana env list" in r.text
