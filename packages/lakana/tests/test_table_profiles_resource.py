"""Unit tests for `client.tables.profiles` against a mock transport (#341)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from test_resources_data import _transport

from lakana._models import ColumnProfile, TableDrift, TableProfile, TableProfilePage, TopValue
from lakana.errors import InvalidResponse, NotFound
from lakana.resources.table_profiles import table_drift_from_json, table_profile_from_json
from lakana.resources.tables import Tables, _table_from_json

_PROFILES = "/api/v1/environments/dev/namespaces/gold/tables/orders/profiles"
LISTED: dict[str, Any] = {
    "snapshot_id": "4711",
    "profiled_at": "2026-11-03T06:00:00Z",
    "rows": 500,
    "sampled": None,
    "reference": False,
    "columns": None,
}
"""A profile as a list sends it."""
AMOUNT: dict[str, Any] = {
    "name": "amount",
    "kind": "number",
    "rows": 500,
    "nulls": 4,
    "counts_only": False,
    "quantiles": [float(p) for p in range(101)],
    "mean": 50.0,
    "top": None,
    "other": None,
    "distinct": None,
    "values_hidden": False,
}
"""A column whose values the reader may see."""
COUNTRY: dict[str, Any] = {
    "name": "country",
    "kind": "category",
    "rows": 500,
    "nulls": 0,
    "counts_only": False,
    "quantiles": None,
    "mean": None,
    "top": [
        {"value": "SE", "count": 300},
        {"value": "DE", "count": 150},
        {"value": "FR", "count": 40},
    ],
    "other": 10,
    "distinct": 6,
    "values_hidden": False,
}
"""A category column."""
EMAIL: dict[str, Any] = {
    "name": "email",
    "kind": "category",
    "rows": 500,
    "nulls": None,
    "counts_only": False,
    "quantiles": None,
    "mean": None,
    "top": None,
    "other": None,
    "distinct": None,
    "values_hidden": True,
}
"""A masked column."""
SHOWN: dict[str, Any] = {**LISTED, "columns": [AMOUNT, COUNTRY, EMAIL]}
"""A profile as `get` sends it."""


def test_profiles_list_is_a_page_and_iter_walks_it() -> None:
    seen: list[httpx.Request] = []
    pages = [
        {"items": [LISTED], "next_cursor": "c1"},
        {"items": [{**LISTED, "snapshot_id": "4690", "reference": True}], "next_cursor": None},
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=pages[len(seen) - 1])

    tables = Tables(_transport(handler))
    page = tables.profiles.list("dev", "gold.orders", limit=1)
    assert isinstance(page, TableProfilePage)
    assert page.next_cursor == "c1" and len(page) == 1
    assert list(page) == [
        TableProfile(
            snapshot_id="4711",
            profiled_at=datetime(2026, 11, 3, 6, 0, tzinfo=UTC),
            rows=500,
            sampled=None,
            reference=False,
            columns=None,
        )
    ]
    assert seen[0].url.path == _PROFILES
    assert dict(seen[0].url.params) == {"limit": "1"}
    seen.clear()
    every = list(tables.profiles.iter("dev", "gold.orders", page_size=1))
    assert [(p.snapshot_id, p.reference) for p in every] == [("4711", False), ("4690", True)]
    assert dict(seen[1].url.params) == {"limit": "1", "cursor": "c1"}


def test_get_returns_columns_with_values_hidden_marked() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=SHOWN)

    profile = Tables(_transport(handler)).profiles.get("dev", "gold.orders", "4711")
    assert seen[0].url.path == f"{_PROFILES}/4711"
    assert profile.columns is not None
    amount, country, email = profile.columns
    assert amount == ColumnProfile(
        name="amount",
        kind="number",
        rows=500,
        nulls=4,
        counts_only=False,
        quantiles=tuple(float(p) for p in range(101)),
        mean=50.0,
        top=None,
        other=None,
        distinct=None,
        values_hidden=False,
    )
    assert country.top == (
        TopValue(value="SE", count=300),
        TopValue(value="DE", count=150),
        TopValue(value="FR", count=40),
    )
    assert (email.values_hidden, email.nulls, email.top) == (True, None, None)


def test_an_unknown_kind_is_kept() -> None:
    profile = table_profile_from_json(
        {**SHOWN, "columns": [{**AMOUNT, "kind": "from_a_newer_server", "added_later": 1}]}
    )
    assert profile.columns is not None
    assert profile.columns[0].kind == "from_a_newer_server"


def test_a_missing_profile_raises_not_found() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            404, json={"detail": "gold.orders has no profile", "code": "table_profile_not_found"}
        )

    with pytest.raises(NotFound) as raised:
        Tables(_transport(handler)).profiles.get("dev", "gold.orders", 1)
    assert raised.value.code == "table_profile_not_found"


def test_an_answer_that_is_not_a_page_is_refused() -> None:
    tables = Tables(_transport(lambda request: httpx.Response(200, json=[LISTED])))
    with pytest.raises(InvalidResponse):
        tables.profiles.list("dev", "gold.orders")


def test_a_body_that_is_not_json_is_refused() -> None:
    tables = Tables(_transport(lambda request: httpx.Response(200, content=b"<html>")))
    with pytest.raises(InvalidResponse, match="table profile"):
        tables.profiles.get("dev", "gold.orders", 1)


@pytest.mark.parametrize("broken", [{}, {"profiled_at": "yesterday"}, {**LISTED, "columns": [1]}])
def test_a_malformed_profile_is_an_invalid_response(broken: dict[str, Any]) -> None:
    with pytest.raises(InvalidResponse, match="table profile"):
        table_profile_from_json(broken)


def test_table_carries_its_drift_config() -> None:
    base = {"name": "orders", "namespace": "gold", "uuid": "u1", "metadata_location": None}
    assert _table_from_json(base).drift is None
    every = _table_from_json(
        {
            **base,
            "drift": {"columns": "all", "reference": "previous", "threshold": 0.2, "every": 3600},
        }
    )
    assert every.drift == TableDrift(columns="all", reference="previous", threshold=0.2, every=3600)
    listed = _table_from_json(
        {
            **base,
            "drift": {
                "columns": ["amount"],
                "reference": "2026-11-01T00:00:00Z",
                "threshold": 0.3,
                "every": 7200,
            },
        }
    )
    assert listed.drift is not None and listed.drift.columns == ("amount",)


def test_a_partial_drift_keeps_what_is_missing_as_none() -> None:
    drift = table_drift_from_json({"threshold": 0.2, "every": 3600})
    assert drift == TableDrift(columns=None, reference=None, threshold=0.2, every=3600)


@pytest.mark.parametrize("field", ["threshold", "every"])
def test_a_malformed_drift_is_an_invalid_response(field: str) -> None:
    good = {"columns": "all", "reference": "previous", "threshold": 0.2, "every": 3600}
    with pytest.raises(InvalidResponse):
        table_drift_from_json({**good, field: "high"})
    with pytest.raises(InvalidResponse):
        table_drift_from_json({**good, "columns": [1, {"x": 2}]})
