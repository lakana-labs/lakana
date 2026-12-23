"""Values from open lists that this command line does not know: printed as sent, accepted (#964).

A newer server may send a status, kind, event type or format this release has never seen, and may
take a kind or filter value this release does not list. The command line prints such a value as
the server sent it, in table and JSON mode, and passes an option of an open list on to the server
instead of refusing it.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pyarrow as pa
import pytest
from conftest import FakeApi, invoke, make_state
from test_connections_cmd import _BASE as _CONNECTIONS
from test_connections_cmd import _CONNECTION
from test_model_ab_tests_resource import CHANGES as _AB_CHANGES
from test_model_ab_tests_resource import RUNNING as _AB_TEST
from test_model_drift_cmd import _FIRED as _DRIFT
from test_model_drift_cmd import _PROFILE as _MODEL_PROFILE
from test_models_cmd import _CHURN, _VERSION
from test_queries import _api as _query_api
from test_runs_cmd import _run, _task
from test_table_profile_cmd import _AMOUNT as _PROFILE_COLUMN
from test_table_profile_cmd import _SHOWN as _PROFILE
from test_tables_cmd import _BASE as _TABLES
from test_tables_cmd import _FACT, _FACT_BASE, _SIGNAL, _TABLE

_EVENT: dict[str, Any] = {
    "id": "e1",
    "occurred_at": "2026-01-01T00:00:00+00:00",
    "principal_id": "p1",
    "event_type": "MODEL_PROMOTED",
    "securable_kind": None,
    "securable_environment": None,
    "securable_namespace": None,
    "securable_table": None,
    "detail": {},
}

_LISTINGS = {
    "runs list": (
        ("runs", "list", "--env", "dev"),
        "/api/v1/environments/dev/runs",
        [_run("awaiting_approval", _task("silver.clean", "awaiting_approval"))],
        "awaiting_approval",
    ),
    "table list": (
        ("table", "list", "bronze", "--env", "dev"),
        _TABLES,
        [{**_TABLE, "kind": "MATERIALIZED", "state": "archived"}],
        "MATERIALIZED",
    ),
    "audit list": (
        ("audit", "list"),
        "/api/v1/audit-events",
        {"items": [_EVENT], "next_cursor": None},
        "MODEL_PROMOTED",
    ),
    "connection list": (
        ("connection", "list", "--env", "prod"),
        _CONNECTIONS,
        {
            "items": [{**_CONNECTION, "kind": "kafka", "address": {"brokers": "k1:9092"}}],
            "next_cursor": None,
        },
        "kafka",
    ),
    "table profile show": (
        ("table", "profile", "show", "bronze.sales", "4711", "--env", "dev"),
        f"{_TABLES}/sales/profiles/4711",
        {**_PROFILE, "columns": [{**_PROFILE_COLUMN, "kind": "geometry"}]},
        "geometry",
    ),
    "model drift list": (
        ("model", "drift", "list", "gold.churn_model", "--env", "dev"),
        f"{_CHURN}/drift",
        {"items": [{**_DRIFT, "kind": "seasonal", "state": "drifting"}], "next_cursor": None},
        "seasonal",
    ),
    "model drift state": (
        ("model", "drift", "list", "gold.churn_model", "--env", "dev"),
        f"{_CHURN}/drift",
        {"items": [{**_DRIFT, "state": "drifting"}], "next_cursor": None},
        "drifting",
    ),
    "model profile show": (
        ("model", "profile", "show", "gold.churn_model", "--env", "dev"),
        f"{_CHURN}/versions/current/profile",
        {
            **_MODEL_PROFILE,
            "training_sets": [
                {
                    "parameter": "train",
                    "rows": 9,
                    "sampled": None,
                    "columns": [{**_PROFILE_COLUMN, "kind": "geometry"}],
                }
            ],
        },
        "geometry",
    ),
    "model ab-test list": (
        ("model", "ab-test", "list", "gold.churn_model", "--env", "dev"),
        f"{_CHURN}/ab-tests",
        {"items": [{**_AB_TEST, "status": "paused"}], "next_cursor": None},
        "paused",
    ),
    "model ab-test history": (
        ("model", "ab-test", "history", "gold.churn_model", "retention_jan", "--env", "dev"),
        f"{_CHURN}/ab-tests/retention_jan/history",
        {"items": [{**_AB_CHANGES[0], "change": "rewound"}], "next_cursor": None},
        "rewound",
    ),
    "model version list": (
        ("model", "version", "list", "gold.churn_model", "--env", "dev"),
        f"{_CHURN}/versions",
        {"items": [{**_VERSION, "format": "onnx"}], "next_cursor": None},
        "onnx",
    ),
}


@pytest.mark.parametrize("name", list(_LISTINGS))
def test_unknown_values_print_as_sent(tmp_path: Path, name: str) -> None:
    """A value this release does not know is printed whole, in table and in JSON mode."""
    argv, path, body, value = _LISTINGS[name]
    api = FakeApi()
    api.on(
        "GET", path, json={"items": body, "next_cursor": None} if isinstance(body, list) else body
    )
    wide = {"COLUMNS": "200"}

    table = invoke(make_state(tmp_path, api), *argv, env=wide)
    as_json = invoke(make_state(tmp_path, api), "--output", "json", *argv, env=wide)

    assert table.exit_code == 0, table.stderr
    assert value in table.stdout
    assert as_json.exit_code == 0, as_json.stderr
    assert value in json.dumps(json.loads(as_json.stdout))


def test_a_drift_reason_this_release_does_not_know_is_kept(tmp_path: Path) -> None:
    """A reason a newer server records instead of values reaches `--output json` as sent."""
    api = FakeApi()
    signal = {
        **_SIGNAL,
        "signal": "drift",
        "column": "amount",
        "state": "no_metrics",
        "observed": {"reason": "too_many_segments"},
        "alert": None,
    }
    api.on("GET", f"{_TABLES}/sales/health/signals", json={"items": [signal], "next_cursor": None})

    shown = invoke(
        make_state(tmp_path, api),
        "--output",
        "json",
        "table",
        "health",
        "bronze.sales",
        "--signals",
        "--env",
        "dev",
    )

    assert shown.exit_code == 0, shown.stderr
    assert json.loads(shown.stdout)["items"][0]["observed"] == {"reason": "too_many_segments"}


def test_a_trigger_of_an_unknown_kind_is_shown_by_its_kind(tmp_path: Path) -> None:
    """A job's trigger of a kind this release does not know is listed by that kind."""
    api = FakeApi()
    job = {
        "name": "daily",
        "environment": "dev",
        "repository": "analytics",
        "select": ["silver.*"],
        "upstream": False,
        "downstream": False,
        "cron": None,
        "timezone": None,
        "state": "idle",
        "paused": False,
        "next_run_at": None,
        "next_run_local": None,
        "waiting_for": None,
        "waits_for_run_id": None,
        "last_run_id": None,
        "last_run_status": None,
        "last_run_trigger": None,
        "last_run_at": None,
        "triggers": [{"kind": "on_demand"}, {"kind": "table_changed"}],
    }
    api.on("GET", "/api/v1/environments/dev/jobs/daily", json=job)

    shown = invoke(make_state(tmp_path, api), "job", "show", "daily", "--env", "dev")
    as_json = invoke(
        make_state(tmp_path, api), "--output", "json", "job", "show", "daily", "--env", "dev"
    )

    assert shown.exit_code == 0, shown.stderr
    assert "table_changed" in shown.stdout
    assert [t["kind"] for t in json.loads(as_json.stdout)["triggers"]] == [
        "on_demand",
        "table_changed",
    ]


def test_an_audit_kind_this_release_does_not_list_is_sent_to_the_server(tmp_path: Path) -> None:
    """`audit list --kind` passes a kind it does not list on; the server decides."""
    api = FakeApi()
    api.on("GET", "/api/v1/audit-events", json={"items": [_EVENT], "next_cursor": None})

    result = invoke(make_state(tmp_path, api), "audit", "list", "--kind", "model")

    assert result.exit_code == 0, result.stderr
    assert api.requests[-1].url.params["kind"] == "model"


def test_a_search_kind_this_release_does_not_list_is_sent_to_the_server(tmp_path: Path) -> None:
    """`search --kind` and `--model-kind` pass a value they do not list on."""
    api = FakeApi()
    api.on(
        "GET",
        "/api/v1/environments/dev/search",
        json={"items": [], "next_cursor": None},
    )

    result = invoke(
        make_state(tmp_path, api),
        "search",
        "churn",
        "--kind",
        "model",
        "--model-kind",
        "snapshot",
        "--env",
        "dev",
    )

    assert result.exit_code == 0, result.stderr
    params = api.requests[-1].url.params
    assert (params["kind"], params["model_kind"]) == ("model", "snapshot")


def test_a_connection_kind_this_release_does_not_list_is_created(tmp_path: Path) -> None:
    """`connection create --kind` sends a kind it does not list, with its options as given."""
    api = FakeApi()
    made = {**_CONNECTION, "name": "events", "kind": "kafka", "address": {"host": "k1"}}
    api.on("POST", _CONNECTIONS, status=201, json=made)

    result = invoke(
        make_state(tmp_path, api),
        "connection",
        "create",
        "events",
        "--kind",
        "kafka",
        "--host",
        "k1",
        "--port",
        "9092",
        "--env",
        "prod",
    )

    assert result.exit_code == 0, result.stderr
    sent = json.loads(api.requests[-1].content)
    assert (sent["kind"], sent["address"]) == ("kafka", {"host": "k1", "port": 9092})


def test_a_connection_of_an_unknown_kind_takes_its_secret_as_values(tmp_path: Path) -> None:
    """`--password-stdin` needs the kind's key: an unknown kind names the known ones and the way."""
    api = FakeApi()

    result = invoke(
        make_state(tmp_path, api),
        "connection",
        "create",
        "events",
        "--kind",
        "kafka",
        "--password-stdin",
        "--env",
        "prod",
        input="s3cret\n",
    )

    assert result.exit_code == 2
    assert api.requests == []
    assert (
        "--password-stdin: kind kafka is not one this lakana knows (postgresql, mariadb, "
        "sqlite-file, http, s3, gcs, azure, directory, tcp); check its spelling, or for a kind "
        "a newer server added, pass the secret as a JSON object with --values-stdin"
        in " ".join(result.stderr.split())
    )


def test_a_text_source_this_release_does_not_know_is_printed_as_sent(tmp_path: Path) -> None:
    """A label's or description's source a newer server adds (a template) is named as sent."""
    api = FakeApi()
    api.on(
        "GET",
        f"{_FACT_BASE}/fact_sales",
        json={
            **_FACT,
            "label": "Sales",
            "label_source": "template",
            "description": "One row per sale.",
            "description_source": "template",
        },
    )

    result = invoke(
        make_state(tmp_path, api),
        "table",
        "get",
        "gold.fact_sales",
        "--env",
        "dev",
        env={"COLUMNS": "200"},
    )

    assert result.exit_code == 0, result.stderr
    assert "Label (template): Sales" in result.stdout
    assert "Description (template): One row per sale." in result.stdout


def test_outcome_and_comparison_states_this_release_does_not_know_print_as_sent(
    tmp_path: Path,
) -> None:
    """An outcome set's `<name>_state` and `compare_groups`' `state` are data: printed as stored.

    A newer SDK may write a state this release does not list into a table; `lakana sql` shows it
    as it is, in table and JSON mode.
    """
    rows = pa.table({"outcome_state": ["withdrawn"], "state": ["underpowered"]})
    wide = {"COLUMNS": "200"}

    table = invoke(
        make_state(tmp_path, _query_api(rows)), "sql", "SELECT 1", "--env", "dev", env=wide
    )
    as_json = invoke(
        make_state(tmp_path, _query_api(rows)),
        "--output",
        "json",
        "sql",
        "SELECT 1",
        "--env",
        "dev",
    )

    assert table.exit_code == 0, table.stderr
    assert "withdrawn" in table.stdout
    assert "underpowered" in table.stdout
    assert as_json.exit_code == 0, as_json.stderr
    assert json.loads(as_json.stdout) == [{"outcome_state": "withdrawn", "state": "underpowered"}]
