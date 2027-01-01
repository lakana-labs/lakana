"""What every list has in common: its page, its `limit`, and a cursor only its own list takes."""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from httpx import Response
from sqlalchemy import event, select, update
from sqlalchemy.orm import Session

from lakana_core.catalog.service import CatalogService
from lakana_core.models import Environment, Namespace, Table
from lakana_server.api.platform.listing import Paging, get_paging
from lakana_server.app import ROUTERS
from tests.conftest import AUTH_HEADER
from tests.server_test_helpers import create_environment, create_table, person, upload_artifact

_PLACES = {
    "env": "dev",
    "environment_name": "dev",
    "path": "silver",
    "name": "orders",
    "job": "nightly",
    "task": "silver.orders",
    "run_id": "00000000-0000-0000-0000-000000000001",
    "pointer": "live",
    "test": "00000000-0000-0000-0000-000000000001",
}
"""What the tests put in a path. Most of it does not exist: `limit` is read before the object."""

_BROWSER_ONLY = {
    "/api/v1/invites",
    "/api/v1/principals/{name}/passkeys",
    "/api/v1/recovery-links",
    "/api/v1/sign-in/notices",
}
"""Lists that answer 409 before they read a parameter while the web interface is off; the tests ask
for them with it on."""

_QUERY = {"search": {"q": "orders"}, "kinds": {"q": "orders"}}
"""The parameters a list needs, by the last part of its route."""


_TURNS = 3
"""In how many turns the tests below go through all lists."""


def _list_routes() -> list[str]:
    """List the path of every `GET` route that takes the shared `limit` and `cursor`.

    Returns
    -------
    list of str
        The routes, sorted.
    """
    return sorted(
        route.path
        for router in ROUTERS
        for route in router.routes
        if isinstance(route, APIRoute)
        and "GET" in (route.methods or ())
        and any(d.call is get_paging for d in route.dependant.dependencies)
    )


def _url(route: str) -> str:
    """Fill in a route's path.

    Parameters
    ----------
    route
        The route's template.

    Returns
    -------
    str
        The path.
    """
    named = {**_PLACES}
    if route.startswith("/api/v1/principals/"):
        named["name"] = "admin"
    return route.format(**named)


@pytest.fixture
def lake(client: TestClient) -> TestClient:
    """Give `dev` three tables in `silver`.

    Parameters
    ----------
    client
        The test client.

    Returns
    -------
    TestClient
        The client.
    """
    create_environment(client)
    for name in ("customers", "orders", "payments"):
        create_table(client, "dev", "silver", name)
    return client


def _check_page(
    client: TestClient,
    route: str,
    headers: Mapping[str, str],
    foreign: str,
    page: Response | None = None,
) -> None:
    """Check a list's shape, and that it refuses a cursor that is not its own.

    Parameters
    ----------
    client
        The test client.
    route
        The list's route; its object exists.
    headers
        Who asks.
    foreign
        A cursor of the tables list.
    page
        The list's first page, if it has been asked for already.
    """
    params = _QUERY.get(route.rsplit("/", 1)[-1], {})
    if page is None:
        page = client.get(_url(route), headers=headers, params=params)
    assert page.status_code == 200, (route, page.text)
    body = page.json()
    assert isinstance(body["items"], list), route
    assert body["next_cursor"] is None or isinstance(body["next_cursor"], str), route
    for cursor, code in (("nonsense", "cursor_invalid"), (foreign, "cursor_mismatch")):
        if route == "/api/v1/tables" and code == "cursor_mismatch":
            continue
        refused = client.get(_url(route), headers=headers, params={**params, "cursor": cursor})
        assert (refused.status_code, refused.json().get("code")) == (422, code), route


def _check_bounds(client: TestClient, route: str, headers: Mapping[str, str]) -> None:
    """Check that a list takes a `limit` of 1 to 1,000 and no other.

    Parameters
    ----------
    client
        The test client.
    route
        The list's route.
    headers
        Who asks.
    """
    params = _QUERY.get(route.rsplit("/", 1)[-1], {})
    for limit in (0, 1001):
        answer = client.get(_url(route), headers=headers, params={**params, "limit": limit})
        assert answer.status_code == 422, (route, answer.text)
        assert [p["field"] for p in answer.json()["problems"]] == ["limit"], route


def test_the_routes_of_every_list_are_found() -> None:
    """The tests below take the lists in turns, so that none of them grows with every new list."""
    routes = _list_routes()
    assert len(routes) > 60 and set(routes) > _BROWSER_ONLY


@pytest.mark.parametrize("turn", range(_TURNS))
def test_every_list_bounds_its_limit(client: TestClient, turn: int) -> None:
    """One route per list, checked before anything is looked up: 1 to 1,000, else 422."""
    for route in _list_routes()[turn::_TURNS]:
        if route not in _BROWSER_ONLY:
            _check_bounds(client, route, AUTH_HEADER)


@pytest.mark.parametrize("turn", range(_TURNS))
def test_every_list_answers_a_page_and_refuses_a_foreign_cursor(
    lake: TestClient, turn: int
) -> None:
    """Of the lists whose object exists here: the shape, and 422 for a cursor not their own."""
    foreign = lake.get("/api/v1/tables", headers=AUTH_HEADER, params={"limit": 1}).json()
    upload_artifact(lake, "dev", "silver.report", {"a.txt": b"a"}, is_directory=False)
    checked = 0
    for route in _list_routes()[turn::_TURNS]:
        if "/models/{name}/" in route or route in _BROWSER_ONLY:
            continue  # `test_models.py` and the test below have what these lists need.
        if "/artifacts/{name}/" in route:
            route = route.replace("{name}", "report")
        params = _QUERY.get(route.rsplit("/", 1)[-1], {})
        page = lake.get(_url(route), headers=AUTH_HEADER, params=params)
        if page.status_code in (404, 409):
            continue
        checked += 1
        _check_page(lake, route, AUTH_HEADER, foreign["next_cursor"], page)
    assert checked > 45 // _TURNS


def test_the_lists_of_the_web_interface_follow_the_same_rules(browser_client: TestClient) -> None:
    """Invites, recovery links, sign-in notices and passkeys, which only a browser's setup has."""
    create_environment(browser_client)
    for name in ("customers", "orders"):
        create_table(browser_client, "dev", "silver", name)
    tables = browser_client.get("/api/v1/tables", headers=AUTH_HEADER, params={"limit": 1}).json()
    for route in sorted(_BROWSER_ONLY):
        _check_bounds(browser_client, route, AUTH_HEADER)
        _check_page(browser_client, route, AUTH_HEADER, tables["next_cursor"])


@pytest.mark.parametrize(
    ("url", "changed"),
    [
        ("/api/v1/tables", {"q": "o"}),
        ("/api/v1/tables", {"sort": "created"}),
        ("/api/v1/tables", {"order": "desc"}),
        ("/api/v1/environments/dev/namespaces", {"depth": "1"}),
        ("/api/v1/environments/dev/namespaces/silver/tables", {"model_kind": "fact"}),
    ],
)
def test_a_cursor_with_another_question_is_refused(
    lake: TestClient, url: str, changed: dict[str, str]
) -> None:
    """Another filter or sort is 422 `cursor_mismatch`; another `limit` goes on with the list."""
    cursor = lake.get(url, headers=AUTH_HEADER, params={"limit": 1}).json()["next_cursor"]
    refused = lake.get(url, headers=AUTH_HEADER, params={"cursor": cursor, **changed})
    assert (refused.status_code, refused.json()["code"]) == (422, "cursor_mismatch")
    assert "`limit` may change" in refused.json()["detail"]
    rest = lake.get(url, headers=AUTH_HEADER, params={"cursor": cursor, "limit": 1000})
    assert rest.status_code == 200 and rest.json()["next_cursor"] is None


def test_a_cursor_of_another_person_or_environment_is_refused(lake: TestClient) -> None:
    """The cursor names who asked and the path, so it is no way into someone else's list."""
    url = "/api/v1/environments/dev/namespaces/silver/tables"
    cursor = lake.get(url, headers=AUTH_HEADER, params={"limit": 1}).json()["next_cursor"]
    reader = person(lake, "rita", "VIEWER")
    create_environment(lake, "prod")
    for other, headers in ((url, reader), (url.replace("dev", "prod"), AUTH_HEADER)):
        refused = lake.get(other, headers=headers, params={"cursor": cursor})
        assert (refused.status_code, refused.json()["code"]) == (422, "cursor_mismatch")


@pytest.mark.parametrize(
    "url", ["/api/v1/tables", "/api/v1/environments/dev/namespaces/silver/tables"]
)
def test_rows_added_or_dropped_between_pages_neither_repeat_nor_hide_a_row(
    lake: TestClient, url: str
) -> None:
    """A page starts after the last row seen, not at a count, though that very row is gone."""
    first = lake.get(url, headers=AUTH_HEADER, params={"limit": 1}).json()
    assert [t["name"] for t in first["items"]] == ["customers"]
    gone = lake.delete(
        "/api/v1/environments/dev/namespaces/silver/tables/customers", headers=AUTH_HEADER
    )
    assert gone.status_code == 204, gone.text
    create_table(lake, "dev", "silver", "accounts")
    create_table(lake, "dev", "silver", "parts")
    rest = lake.get(
        url, headers=AUTH_HEADER, params={"limit": 10, "cursor": first["next_cursor"]}
    ).json()
    assert [t["name"] for t in rest["items"]] == ["orders", "parts", "payments"]


def test_listing_a_page_of_tables_reads_only_that_page(
    lake: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The namespace's list describes the tables of the page, not every table it has."""
    described: list[list[str]] = []
    original = CatalogService.describe_tables

    def counted(self: CatalogService, principal: Any, tables: Any, **more: Any) -> Any:  # ruff: ignore[any-type]
        described.append([table.name for table in tables])
        return original(self, principal, tables, **more)

    monkeypatch.setattr(CatalogService, "describe_tables", counted)
    url = "/api/v1/environments/dev/namespaces/silver/tables"
    page = lake.get(url, headers=AUTH_HEADER, params={"limit": 2}).json()
    assert [t["name"] for t in page["items"]] == ["customers", "orders"]
    assert described == [["customers", "orders"]]


@pytest.mark.parametrize(
    "url",
    [
        "/api/v1/tables",
        "/api/v1/environments/dev/namespaces/silver/tables",
        "/api/v1/environments/dev/search?q=orders",
        "/api/v1/environments/dev/search/kinds?q=orders",
        "/api/v1/environments/dev/terms",
    ],
)
def test_a_list_of_texts_goes_on_only_in_the_language_it_began_in(
    lake: TestClient, monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    """The language decides what a search finds and in which order: a page in another is 422."""
    issued: list[str] = []
    seal = Paging.next

    def kept(self: Paging, cursor: str | None) -> str | None:
        """Seal a cursor, and give the route's list one when it has no second page here.

        Parameters
        ----------
        self
            The request's paging.
        cursor
            The list's own cursor.

        Returns
        -------
        str or None
            The sealed cursor.
        """
        issued.append(cast(str, seal(self, "x")))
        return seal(self, cursor)

    monkeypatch.setattr(Paging, "next", kept)
    french = {**AUTH_HEADER, "Accept-Language": "fr"}
    assert lake.get(url, headers=french).status_code == 200
    # `x` is no position, so the list refuses it once the language matches.
    for language, code in (("fr", "cursor_invalid"), ("de", "cursor_mismatch")):
        refused = lake.get(
            url + ("&" if "?" in url else "?") + f"cursor={issued[0]}",
            headers={**AUTH_HEADER, "Accept-Language": language},
        )
        assert (refused.status_code, refused.json()["code"]) == (422, code)


@pytest.mark.parametrize(
    "url", ["/api/v1/tables", "/api/v1/environments/dev/namespaces/silver/tables"]
)
def test_a_list_goes_on_after_a_name_with_a_control_character(lake: TestClient, url: str) -> None:
    """An Iceberg client may store one; the list takes the cursor it issued for it."""
    engine = cast(FastAPI, lake.app).state.engine
    with Session(engine) as session:
        session.execute(update(Table).where(Table.name == "orders").values(name="o\trders"))
        session.commit()
    names, cursor = [], None
    while True:
        page = lake.get(
            url, headers=AUTH_HEADER, params={"limit": 1, **({"cursor": cursor} if cursor else {})}
        )
        assert page.status_code == 200, page.text
        names += [t["name"] for t in page.json()["items"]]
        cursor = page.json()["next_cursor"]
        if cursor is None:
            break
    assert names == ["customers", "o\trders", "payments"]


def test_a_token_lists_only_the_namespaces_its_scope_covers(client: TestClient) -> None:
    """The list gives no name, property, short page or cursor of one the single read refuses."""
    create_environment(client)
    url = "/api/v1/environments/dev/namespaces"
    # Before, between and after the ones in scope, so that a cut before the check would show.
    for path in ("aaa_secret", "silver.eu", "silver.us", "silver_secret", "zzz_secret"):
        made = client.post(
            url, headers=AUTH_HEADER, json={"path": path, "properties": {"note": f"of {path}"}}
        )
        assert made.status_code == 201, made.text
    minted = client.post(
        "/api/v1/task-tokens",
        headers=AUTH_HEADER,
        json={
            "principal": "admin",
            "environment": "dev",
            "asset_scope": ["silver.*"],
            "ttl_seconds": 300,
        },
    )
    assert minted.status_code == 201, minted.text
    token = {"Authorization": f"Bearer {minted.json()['token']}"}
    assert client.get(f"{url}/zzz_secret", headers=token).status_code == 403

    def walk(headers: Mapping[str, str], limit: int) -> list[dict[str, Any]]:
        """Read every page of the list.

        Parameters
        ----------
        headers
            Who asks.
        limit
            The page size.

        Returns
        -------
        list of dict
            The pages.
        """
        pages: list[dict[str, Any]] = []
        cursor = None
        while cursor is not None or not pages:
            params = {"limit": limit, **({"cursor": cursor} if cursor else {})}
            page = client.get(url, headers=headers, params=params)
            assert page.status_code == 200, page.text
            pages.append(page.json())
            cursor = pages[-1]["next_cursor"]
        return pages

    for limit, lengths in ((1, [1, 1, 1]), (100, [3])):
        pages = walk(token, limit)
        assert [len(page["items"]) for page in pages] == lengths
        shown = [item for page in pages for item in page["items"]]
        assert [item["path"] for item in shown] == ["silver", "silver.eu", "silver.us"]
        assert "secret" not in str(pages)
        assert shown[1]["properties"] == {"note": "of silver.eu"}
        every = [item["path"] for page in walk(AUTH_HEADER, limit) for item in page["items"]]
        assert {"aaa_secret", "silver_secret", "zzz_secret", "bronze", "gold"} < set(every)


def test_a_page_of_namespaces_takes_the_same_statements_for_10_and_for_100(
    client: TestClient,
) -> None:
    """The page's properties come with its names, not one read each."""
    create_environment(client)
    engine = cast(FastAPI, client.app).state.engine
    with Session(engine) as session:
        env = session.scalars(select(Environment.id)).one()
        session.add_all(
            Namespace(id=uuid.uuid4(), environment_id=env, path=f"n{n:03}", properties={"n": "1"})
            for n in range(120)
        )
        session.commit()
    statements: list[str] = []

    def count(*args: Any) -> None:  # ruff: ignore[any-type]
        """Record one statement.

        Parameters
        ----------
        *args
            What the event passes; the statement is the third.
        """
        statements.append(args[2])

    event.listen(engine, "before_cursor_execute", count)
    counts = []
    for limit in (10, 10, 100):
        statements.clear()
        page = client.get(
            "/api/v1/environments/dev/namespaces", headers=AUTH_HEADER, params={"limit": limit}
        ).json()
        assert len(page["items"]) == limit
        counts.append(len(statements))
    event.remove(engine, "before_cursor_execute", count)
    assert counts[1] == counts[2]


@pytest.mark.parametrize("kind", ["runs", "queries", "deploys"])
def test_a_list_across_environments_takes_the_filters_of_one_environments(
    openapi_schema: dict[str, Any], kind: str
) -> None:
    """Both routes read the same filters, documented the same; only the environment moves."""
    one, every = (
        {
            p["name"]: p
            for p in openapi_schema["paths"][path]["get"]["parameters"]
            if p["name"] not in ("env", "environment")
        }
        for path in (f"/api/v1/environments/{{env}}/{kind}", f"/api/v1/{kind}")
    )
    assert one == every
