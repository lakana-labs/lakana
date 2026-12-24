"""The SDK's filters and cursors on the runs, queries and deploys lists."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
import pytest

from lakana._config import ResolvedConfig
from lakana._http import HttpTransport, csv_param
from lakana.cli.checks import _listed
from lakana.client import Client
from lakana.errors import InvalidResponse, NotFound
from lakana.resources.artifacts import Artifacts
from lakana.resources.audit_events import AuditEvents
from lakana.resources.catalog import Catalog
from lakana.resources.checks import Checks
from lakana.resources.connections import Connections
from lakana.resources.deploys import Deploys, OrphanTables
from lakana.resources.jobs import Jobs
from lakana.resources.namespaces import Namespaces
from lakana.resources.principals import Principals
from lakana.resources.queries import Queries
from lakana.resources.runs import Runs
from lakana.resources.saved_queries import SavedQueries
from lakana.resources.secrets import Secrets
from lakana.resources.tables import Tables
from lakana.resources.tokens import Tokens

_CONFIG = ResolvedConfig(url="http://api.example", token="lakana_pat_abc_supersecret")
_RUN: dict[str, Any] = {
    "id": "00000000-0000-0000-0000-0000000000cc",
    "environment": "dev",
    "repository": "analytics",
    "project_version_id": "00000000-0000-0000-0000-0000000000bb",
    "commit_sha": "a" * 40,
    "kind": "full",
    "status": "failed",
    "cancel_requested": False,
    "triggered_by": "admin",
    "run_as": "admin",
    "resumed_from_run_id": None,
    "selection": {"patterns": [], "upstream": False, "downstream": False},
    "error_message": None,
    "created_at": "2026-10-14T12:00:00+00:00",
    "started_at": None,
    "finished_at": None,
    "tasks": [],
}
_ENTRY: dict[str, Any] = {
    "id": "00000000-0000-0000-0000-0000000000dd",
    "submitter": "alice",
    "kind": "read",
    "target": None,
    "status": "QUEUED",
    "created_at": "2026-10-14T12:00:00+00:00",
    "started_at": None,
    "finished_at": None,
    "error_cause": None,
    "waiting_for": None,
}
_DEPLOY: dict[str, Any] = {
    "id": "00000000-0000-0000-0000-0000000000ee",
    "environment": "dev",
    "repository": "analytics",
    "kind": "deploy",
    "status": "succeeded",
    "requested_ref": "main",
    "resolved_sha": "a" * 40,
    "rollback_to_project_version_id": None,
    "error_message": None,
    "diff": None,
    "project_version_id": None,
    "principal_id": None,
    "created_at": "2026-10-14T12:00:00+00:00",
    "started_at": None,
    "finished_at": None,
}


def _transport(
    pages: list[tuple[list[dict[str, Any]], str | None]],
    seen: list[httpx.Request],
    more: dict[str, Any] | None = None,
) -> HttpTransport:
    """Build a transport that answers successive requests with successive pages.

    Parameters
    ----------
    pages
        The items and the next cursor (or `None`) of each answer; the last repeats.
    seen
        Where to record the requests.
    more
        What else every body says.

    Returns
    -------
    HttpTransport
        The transport.
    """

    def handler(request: httpx.Request) -> httpx.Response:
        body, cursor = pages[min(len(seen), len(pages) - 1)]
        seen.append(request)
        return httpx.Response(200, json={"items": body, "next_cursor": cursor, **(more or {})})

    client = httpx.Client(transport=httpx.MockTransport(handler), base_url=_CONFIG.url)
    return HttpTransport(_CONFIG, http_client=client)


@pytest.mark.parametrize(
    ("values", "joined"),
    [
        (None, None),
        ("failed", "failed"),
        (["failed", "cancelled"], "failed,cancelled"),
        ([], None),
        ("", None),
    ],
)
def test_csv_param_joins_the_values_of_a_filter(
    values: str | list[str] | None, joined: str | None
) -> None:
    assert csv_param(values) == joined


def test_runs_list_sends_every_filter_and_returns_the_runs() -> None:
    seen: list[httpx.Request] = []
    runs = Runs(_transport([([_RUN], "next")], seen))
    since = datetime(2026, 10, 1, 12, 0, tzinfo=timezone(timedelta(hours=2)))
    listed = runs.list(
        "dev",
        repository="analytics",
        status=["failed", "cancelled"],
        trigger="schedule",
        job="nightly",
        since=since,
        limit=5,
        cursor="abc",
    )
    assert [r.id for r in listed] == [_RUN["id"]]
    params = seen[0].url.params
    assert dict(params) == {
        "repository": "analytics",
        "status": "failed,cancelled",
        "trigger": "schedule",
        "job": "nightly",
        "since": "2026-10-01T12:00:00+02:00",
        "limit": "5",
        "cursor": "abc",
    }


def test_runs_list_page_returns_the_cursor_of_the_header() -> None:
    seen: list[httpx.Request] = []
    page = Runs(_transport([([_RUN], "next-one")], seen)).list_page("dev")
    assert (page.next_cursor, len(page.items)) == ("next-one", 1)
    assert dict(seen[0].url.params) == {}
    last = Runs(_transport([([_RUN], None)], [])).list_page("dev")
    assert last.next_cursor is None


def test_runs_iter_follows_the_cursor_until_the_last_page() -> None:
    seen: list[httpx.Request] = []
    runs = Runs(_transport([([_RUN], "c1"), ([_RUN], "c2"), ([_RUN], None)], seen))
    assert len(list(runs.iter("dev", status="failed", page_size=1))) == 3
    assert [r.url.params.get("cursor") for r in seen] == [None, "c1", "c2"]
    assert all(r.url.params["status"] == "failed" for r in seen)
    assert all(r.url.params["limit"] == "1" for r in seen)


def test_queries_list_sends_the_filters_and_page_returns_the_cursor() -> None:
    seen: list[httpx.Request] = []
    queries = Queries(_transport([([_ENTRY], "q-next")], seen))
    entries = queries.list("dev", status="failed", submitter="bob", limit=7, cursor="q0")
    assert [e.id for e in entries] == [_ENTRY["id"]]
    assert dict(seen[0].url.params) == {
        "include_ended": "false",
        "status": "failed",
        "submitter": "bob",
        "limit": "7",
        "cursor": "q0",
    }
    page = queries.list_page("dev", include_ended=True)
    assert (page.next_cursor, seen[1].url.params["include_ended"]) == ("q-next", "true")
    assert "status" not in seen[1].url.params


def test_queries_list_sends_origin_and_since() -> None:
    seen: list[httpx.Request] = []
    queries = Queries(_transport([([_ENTRY], None)], seen))
    since = datetime(2026, 10, 1, 12, 0, tzinfo=timezone(timedelta(hours=2)))
    queries.list("dev", include_ended=True, origin=["written", "task"], since=since)
    params = seen[0].url.params
    assert (params["origin"], params["since"]) == ("written,task", "2026-10-01T12:00:00+02:00")
    entry = queries.list_page("dev", origin="preview").items[0]
    assert seen[1].url.params["origin"] == "preview"
    # an older server sends neither field
    assert (entry.environment, entry.origin) == (None, None)


def test_list_all_sends_the_filters_and_reads_the_cursor_from_the_body() -> None:
    seen: list[httpx.Request] = []
    row = {**_ENTRY, "environment": "prod", "origin": "task"}
    queries = Queries(_object_transport([{"items": [row], "next_cursor": "a1"}], seen))
    since = datetime(2026, 10, 1, 12, 0, tzinfo=timezone(timedelta(hours=2)))
    page = queries.list_all(
        environment="prod",
        include_ended=True,
        status=["failed", "cancelled"],
        submitter="bob",
        origin="task",
        since=since,
        limit=5,
        cursor="a0",
    )
    assert seen[0].url.path == "/api/v1/queries"
    assert dict(seen[0].url.params) == {
        "environment": "prod",
        "include_ended": "true",
        "status": "failed,cancelled",
        "submitter": "bob",
        "origin": "task",
        "since": "2026-10-01T12:00:00+02:00",
        "limit": "5",
        "cursor": "a0",
    }
    assert page.next_cursor == "a1"
    assert [(e.id, e.environment, e.origin) for e in page.items] == [(_ENTRY["id"], "prod", "task")]
    queries.list_all()
    assert dict(seen[1].url.params) == {"include_ended": "false", "limit": "100"}


def test_iter_all_follows_every_page() -> None:
    seen: list[httpx.Request] = []
    bodies = [
        {"items": [_ENTRY], "next_cursor": "a1"},
        {"items": [_ENTRY], "next_cursor": "a2"},
        {"items": [_ENTRY], "next_cursor": None},
    ]
    queries = Queries(_object_transport(bodies, seen))
    assert len(list(queries.iter_all(origin=["written"], page_size=1))) == 3
    assert [r.url.params.get("cursor") for r in seen] == [None, "a1", "a2"]
    assert all(r.url.params["origin"] == "written" for r in seen)
    assert all(r.url.params["limit"] == "1" for r in seen)


def test_list_all_deploys_sends_the_filters_and_reads_the_cursor_from_the_body() -> None:
    seen: list[httpx.Request] = []
    row = {**_DEPLOY, "environment": "prod"}
    deploys = Deploys(_object_transport([{"items": [row], "next_cursor": "d1"}], seen))
    page = deploys.list_all(environment="prod", repository="analytics", limit=5, cursor="d0")
    assert seen[0].url.path == "/api/v1/deploys"
    assert dict(seen[0].url.params) == {
        "environment": "prod",
        "repository": "analytics",
        "limit": "5",
        "cursor": "d0",
    }
    assert page.next_cursor == "d1"
    assert [(d.id, d.environment) for d in page.items] == [(_DEPLOY["id"], "prod")]
    deploys.list_all()
    assert dict(seen[1].url.params) == {}


def test_iter_all_deploys_follows_every_page() -> None:
    seen: list[httpx.Request] = []
    bodies = [
        {"items": [_DEPLOY], "next_cursor": "d1"},
        {"items": [_DEPLOY], "next_cursor": "d2"},
        {"items": [_DEPLOY], "next_cursor": None},
    ]
    deploys = Deploys(_object_transport(bodies, seen))
    assert len(list(deploys.iter_all(repository="analytics", page_size=1))) == 3
    assert [r.url.params.get("cursor") for r in seen] == [None, "d1", "d2"]
    assert all(r.url.params["repository"] == "analytics" for r in seen)
    assert all(r.url.params["limit"] == "1" for r in seen)


def test_query_environments_reads_name_and_protection() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200, json={"items": [{"name": "prod", "protected": True}], "next_cursor": None}
        )

    client = httpx.Client(transport=httpx.MockTransport(handler), base_url=_CONFIG.url)
    found = Queries(HttpTransport(_CONFIG, http_client=client)).environments()
    assert seen[0].url.path == "/api/v1/queries/environments"
    assert [(e.name, e.protected) for e in found] == [("prod", True)]


def _answering(status: int, body: dict[str, Any]) -> Queries:
    """Build the queries resource over a server that answers every request the same.

    Parameters
    ----------
    status
        The status of every answer.
    body
        The JSON body of every answer.

    Returns
    -------
    Queries
        The resource.
    """
    return Queries(_answering_transport(status, body))


def _answering_transport(status: int, body: dict[str, Any]) -> HttpTransport:
    """Build a transport over a server that answers every request the same.

    Parameters
    ----------
    status
        The status of every answer.
    body
        The JSON body of every answer.

    Returns
    -------
    HttpTransport
        The transport.
    """
    client = httpx.Client(
        transport=httpx.MockTransport(lambda request: httpx.Response(status, json=body)),
        base_url=_CONFIG.url,
    )
    return HttpTransport(_CONFIG, http_client=client)


_LIST_ALL_TOO_OLD = (
    "This server does not have GET /api/v1/queries; it is older than this lakana package. "
    "Upgrade the server, or list one environment with `lakana query list --env ENV`."
)
_ENVIRONMENTS_TOO_OLD = (
    "This server does not have GET /api/v1/queries/environments; it is older than this lakana "
    "package. Upgrade the server, or see the environments with `lakana env list`."
)


@pytest.mark.parametrize(
    ("call", "message"),
    [
        (lambda queries: queries.list_all(), _LIST_ALL_TOO_OLD),
        (lambda queries: queries.list_all(environment="dev"), _LIST_ALL_TOO_OLD),
        (lambda queries: list(queries.iter_all()), _LIST_ALL_TOO_OLD),
        (lambda queries: queries.environments(), _ENVIRONMENTS_TOO_OLD),
    ],
)
@pytest.mark.parametrize("code", ["route_not_found", "not_found", None])
def test_a_missing_route_keeps_the_servers_code(
    call: Callable[[Queries], object], message: str, code: str | None
) -> None:
    """The router's 404 means the route is missing, not the object, from any server's release.

    A server of an earlier release sent no code; any other code beside the bare text means the same.
    """
    with pytest.raises(NotFound) as caught:
        call(_answering(404, {"detail": "Not Found", **({"code": code} if code else {})}))
    assert (str(caught.value), caught.value.status, caught.value.code) == (message, 404, code)


@pytest.mark.parametrize(
    ("call", "route", "instead"),
    [
        (
            lambda t: Runs(t).list_all(),
            "GET /api/v1/runs",
            "list one environment with `lakana runs list --env ENV`",
        ),
        (
            lambda t: list(Runs(t).iter_all()),
            "GET /api/v1/runs",
            "list one environment with `lakana runs list --env ENV`",
        ),
        (
            lambda t: Runs(t).failed(),
            "GET /api/v1/runs/failed",
            "read the runs of one environment with `lakana runs list --env ENV --status failed`",
        ),
        (
            lambda t: Deploys(t).list_all(),
            "GET /api/v1/deploys",
            "list one environment with `lakana deploys list --env ENV`",
        ),
    ],
)
def test_an_older_server_without_a_cross_environment_route_is_named_as_too_old(
    call: Callable[[HttpTransport], object], route: str, instead: str
) -> None:
    """Runs and deploys say what queries say: the route is missing, upgrade or list one."""
    with pytest.raises(NotFound) as caught:
        call(_answering_transport(404, {"detail": "Not Found"}))
    assert str(caught.value) == (
        f"This server does not have {route}; it is older than this lakana package. "
        f"Upgrade the server, or {instead}."
    )


def test_a_lakana_404_of_an_unknown_environment_stays_as_it_is() -> None:
    unknown = {"detail": "Environment 'nope' not found.", "code": "not_found"}
    with pytest.raises(NotFound) as caught:
        _answering(404, unknown).list_all(environment="nope")
    assert (str(caught.value), caught.value.code) == ("Environment 'nope' not found.", "not_found")


def test_deploys_list_sends_the_filter_and_page_returns_the_cursor() -> None:
    seen: list[httpx.Request] = []
    deploys = Deploys(_transport([([_DEPLOY], "d-next")], seen))
    listed = deploys.list("dev", repository="analytics", limit=3, cursor="d0")
    assert [d.id for d in listed] == [_DEPLOY["id"]]
    assert dict(seen[0].url.params) == {"repository": "analytics", "limit": "3", "cursor": "d0"}
    page = deploys.list_page("dev")
    assert (page.next_cursor, dict(seen[1].url.params)) == ("d-next", {})


_DROPPED: dict[str, Any] = {
    "name": "sales",
    "namespace": "gold",
    "uuid": "00000000-0000-0000-0000-0000000000a1",
    "kind": "TABLE",
    "dropped_at": "2026-10-14T12:00:00+00:00",
    "purge_after": "2026-10-21T12:00:00+00:00",
    "restorable": True,
}
_EXPIRING: dict[str, Any] = {
    "name": "t",
    "namespace": "silver",
    "uuid": "00000000-0000-0000-0000-0000000000a2",
    "source": "table",
    "days": 2,
    "on": None,
    "never": False,
    "set_by": "admin",
    "set_at": "2026-10-14T12:00:00+00:00",
    "last_activity_at": "2026-10-14T12:00:00+00:00",
    "expires_at": "2026-10-16T12:00:00+00:00",
    "kept": None,
}


def _object_transport(bodies: list[dict[str, Any]], seen: list[httpx.Request]) -> HttpTransport:
    """Build a transport that answers successive requests with successive JSON objects.

    Parameters
    ----------
    bodies
        The body of each answer; the last repeats.
    seen
        Where to record the requests.

    Returns
    -------
    HttpTransport
        The transport.
    """

    def handler(request: httpx.Request) -> httpx.Response:
        body = bodies[min(len(seen), len(bodies) - 1)]
        seen.append(request)
        return httpx.Response(200, json=body)

    client = httpx.Client(transport=httpx.MockTransport(handler), base_url=_CONFIG.url)
    return HttpTransport(_CONFIG, http_client=client)


def test_list_dropped_page_reads_the_cursor_of_the_body() -> None:
    seen: list[httpx.Request] = []
    tables = Tables(_object_transport([{"items": [_DROPPED], "next_cursor": "d1"}], seen))
    page = tables.list_dropped_page("dev", limit=1, cursor="d0")
    assert (page.next_cursor, [d.name for d in page.items]) == ("d1", ["sales"])
    assert seen[0].url.path == "/api/v1/environments/dev/dropped-tables"
    assert dict(seen[0].url.params) == {"limit": "1", "cursor": "d0"}


def test_iter_dropped_walks_every_page() -> None:
    seen: list[httpx.Request] = []
    bodies = [
        {"items": [_DROPPED], "next_cursor": "d1"},
        {"items": [_DROPPED], "next_cursor": None},
    ]
    tables = Tables(_object_transport(bodies, seen))
    assert len(list(tables.iter_dropped("dev", page_size=1))) == 2
    assert [r.url.params.get("cursor") for r in seen] == [None, "d1"]


def test_expiring_sends_the_namespace_and_pages_by_header() -> None:
    seen: list[httpx.Request] = []
    tables = Tables(_transport([([_EXPIRING], "e1"), ([_EXPIRING], None)], seen))
    page = tables.expiring_page("dev", within_days=30, namespace="silver", limit=1)
    assert (page.next_cursor, len(page.items)) == ("e1", 1)
    assert dict(seen[0].url.params) == {"within_days": "30", "namespace": "silver", "limit": "1"}
    two = Tables(_transport([([_EXPIRING], "e1"), ([_EXPIRING], None)], []))
    assert len(list(two.iter_expiring("dev", namespace="silver", page_size=1))) == 2
    assert len(Tables(_transport([([_EXPIRING], None)], [])).expiring("dev")) == 1


def test_namespaces_iter_sends_parent_on_every_page() -> None:
    seen: list[httpx.Request] = []
    namespace = {"path": "a.b", "properties": {}}
    spaces = Namespaces(_transport([([namespace], "n1"), ([namespace], None)], seen))
    assert [n.path for n in spaces.iter("dev", parent="a", depth=1, page_size=1)] == ["a.b", "a.b"]
    assert all(r.url.params["parent"] == "a" and r.url.params["depth"] == "1" for r in seen)
    assert [r.url.params.get("cursor") for r in seen] == [None, "n1"]
    again = Namespaces(_transport([([namespace], "n1")], []))
    assert again.list_page("dev", parent="a", limit=1).next_cursor == "n1"
    assert again.list("dev")[0].path == "a.b"


_ORPHAN: dict[str, Any] = {"repository": "analytics", "table": "silver.old", "kind": "TABLE"}
_ARTIFACT: dict[str, Any] = {
    "name": "churn",
    "namespace": "models",
    "uuid": "u",
    "kind": "ARTIFACT",
    "current_version": 1,
    "versions": 1,
    "size_bytes": 3,
    "created_at": "2026-10-04T12:00:00Z",
    "defined_by": {"repository": "analytics", "path": "assets/models/churn.py"},
    "keep_versions": 3,
}


def test_orphans_list_says_kind_and_existence_and_reads_the_cursor_of_the_body() -> None:
    seen: list[httpx.Request] = []
    body = {
        "items": [{**_ORPHAN, "exists": False}],
        "hidden": 2,
        "next_cursor": "o1",
    }
    found = OrphanTables(_object_transport([body], seen)).list("dev", limit=1, cursor="o0")
    assert (found.next_cursor, found.hidden) == ("o1", 2)
    assert [(o.table, o.kind, o.exists) for o in found.orphans] == [("silver.old", "TABLE", False)]
    assert dict(seen[0].url.params) == {"limit": "1", "cursor": "o0"}


def test_orphans_iter_walks_every_page() -> None:
    seen: list[httpx.Request] = []
    bodies = [
        {"items": [{**_ORPHAN, "exists": True}], "hidden": 0, "next_cursor": "o1"},
        {"items": [{**_ORPHAN, "exists": True}], "hidden": 0, "next_cursor": None},
    ]
    assert len(list(OrphanTables(_object_transport(bodies, seen)).iter("dev", page_size=1))) == 2
    assert [r.url.params.get("cursor") for r in seen] == [None, "o1"]


def test_artifacts_list_page_sends_the_paging_and_reads_defined_by_and_keep_versions() -> None:
    seen: list[httpx.Request] = []
    artifacts = Artifacts(_transport([([_ARTIFACT], "a1"), ([_ARTIFACT], None)], seen))
    page = artifacts.list_page("dev", "models", limit=1, cursor="a0")
    assert (page.next_cursor, page.items[0].keep_versions) == ("a1", 3)
    assert page.items[0].defined_by is not None
    assert page.items[0].defined_by.path == "assets/models/churn.py"
    assert dict(seen[0].url.params) == {"namespace": "models", "limit": "1", "cursor": "a0"}
    two = Artifacts(_transport([([_ARTIFACT], "a1"), ([_ARTIFACT], None)], []))
    assert len(list(two.iter("dev", page_size=1))) == 2
    plain = {k: v for k, v in _ARTIFACT.items() if k not in ("defined_by", "keep_versions")}
    one = Artifacts(_transport([([plain], None)], [])).list("dev")[0]
    assert (one.defined_by, one.keep_versions) == (None, None)


def test_list_all_runs_sends_the_filters_and_reads_the_cursor_from_the_body() -> None:
    seen: list[httpx.Request] = []
    row = {**_RUN, "environment": "prod"}
    runs = Runs(_object_transport([{"items": [row], "next_cursor": "r1"}], seen))
    since = datetime(2026, 10, 1, 12, 0, tzinfo=timezone(timedelta(hours=2)))
    page = runs.list_all(
        environment="prod",
        repository="analytics",
        status=["failed", "cancelled"],
        trigger="schedule",
        job="nightly",
        since=since,
        limit=5,
        cursor="r0",
    )
    assert seen[0].url.path == "/api/v1/runs"
    assert dict(seen[0].url.params) == {
        "environment": "prod",
        "repository": "analytics",
        "status": "failed,cancelled",
        "trigger": "schedule",
        "job": "nightly",
        "since": "2026-10-01T12:00:00+02:00",
        "limit": "5",
        "cursor": "r0",
    }
    assert page.next_cursor == "r1"
    assert [(r.id, r.environment) for r in page.items] == [(_RUN["id"], "prod")]
    runs.list_all()
    assert dict(seen[1].url.params) == {}


def test_iter_all_runs_follows_every_page() -> None:
    seen: list[httpx.Request] = []
    bodies = [
        {"items": [_RUN], "next_cursor": "r1"},
        {"items": [_RUN], "next_cursor": "r2"},
        {"items": [_RUN], "next_cursor": None},
    ]
    runs = Runs(_object_transport(bodies, seen))
    assert len(list(runs.iter_all(status="failed", page_size=1))) == 3
    assert [r.url.params.get("cursor") for r in seen] == [None, "r1", "r2"]
    assert all(r.url.params["status"] == "failed" for r in seen)
    assert all(r.url.params["limit"] == "1" for r in seen)


_EMPTY_PAGE: dict[str, Any] = {"items": [], "next_cursor": None}
"""A last page of a list that answers with an object."""

_SORTED_CALLS: list[tuple[str, object, Callable[[HttpTransport], object]]] = [
    ("runs", [], lambda t: Runs(t).list("dev", sort="name", order="desc")),
    ("runs page", [], lambda t: Runs(t).list_page("dev", sort="name", order="desc")),
    ("runs iter", [], lambda t: list(Runs(t).iter("dev", sort="name", order="desc"))),
    ("all runs", _EMPTY_PAGE, lambda t: Runs(t).list_all(sort="name", order="desc")),
    ("all runs iter", _EMPTY_PAGE, lambda t: list(Runs(t).iter_all(sort="name", order="desc"))),
    ("deploys", [], lambda t: Deploys(t).list("dev", sort="name", order="desc")),
    ("all deploys", _EMPTY_PAGE, lambda t: Deploys(t).list_all(sort="name", order="desc")),
    (
        "all deploys iter",
        _EMPTY_PAGE,
        lambda t: list(Deploys(t).iter_all(sort="name", order="desc")),
    ),
    ("jobs", [], lambda t: Jobs(t).list("dev", sort="name", order="desc")),
    ("connections", _EMPTY_PAGE, lambda t: Connections(t).list("dev", sort="name", order="desc")),
    (
        "connections iter",
        _EMPTY_PAGE,
        lambda t: list(Connections(t).iter("dev", sort="name", order="desc")),
    ),
    ("all connections", _EMPTY_PAGE, lambda t: Connections(t).list_all(sort="name", order="desc")),
    (
        "all connections iter",
        _EMPTY_PAGE,
        lambda t: list(Connections(t).iter_all(sort="name", order="desc")),
    ),
    ("saved", _EMPTY_PAGE, lambda t: SavedQueries(t).list("dev", sort="name", order="desc")),
    ("all saved", _EMPTY_PAGE, lambda t: SavedQueries(t).list(sort="name", order="desc")),
    ("saved iter", _EMPTY_PAGE, lambda t: list(SavedQueries(t).iter(sort="name", order="desc"))),
    ("principals", [], lambda t: Principals(t).list(sort="name", order="desc")),
    ("principals iter", [], lambda t: list(Principals(t).iter(sort="name", order="desc"))),
    ("audit", _EMPTY_PAGE, lambda t: AuditEvents(t).list(sort="name", order="desc")),
    ("audit iter", _EMPTY_PAGE, lambda t: list(AuditEvents(t).iter(sort="name", order="desc"))),
]
"""Every SDK method of a list a person can sort, called with a sort."""


@pytest.mark.parametrize(
    ("body", "call"),
    [(body, call) for _, body, call in _SORTED_CALLS],
    ids=[n for n, _, _ in _SORTED_CALLS],
)
def test_every_sortable_list_sends_the_sort_and_the_order(
    body: object, call: Callable[[HttpTransport], object]
) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200, json={"items": body, "next_cursor": None} if isinstance(body, list) else body
        )

    client = httpx.Client(transport=httpx.MockTransport(handler), base_url=_CONFIG.url)
    call(HttpTransport(_CONFIG, http_client=client))
    assert [(r.url.params.get("sort"), r.url.params.get("order")) for r in seen] == [
        ("name", "desc")
    ]


def test_a_list_without_a_sort_sends_none() -> None:
    seen: list[httpx.Request] = []
    Runs(_transport([([], None)], seen)).list("dev")
    assert "sort" not in seen[0].url.params and "order" not in seen[0].url.params


_SECRET: dict[str, Any] = {
    "id": "s1",
    "name": "s3-creds",
    "environment": "dev",
    "created_by": "admin1",
    "created_at": "2024-01-01T00:00:00+00:00",
}


@pytest.mark.parametrize(
    ("read", "row"),
    [
        (lambda http: Queries(http).environments(), {"name": "dev", "protected": False}),
        (lambda http: Secrets(http).list("dev"), _SECRET),
        (lambda http: Tokens(http).list("ada"), {"key_id": "k", "name": "n", "last_used_at": None}),
        (lambda http: Catalog(http).languages().languages, "de"),
    ],
    ids=["environments", "secrets", "tokens", "languages"],
)
def test_a_whole_list_longer_than_one_page_is_complete(
    read: Callable[[HttpTransport], Sequence[object]],
    row: object,
) -> None:
    """A method that promises the whole list reads page after page until no cursor comes."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        page = len(seen)
        seen.append(request)
        body = {"items": [row] * 2, "next_cursor": f"c{page + 1}" if page < 2 else None}
        return httpx.Response(200, json={**body, "main_language": "en"})

    client = httpx.Client(transport=httpx.MockTransport(handler), base_url=_CONFIG.url)
    assert len(read(HttpTransport(_CONFIG, http_client=client))) == 6
    assert [r.url.params.get("cursor") for r in seen] == [None, "c1", "c2"]
    assert {r.url.params["limit"] for r in seen} == {"1000"}


def _search(transport: HttpTransport) -> list[Any]:
    """Search through a transport, for more hits than one page holds.

    Parameters
    ----------
    transport
        The transport.

    Returns
    -------
    list
        The hits.
    """
    client = Client(url=_CONFIG.url, token=_CONFIG.token, http_client=transport._client)
    return client.search("dev", "orders", limit=1000).results


_READERS: dict[str, Callable[[HttpTransport], Any]] = {
    "search": _search,
    "checks": lambda t: list(Checks(t).iter("dev")),
    "audit events": lambda t: list(AuditEvents(t).iter()),
    "tables": lambda t: list(Catalog(t).iter()),
    "runs": lambda t: list(Runs(t).iter("dev")),
    "uploads": lambda t: list(Artifacts(t).iter_uploads("dev")),
    "the command's checks": lambda t: _listed(Checks(t), "dev", None, 50),
}
"""What reads a list to its end, by the list."""

_REST: dict[str, Any] = {"total": 0, "capped": False, "hidden": 0}
"""What some lists say beside their page."""


@pytest.mark.parametrize("reader", _READERS)
def test_a_reader_stops_when_the_server_repeats_a_cursor(reader: str) -> None:
    """Also when the pages are empty, which no count of rows would ever end."""
    seen: list[httpx.Request] = []
    transport = _transport([([], "a"), ([], "b"), ([], "a")], seen, _REST)
    with pytest.raises(InvalidResponse, match="same page cursor twice"):
        _READERS[reader](transport)
    assert len(seen) == 3


@pytest.mark.parametrize("reader", ["search", "checks"])
def test_a_reader_stops_after_a_hundred_empty_pages(reader: str) -> None:
    """A server that counts its cursors up without a row does not hold a client for ever."""
    seen: list[httpx.Request] = []
    transport = _transport([([], str(n)) for n in range(200)], seen, _REST)
    with pytest.raises(InvalidResponse, match="100 empty pages in a row"):
        _READERS[reader](transport)
    assert len(seen) == 100
