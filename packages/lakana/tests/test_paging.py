"""The one way to page: `Page`, and every `list` and `iter` a client has."""

from __future__ import annotations

import copy
import inspect
import pickle
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from lakana._config import ResolvedConfig
from lakana._http import HttpTransport
from lakana._models import (
    AbTestRunPage,
    CheckResultPage,
    ModelComparisonPage,
    OrphanPage,
    Page,
    RawPage,
    TableListPage,
)
from lakana.client import Client
from lakana.errors import ValidationError

_CONFIG = ResolvedConfig(url="http://api.example", token="lakana_pat_abc_supersecret")
_REQUIRED = {"environment": "dev", "qualified_name": "gold.t", "namespace": "gold"}
_FILTERS: dict[str, Any] = {
    "since": datetime(2026, 12, 1, tzinfo=UTC),
    "until": datetime(2026, 12, 2, tzinfo=UTC),
    "deleted": True,
    "include_ended": True,
    "days": 3,
    "depth": 2,
    "version": 4,
    "within_days": 5,
    "sort": "name",
    "environment": "dev",
}
_EXTRAS = {
    "hidden": 0,
    "capped": False,
    "truncated": False,
    "hidden_tables": 0,
    "path": "raw",
    "since": "2026-12-01",
    "until": "2026-12-02",
    "complete": True,
    "storage_days": 2,
    "measured_worker_seconds": 1.5,
}


# Every public method of the client's resources, by its dotted name.
def _methods(client: Client) -> Iterator[tuple[str, Callable[..., Any]]]:
    waiting: list[tuple[str, object]] = [("", client)]
    while waiting:
        prefix, owner = waiting.pop()
        for name in sorted(n for n in dir(owner) if not n.startswith("_")):
            value = getattr(owner, name)
            if inspect.ismethod(value):
                yield prefix + name, value
            elif type(value).__module__.startswith("lakana.resources"):
                waiting.append((f"{prefix}{name}.", value))


# A client whose requests `answer` serves.
def _client(answer: Callable[[httpx.Request], httpx.Response]) -> Client:
    client = Client(url=_CONFIG.url, token=_CONFIG.token)
    http = httpx.Client(transport=httpx.MockTransport(answer), base_url=_CONFIG.url)
    transport = HttpTransport(_CONFIG, http_client=http)
    waiting: list[object] = [client]
    while waiting:
        for name, value in vars(owner := waiting.pop()).items():
            if isinstance(value, HttpTransport):
                setattr(owner, name, transport)
            elif type(value).__module__.startswith("lakana.resources"):
                waiting.append(value)
    return client


# Two empty pages: a list goes on for as long as it has a cursor.
def _pages(request: httpx.Request) -> httpx.Response:
    more = "cursor" not in request.url.params
    return httpx.Response(200, json={"items": [], "next_cursor": "c2" if more else None, **_EXTRAS})


_ALL = dict(_methods(Client(url=_CONFIG.url, token=_CONFIG.token)))
# A search answers a `SearchPage` of ranked hits and queued tests are a mutation: not lists.
_LISTS = sorted(
    n
    for n, m in _ALL.items()
    if "cursor" in inspect.signature(m).parameters
    and n not in {"connections.queue_tests", "search"}
)
_ITERATORS = sorted(n for n in _ALL if n.rsplit(".", 1)[-1].split("_")[0] == "iter")


# The name of the iterator over a list's every page.
def _iterator_of(name: str) -> str:
    group, _, method = name.rpartition(".")
    word = "" if method == "list" else f"_{method.removeprefix('list_')}"
    return f"{group}.iter{word}"


def test_a_page_is_its_items_and_a_cursor() -> None:
    page = Page(items=["a", "b"], next_cursor="c")
    assert (list(page), len(page), "a" in page, page.next_cursor) == (["a", "b"], 2, True, "c")
    assert page == Page(items=["a", "b"], next_cursor="c")
    assert page != Page(items=["a", "b"], next_cursor=None)


@pytest.mark.parametrize(
    "page",
    [
        Page(items=[1], next_cursor="c"),
        CheckResultPage(items=[], next_cursor=None, hidden=2),
        ModelComparisonPage(items=[], next_cursor=None, truncated=True),
        AbTestRunPage(items=[], next_cursor=None, hidden_tables=1),
        TableListPage(items=[], next_cursor=None, capped=True),
        OrphanPage(items=[], next_cursor=None, hidden=3),
        RawPage(items=[], next_cursor=None, path="raw/a"),
    ],
    ids=lambda page: type(page).__name__,
)
def test_a_page_survives_a_copy_and_a_pickle(page: Page[Any]) -> None:
    assert isinstance(page, Page)
    assert pickle.loads(pickle.dumps(page)) == page
    assert copy.copy(page) == copy.deepcopy(page) == page


def test_every_list_has_its_iterator_and_the_other_way_round() -> None:
    lists = set(_LISTS)
    assert {_iterator_of(name) for name in lists} == set(_ITERATORS)
    assert {n for n in _ALL if n.rsplit(".", 1)[-1].split("_")[0] == "list"} <= lists


@pytest.mark.parametrize("name", _LISTS)
def test_an_iterator_walks_the_pages_its_list_answers(name: str) -> None:
    seen: list[tuple[str, dict[str, str]]] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.path, dict(request.url.params)))
        return _pages(request)

    methods = dict(_methods(_client(answer)))
    one, every = methods[name], methods[_iterator_of(name)]
    parameters = inspect.signature(one).parameters
    for paging in ("limit", "cursor"):
        assert parameters[paging].kind is inspect.Parameter.KEYWORD_ONLY
        assert parameters[paging].default is None
    assert inspect.signature(every).parameters["page_size"].kind is inspect.Parameter.KEYWORD_ONLY

    given = {n: _REQUIRED.get(n, "x") for n, p in parameters.items() if p.default is p.empty}
    filters = {n: _FILTERS.get(n, "x") for n in parameters if n not in {*given, "limit", "cursor"}}
    page = one(**given, **filters, limit=7)
    again = one(**given, **filters, limit=7, cursor=page.next_cursor)
    assert isinstance(page, Page)
    assert (page.items, page.next_cursor, again.next_cursor) == ([], "c2", None)
    by_hand, seen[:] = list(seen), []
    assert list(every(**given, **filters, page_size=7)) == []
    assert seen == by_hand
    assert [params.get("cursor") for _, params in seen] == [None, "c2"]


# The methods for which no environment means every environment, or the whole instance.
def _optional_environment() -> list[str]:
    return [
        name
        for name, method in _ALL.items()
        if (found := inspect.signature(method).parameters.get("environment")) is not None
        and found.default is None
    ] + [n for n, m in _ALL.items() if "filters" in inspect.signature(m).parameters]


@pytest.mark.parametrize("empty", ["", "  "])
@pytest.mark.parametrize("name", sorted(set(_optional_environment()) - {"groups.iter"}))
def test_an_empty_environment_never_means_every_environment(name: str, empty: str) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"{request.method} {request.url} was sent")

    method = dict(_methods(_client(answer)))[name]
    given = {
        n: "x"
        for n, p in inspect.signature(method).parameters.items()
        if p.default is p.empty and p.kind is not inspect.Parameter.VAR_KEYWORD
    }
    with pytest.raises(ValidationError, match="environment is empty"):
        answered = method(**given, environment=empty)
        if inspect.isgenerator(answered):
            next(answered)


@pytest.mark.parametrize("group", ["connections", "deploys", "queries", "runs", "saved_queries"])
def test_a_list_without_an_environment_asks_the_whole_instance(group: str) -> None:
    paths: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        return httpx.Response(200, json={"items": [], "next_cursor": None})

    lists = getattr(_client(answer), group)
    lists.list()
    lists.list("dev")
    route = group.replace("_", "-")
    assert paths == [f"/api/v1/{route}", f"/api/v1/environments/dev/{route}"]
