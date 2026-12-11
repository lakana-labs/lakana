"""Tests for `client.models.ab_tests`: a model's A/B tests, their changes and group sizes."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from lakana._config import ResolvedConfig
from lakana._http import HttpTransport
from lakana._models import (
    AbTest,
    AbTestArmSize,
    AbTestHistoryEntry,
    AbTestHistoryPage,
    AbTestPage,
    AbTestRun,
    AbTestRunPage,
    AbTestSizes,
)
from lakana.errors import InvalidResponse, NotFound
from lakana.resources.artifacts import Artifacts
from lakana.resources.models import Models

_CONFIG = ResolvedConfig(url="http://api.example", token="lakana_pat_abc_supersecret")
_TESTS = "/api/v1/environments/dev/namespaces/gold/models/churn_model/ab-tests"

SIZES: dict[str, Any] = {
    "run_id": "7d1b6f3a-0f2e-4c61-8f0a-2b3c4d5e6f70",
    "recorded_at": "2026-12-08T06:00:00Z",
    "arms": [
        {"arm": "challenger", "table": "gold.churn_scores", "entities": 101, "rows": 101},
        {"arm": "champion", "table": "gold.churn_scores", "entities": 899, "rows": 899},
    ],
}
RUNNING: dict[str, Any] = {
    "name": "retention_jan",
    "status": "running",
    "arms": {"challenger": 1000},
    "started_at": "2026-12-07T12:00:00Z",
    "started_commit": "a" * 40,
    "started_by": "ana",
    "ended_at": None,
    "sizes": SIZES,
    "hidden_tables": 0,
}
ENDED: dict[str, Any] = {
    **RUNNING,
    "name": "winter",
    "status": "ended",
    "ended_at": "2026-12-01T12:00:00Z",
    "sizes": None,
    "hidden_tables": 1,
}
CHANGES: list[dict[str, Any]] = [
    {
        "change": "share_changed",
        "before": {"challenger": 1000},
        "after": {"challenger": 2000},
        "moved_share": 1000,
        "at": "2026-12-08T12:00:00Z",
        "commit_sha": "b" * 40,
        "deployed_by": "ana",
    },
    {
        "change": "started",
        "before": None,
        "after": {"challenger": 1000},
        "moved_share": 1000,
        "at": "2026-12-07T12:00:00Z",
        "commit_sha": "a" * 40,
        "deployed_by": None,
    },
]
RUNS: list[dict[str, Any]] = [
    {
        "run_id": "7d1b6f3a-0f2e-4c61-8f0a-2b3c4d5e6f70",
        "recorded_at": "2026-12-08T06:00:00Z",
        "table": "gold.churn_scores",
        "arm": arm,
        "entities": entities,
        "rows": entities,
    }
    for arm, entities in (("challenger", 101), ("champion", 899))
]


class _AbTests:
    """Answer the A/B test routes of `gold.churn_model`, two items a page; record each request."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    @staticmethod
    def _paged(items: list[dict[str, Any]], cursor: str | None, **extra: int) -> httpx.Response:
        """Answer the first item, then the rest.

        Parameters
        ----------
        items
            Every item of the list.
        cursor
            The cursor the request sent.
        **extra
            More fields of the page.

        Returns
        -------
        httpx.Response
            One page.
        """
        if cursor is None:
            return httpx.Response(200, json={"items": items[:1], "next_cursor": "c1", **extra})
        return httpx.Response(200, json={"items": items[1:], "next_cursor": None, **extra})

    def handle(self, request: httpx.Request) -> httpx.Response:
        """Answer one request.

        Parameters
        ----------
        request
            The request.

        Returns
        -------
        httpx.Response
            The canned answer.
        """
        self.calls.append(request.url.raw_path.decode())
        cursor = request.url.params.get("cursor")
        path = request.url.path
        if path == _TESTS:
            return self._paged([RUNNING, ENDED], cursor)
        if path.endswith("/history"):
            return self._paged(CHANGES, cursor)
        if path.endswith("/runs"):
            return self._paged(RUNS, cursor, hidden_tables=2)
        if path.endswith("/spring"):
            return httpx.Response(
                404,
                json={
                    "detail": "gold.churn_model has no A/B test `spring` in dev.",
                    "type": "NotFoundError",
                    "code": "ab_test_not_found",
                },
            )
        return httpx.Response(200, json=RUNNING)

    def models(self) -> Models:
        """Build the resource over this fake.

        Returns
        -------
        Models
            The resource.
        """
        http = httpx.Client(transport=httpx.MockTransport(self.handle), base_url=_CONFIG.url)
        transport = HttpTransport(_CONFIG, http_client=http)
        return Models(transport, Artifacts(transport))


_SIZES = AbTestSizes(
    run_id="7d1b6f3a-0f2e-4c61-8f0a-2b3c4d5e6f70",
    recorded_at="2026-12-08T06:00:00Z",
    arms=[
        AbTestArmSize(arm="challenger", table="gold.churn_scores", entities=101, rows=101),
        AbTestArmSize(arm="champion", table="gold.churn_scores", entities=899, rows=899),
    ],
)


def test_sdk_list_is_a_page_and_iter_walks_it() -> None:
    api = _AbTests()
    tests = api.models().ab_tests
    page = tests.list("dev", "gold.churn_model", status="running", limit=1)
    assert isinstance(page, AbTestPage)
    assert (len(page), page.next_cursor) == (1, "c1")
    assert list(page) == [
        AbTest(
            name="retention_jan",
            status="running",
            arms={"challenger": 1000},
            started_at="2026-12-07T12:00:00Z",
            started_commit="a" * 40,
            started_by="ana",
            ended_at=None,
            sizes=_SIZES,
            hidden_tables=0,
        )
    ]
    assert api.calls == [f"{_TESTS}?status=running&limit=1"]
    walked = list(tests.iter("dev", "gold.churn_model", page_size=1))
    assert [(t.name, t.status, t.sizes, t.hidden_tables) for t in walked] == [
        ("retention_jan", "running", _SIZES, 0),
        ("winter", "ended", None, 1),
    ]
    assert api.calls[-1] == f"{_TESTS}?limit=1&cursor=c1"


def test_sdk_get_shows_one_test_or_refuses_a_missing_one() -> None:
    api = _AbTests()
    found = api.models().ab_tests.get("dev", "gold.churn_model", "retention_jan")
    assert api.calls == [f"{_TESTS}/retention_jan"]
    assert (found.name, found.sizes) == ("retention_jan", _SIZES)
    with pytest.raises(NotFound) as missing:
        api.models().ab_tests.get("dev", "gold.churn_model", "spring")
    assert missing.value.code == "ab_test_not_found"


def test_sdk_history_is_a_page_and_iter_history_walks_it() -> None:
    api = _AbTests()
    tests = api.models().ab_tests
    page = tests.history("dev", "gold.churn_model", "retention_jan", limit=1)
    assert isinstance(page, AbTestHistoryPage)
    assert list(page) == [
        AbTestHistoryEntry(
            change="share_changed",
            before={"challenger": 1000},
            after={"challenger": 2000},
            moved_share=1000,
            at="2026-12-08T12:00:00Z",
            commit_sha="b" * 40,
            deployed_by="ana",
        )
    ]
    assert api.calls == [f"{_TESTS}/retention_jan/history?limit=1"]
    walked = list(tests.iter_history("dev", "gold.churn_model", "retention_jan"))
    assert [(e.change, e.before, e.deployed_by) for e in walked] == [
        ("share_changed", {"challenger": 1000}, "ana"),
        ("started", None, None),
    ]


def test_sdk_runs_are_a_page_with_the_hidden_tables() -> None:
    api = _AbTests()
    runs = api.models().ab_tests.runs
    page = runs.list("dev", "gold.churn_model", "retention_jan", limit=1)
    assert isinstance(page, AbTestRunPage)
    assert (page.hidden_tables, page.next_cursor) == (2, "c1")
    assert list(page) == [
        AbTestRun(
            run_id="7d1b6f3a-0f2e-4c61-8f0a-2b3c4d5e6f70",
            recorded_at="2026-12-08T06:00:00Z",
            table="gold.churn_scores",
            arm="challenger",
            entities=101,
            rows=101,
        )
    ]
    assert api.calls == [f"{_TESTS}/retention_jan/runs?limit=1"]
    walked = list(runs.iter("dev", "gold.churn_model", "retention_jan", page_size=1))
    assert [(r.arm, r.entities) for r in walked] == [("challenger", 101), ("champion", 899)]


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("", {"items": [{**RUNNING, "arms": {"challenger": "10%"}}], "next_cursor": None}),
        ("", {"items": [{**RUNNING, "arms": []}], "next_cursor": None}),
        ("", {"items": [{**RUNNING, "hidden_tables": True}], "next_cursor": None}),
        ("", {"items": [{**RUNNING, "sizes": {**SIZES, "arms": [{}]}}], "next_cursor": None}),
        ("", {"items": [{k: v for k, v in RUNNING.items() if k != "name"}], "next_cursor": None}),
        ("", {"items": "x", "next_cursor": None}),
        ("/t/history", {"items": [{**CHANGES[0], "moved_share": "1000"}], "next_cursor": None}),
        ("/t/history", {"items": [{**CHANGES[0], "before": [1]}], "next_cursor": None}),
        (
            "/t/runs",
            {"items": [{**RUNS[0], "rows": None}], "next_cursor": None, "hidden_tables": 0},
        ),
        ("/t/runs", {"items": [], "next_cursor": None, "hidden_tables": "1"}),
        ("/t/runs", {"items": [], "next_cursor": None}),
        ("/t", ["not an object"]),
    ],
    ids=[
        "text-share",
        "arms-a-list",
        "bool-hidden",
        "empty-size",
        "no-name",
        "items-not-a-list",
        "text-moved-share",
        "before-a-list",
        "null-rows",
        "text-hidden-on-runs",
        "no-hidden-on-runs",
        "test-not-an-object",
    ],
)
def test_an_odd_answer_is_refused(path: str, body: object) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=body)

    http = httpx.Client(transport=httpx.MockTransport(answer), base_url=_CONFIG.url)
    transport = HttpTransport(_CONFIG, http_client=http)
    tests = Models(transport, Artifacts(transport)).ab_tests
    calls = {
        "": lambda: tests.list("dev", "gold.churn_model"),
        "/t/history": lambda: tests.history("dev", "gold.churn_model", "t"),
        "/t/runs": lambda: tests.runs.list("dev", "gold.churn_model", "t"),
        "/t": lambda: tests.get("dev", "gold.churn_model", "t"),
    }
    with pytest.raises(InvalidResponse):
        calls[path]()
