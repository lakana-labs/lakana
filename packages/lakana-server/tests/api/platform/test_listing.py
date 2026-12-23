"""What every list has in common: its page, its `limit`, and a cursor only its own list takes."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from lakana_core.catalog.service import CatalogService
from lakana_server.api.platform.listing import get_paging
from lakana_server.app import ROUTERS
from tests.conftest import AUTH_HEADER
from tests.server_test_helpers import create_environment, create_table, person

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
"""Lists that answer 409 before they read a parameter while the web interface is off."""

_QUERY = {"search": {"q": "orders"}, "kinds": {"q": "orders"}}
"""The parameters a list needs, by the last part of its route."""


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


def test_every_list_bounds_its_limit(client: TestClient) -> None:
    """One route per list, checked before anything is looked up: 1 to 1,000, else 422."""
    routes = _list_routes()
    assert len(routes) > 60
    for route in routes:
        if route in _BROWSER_ONLY:
            continue
        params = _QUERY.get(route.rsplit("/", 1)[-1], {})
        for limit in (0, 1001):
            answer = client.get(_url(route), headers=AUTH_HEADER, params={**params, "limit": limit})
            assert answer.status_code == 422, (route, answer.text)
            assert [p["field"] for p in answer.json()["problems"]] == ["limit"], route


def test_every_list_answers_a_page_and_refuses_a_foreign_cursor(lake: TestClient) -> None:
    """Of the lists whose object exists here: the shape, and 422 for a cursor not their own."""
    foreign = lake.get("/api/v1/tables", headers=AUTH_HEADER, params={"limit": 1}).json()
    checked = 0
    for route in _list_routes():
        params = _QUERY.get(route.rsplit("/", 1)[-1], {})
        page = lake.get(_url(route), headers=AUTH_HEADER, params=params)
        if (
            page.status_code in (404, 409)
            or "/artifacts/{name}/" in route
            or "/models/{name}/" in route
        ):
            continue
        checked += 1
        assert page.status_code == 200, (route, page.text)
        body = page.json()
        assert isinstance(body["items"], list), route
        assert body["next_cursor"] is None or isinstance(body["next_cursor"], str), route
        for cursor, code in (
            ("nonsense", "cursor_invalid"),
            (foreign["next_cursor"], "cursor_mismatch"),
        ):
            if route == "/api/v1/tables" and code == "cursor_mismatch":
                continue
            refused = lake.get(
                _url(route), headers=AUTH_HEADER, params={**params, "cursor": cursor}
            )
            assert (refused.status_code, refused.json().get("code")) == (422, code), route
    assert checked > 45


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
