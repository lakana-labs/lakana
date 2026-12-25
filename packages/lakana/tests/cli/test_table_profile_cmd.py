"""`lakana table profile list|show`, and the `drift` line of `lakana table show` (#341)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from conftest import FakeApi, invoke, make_state
from test_tables_cmd import _BASE, _TABLE

_PROFILES = f"{_BASE}/sales/profiles"
_LISTED: dict[str, Any] = {
    "snapshot_id": "4711",
    "profiled_at": "2026-11-03T06:00:00Z",
    "rows": 1500,
    "sampled": None,
    "reference": False,
    "columns": None,
}
_AMOUNT: dict[str, Any] = {
    "name": "amount",
    "kind": "number",
    "rows": 1500,
    "nulls": 30,
    "counts_only": False,
    "quantiles": [float(p) for p in range(101)],
    "mean": 50.0,
    "top": None,
    "other": None,
    "distinct": None,
    "values_hidden": False,
}
_COUNTRY: dict[str, Any] = {
    "name": "country",
    "kind": "category",
    "rows": 1500,
    "nulls": 0,
    "counts_only": False,
    "quantiles": None,
    "mean": None,
    "top": [
        {"value": "SE", "count": 900},
        {"value": "DE", "count": 300},
        {"value": "FR", "count": 200},
        {"value": "NO", "count": 100},
    ],
    "other": 0,
    "distinct": 4,
    "values_hidden": False,
}
_EMAIL: dict[str, Any] = {
    "name": "email",
    "kind": "category",
    "rows": 1500,
    "nulls": None,
    "counts_only": False,
    "quantiles": None,
    "mean": None,
    "top": None,
    "other": None,
    "distinct": None,
    "values_hidden": True,
}
_SHOWN: dict[str, Any] = {**_LISTED, "columns": [_AMOUNT, _COUNTRY, _EMAIL]}
_WIDE = {"COLUMNS": "200"}


def test_cli_profile_list_prints_the_page_as_json(tmp_path: Path) -> None:
    api = FakeApi()
    page = {"items": [_LISTED], "next_cursor": "c2"}
    api.on("GET", _PROFILES, json=page)

    result = invoke(
        make_state(tmp_path, api),
        "--output",
        "json",
        "table",
        "profile",
        "list",
        "bronze.sales",
        "--env",
        "dev",
        "--limit",
        "1",
    )

    assert result.exit_code == 0, result.stderr
    shown = json.loads(result.stdout)
    assert [item["snapshot_id"] for item in shown["items"]] == ["4711"]
    assert shown["next_cursor"] == "c2"
    assert api.requests[-1].url.params["limit"] == "1"
    assert "--cursor c2" in result.stderr


def test_cli_profile_list_prints_one_line_per_profile(tmp_path: Path) -> None:
    api = FakeApi()
    api.on("GET", _PROFILES, json={"items": [_LISTED], "next_cursor": None})

    result = invoke(
        make_state(tmp_path, api),
        "table",
        "profile",
        "list",
        "bronze.sales",
        "--env",
        "dev",
        env=_WIDE,
    )

    assert result.exit_code == 0, result.stderr
    assert "4711" in result.stdout and "1500" in result.stdout


def test_cli_profile_list_says_when_there_is_none(tmp_path: Path) -> None:
    api = FakeApi()
    api.on("GET", _PROFILES, json={"items": [], "next_cursor": None})

    result = invoke(
        make_state(tmp_path, api), "table", "profile", "list", "bronze.sales", "--env", "dev"
    )

    assert result.exit_code == 0, result.stderr
    assert result.stdout.strip() == (
        "No profiles of bronze.sales yet. A table is profiled after a write when its header "
        "has drift:."
    )


def test_cli_profile_show_defaults_to_the_newest(tmp_path: Path) -> None:
    api = FakeApi()
    api.on("GET", _PROFILES, json={"items": [_LISTED], "next_cursor": "c2"})
    api.on("GET", f"{_PROFILES}/4711", json=_SHOWN)

    result = invoke(
        make_state(tmp_path, api),
        "table",
        "profile",
        "show",
        "bronze.sales",
        "--env",
        "dev",
        env=_WIDE,
    )

    assert result.exit_code == 0, result.stderr
    assert api.requests[0].url.params["limit"] == "1"
    lines = result.stdout.splitlines()
    assert lines[0] == "Snapshot 4711, profiled 2026-11-03 06:00 UTC: 1500 rows, every row read."
    amount = next(line for line in lines if " amount " in line)
    assert "2.0 %" in amount and "median 50, p10\N{EN DASH}p90 10\N{EN DASH}90" in amount
    country = next(line for line in lines if " country " in line)
    assert "SE 900, DE 300, FR 200" in country and "NO" not in country
    email = next(line for line in lines if " email " in line)
    assert "values hidden" in email


def test_cli_profile_show_takes_a_snapshot_and_prints_json(tmp_path: Path) -> None:
    api = FakeApi()
    api.on("GET", f"{_PROFILES}/4711", json=_SHOWN)

    result = invoke(
        make_state(tmp_path, api),
        "--output",
        "json",
        "table",
        "profile",
        "show",
        "bronze.sales",
        "4711",
        "--env",
        "dev",
    )

    assert result.exit_code == 0, result.stderr
    assert len(api.requests) == 1
    shown = json.loads(result.stdout)
    assert shown["snapshot_id"] == "4711"
    assert [c["name"] for c in shown["columns"]] == ["amount", "country", "email"]


def test_cli_profile_show_without_any_profile_is_not_found(tmp_path: Path) -> None:
    api = FakeApi()
    api.on("GET", _PROFILES, json={"items": [], "next_cursor": None})

    result = invoke(
        make_state(tmp_path, api), "table", "profile", "show", "bronze.sales", "--env", "dev"
    )

    assert result.exit_code == 6
    assert "No profiles of bronze.sales yet." in result.stderr


def test_a_missing_profile_exits_6(tmp_path: Path) -> None:
    api = FakeApi()
    api.on(
        "GET",
        f"{_PROFILES}/1",
        status=404,
        json={
            "detail": "bronze.sales has no profile of snapshot 1",
            "code": "table_profile_not_found",
        },
    )

    result = invoke(
        make_state(tmp_path, api), "table", "profile", "show", "bronze.sales", "1", "--env", "dev"
    )

    assert result.exit_code == 6
    assert "has no profile of snapshot 1" in result.stderr


def test_dates_and_times_are_shown_as_such(tmp_path: Path) -> None:
    api = FakeApi()
    day = {**_AMOUNT, "name": "day", "kind": "date", "quantiles": [20_000.0] * 101}
    at = {**_AMOUNT, "name": "at", "kind": "timestamp", "quantiles": [1.7e15] * 101}
    counted = {**_EMAIL, "name": "secret", "values_hidden": False, "nulls": 0, "counts_only": True}
    api.on("GET", f"{_PROFILES}/4711", json={**_SHOWN, "columns": [day, at, counted]})

    result = invoke(
        make_state(tmp_path, api),
        "table",
        "profile",
        "show",
        "bronze.sales",
        "4711",
        "--env",
        "dev",
        env=_WIDE,
    )

    assert result.exit_code == 0, result.stderr
    assert "median 2024-10-04" in result.stdout
    assert "median 2023-11-14 22:13 UTC" in result.stdout
    assert "counts only" in result.stdout


def test_table_show_prints_drift(tmp_path: Path) -> None:
    api = FakeApi()
    drift = {
        "columns": ["amount", "country"],
        "reference": "previous",
        "threshold": 0.2,
        "every": 3600,
    }
    api.on("GET", f"{_BASE}/sales", json={**_TABLE, "drift": drift})
    api.on(
        "GET",
        f"{_BASE}/every",
        json={
            **_TABLE,
            "name": "every",
            "drift": {
                **drift,
                "columns": "all",
                "reference": "2026-11-01T00:00:00Z",
                "every": 86_400,
            },
        },
    )

    shown = invoke(make_state(tmp_path, api), "table", "show", "bronze.sales", "--env", "dev")
    every = invoke(make_state(tmp_path, api), "table", "show", "bronze.every", "--env", "dev")

    assert shown.exit_code == 0, shown.stderr
    assert (
        "Drift: amount, country against the previous profile, alerts from PSI 0.2, at most "
        "every 1h." in shown.stdout
    )
    assert (
        "Drift: all columns against the profile at 2026-11-01T00:00:00Z, alerts from PSI 0.2, "
        "at most every 1d." in every.stdout
    )


def test_table_show_prints_a_partial_drift(tmp_path: Path) -> None:
    api = FakeApi()
    api.on("GET", f"{_BASE}/sales", json={**_TABLE, "drift": {}})

    shown = invoke(make_state(tmp_path, api), "table", "show", "bronze.sales", "--env", "dev")

    assert shown.exit_code == 0, shown.stderr
    assert (
        "Drift: its columns against the previous profile, alerts from PSI ?, at most every ?."
        in shown.stdout
    )


def test_an_unread_reference_profile_and_odd_values_are_shown_plainly(tmp_path: Path) -> None:
    api = FakeApi()
    far = {**_AMOUNT, "name": "far", "kind": "date", "quantiles": [1e15] * 101}
    empty = {**_COUNTRY, "name": "empty", "top": [], "other": None, "distinct": 0}
    unread = {**_SHOWN, "rows": None, "reference": True, "columns": [far, empty]}
    api.on("GET", f"{_PROFILES}/4711", json=unread)

    result = invoke(
        make_state(tmp_path, api),
        "table",
        "profile",
        "show",
        "bronze.sales",
        "4711",
        "--env",
        "dev",
        env=_WIDE,
    )

    assert result.exit_code == 0, result.stderr
    lines = result.stdout.splitlines()
    assert lines[0] == (
        "Snapshot 4711, profiled 2026-11-03 06:00 UTC: the stored profile cannot be read. "
        "It is the drift: reference."
    )
    assert "median 1e+15" in result.stdout
    assert any(" empty " in f"{line} " for line in lines)


def test_a_drift_interval_of_odd_seconds_is_shown_in_seconds(tmp_path: Path) -> None:
    api = FakeApi()
    api.on("GET", f"{_BASE}/sales", json={**_TABLE, "drift": {"every": 90}})

    shown = invoke(make_state(tmp_path, api), "table", "show", "bronze.sales", "--env", "dev")

    assert shown.exit_code == 0, shown.stderr
    assert "at most every 90s." in shown.stdout
