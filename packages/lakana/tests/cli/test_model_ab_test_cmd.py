"""Tests for `lakana model ab-test *` and the A/B test line of `lakana model show`."""

from __future__ import annotations

import json
from pathlib import Path

from conftest import FakeApi, invoke, make_state
from test_model_ab_tests_resource import CHANGES, ENDED, RUNNING, RUNS
from test_models_cmd import _CHURN, _MODEL, _flat

_TESTS = f"{_CHURN}/ab-tests"


def test_cli_list_prints_the_page_as_json(tmp_path: Path) -> None:
    api = FakeApi()
    api.on("GET", _TESTS, json={"items": [RUNNING, ENDED], "next_cursor": "t-1"})
    result = invoke(
        make_state(tmp_path, api),
        "--output",
        "json",
        "model",
        "ab-test",
        "list",
        "gold.churn_model",
        "--env",
        "dev",
        "--status",
        "running",
    )
    assert result.exit_code == 0, result.stderr
    page = json.loads(result.stdout)
    assert [(t["name"], t["status"]) for t in page["items"]] == [
        ("retention_jan", "running"),
        ("winter", "ended"),
    ]
    assert page["items"][0]["sizes"]["arms"][0]["entities"] == 101
    assert page["next_cursor"] == "t-1"
    assert api.requests[-1].url.params["status"] == "running"
    text = invoke(
        make_state(tmp_path, api), "model", "ab-test", "list", "gold.churn_model", "--env", "dev"
    )
    flat = _flat(text.stdout)
    assert "retention_jan running challenger 10%" in flat
    assert "winter ended" in flat
    assert "More results: lakana model ab-test list gold.churn_model --env dev --cursor t-1" in flat


def test_cli_show_prints_the_newest_sizes(tmp_path: Path) -> None:
    api = FakeApi()
    api.on("GET", f"{_TESTS}/retention_jan", json={**RUNNING, "hidden_tables": 2})
    result = invoke(
        make_state(tmp_path, api),
        "model",
        "ab-test",
        "show",
        "gold.churn_model",
        "retention_jan",
        "--env",
        "dev",
    )
    assert result.exit_code == 0, result.stderr
    text = _flat(result.stdout)
    assert "arms challenger 10%" in text
    assert f"started_commit {'a' * 40}" in text
    assert (
        "Group sizes of run 7d1b6f3a-0f2e-4c61-8f0a-2b3c4d5e6f70, recorded 2026-12-08T06:00:00Z:"
    ) in text
    assert "gold.churn_scores challenger 101 101" in text
    assert "gold.churn_scores champion 899 899" in text
    assert "The sizes of 2 prediction tables you may not read are left out." in result.stderr
    api.on("GET", f"{_TESTS}/winter", json={**ENDED, "hidden_tables": 1})
    ended = invoke(
        make_state(tmp_path, api),
        "model",
        "ab-test",
        "show",
        "gold.churn_model",
        "winter",
        "--env",
        "dev",
    )
    assert "No group sizes yet: no scoring run that you may see split by it." in ended.stdout
    assert "The sizes of 1 prediction table you may not read are left out." in ended.stderr
    as_json = invoke(
        make_state(tmp_path, api),
        "--output",
        "json",
        "model",
        "ab-test",
        "show",
        "gold.churn_model",
        "winter",
        "--env",
        "dev",
    )
    assert json.loads(as_json.stdout)["ended_at"] == "2026-12-01T12:00:00Z"
    api.on(
        "GET",
        f"{_TESTS}/spring",
        status=404,
        json={
            "detail": "gold.churn_model has no A/B test `spring` in dev.",
            "type": "NotFoundError",
            "code": "ab_test_not_found",
        },
    )
    missing = invoke(
        make_state(tmp_path, api),
        "model",
        "ab-test",
        "show",
        "gold.churn_model",
        "spring",
        "--env",
        "dev",
    )
    assert missing.exit_code == 6
    assert "gold.churn_model has no A/B test `spring` in dev." in missing.stderr


def test_cli_history_lists_every_change(tmp_path: Path) -> None:
    api = FakeApi()
    api.on("GET", f"{_TESTS}/retention_jan/history", json={"items": CHANGES, "next_cursor": "h-1"})
    result = invoke(
        make_state(tmp_path, api),
        "model",
        "ab-test",
        "history",
        "gold.churn_model",
        "retention_jan",
        "--env",
        "dev",
        "--limit",
        "2",
    )
    assert result.exit_code == 0, result.stderr
    text = _flat(result.stdout)
    assert "2026-12-08T12:00:00Z share_changed challenger 10% challenger 20% 10%" in text
    assert "2026-12-07T12:00:00Z started challenger 10% 10%" in text
    assert (
        "More results: lakana model ab-test history gold.churn_model retention_jan --env dev "
        "--limit 2 --cursor h-1"
    ) in text
    as_json = invoke(
        make_state(tmp_path, api),
        "--output",
        "json",
        "model",
        "ab-test",
        "history",
        "gold.churn_model",
        "retention_jan",
        "--env",
        "dev",
    )
    page = json.loads(as_json.stdout)
    assert [e["change"] for e in page["items"]] == ["share_changed", "started"]


def test_cli_run_list_prints_each_arm_and_the_hidden_tables(tmp_path: Path) -> None:
    api = FakeApi()
    api.on(
        "GET",
        f"{_TESTS}/retention_jan/runs",
        json={"items": RUNS, "next_cursor": "r-1", "hidden_tables": 1},
    )
    result = invoke(
        make_state(tmp_path, api),
        "model",
        "ab-test",
        "run",
        "list",
        "gold.churn_model",
        "retention_jan",
        "--env",
        "dev",
    )
    assert result.exit_code == 0, result.stderr
    text = _flat(result.stdout)
    assert "gold.churn_scores challenger 101 101" in text
    assert (
        "More results: lakana model ab-test run list gold.churn_model retention_jan --env dev "
        "--cursor r-1"
    ) in text
    assert "The sizes of 1 prediction table you may not read are left out." in result.stderr
    as_json = invoke(
        make_state(tmp_path, api),
        "--output",
        "json",
        "model",
        "ab-test",
        "run",
        "list",
        "gold.churn_model",
        "retention_jan",
        "--env",
        "dev",
    )
    page = json.loads(as_json.stdout)
    assert (page["hidden_tables"], len(page["items"])) == (1, 2)


def test_model_show_names_the_running_test(tmp_path: Path) -> None:
    api = FakeApi()
    api.on("GET", _CHURN, json=_MODEL)
    api.on("GET", _TESTS, json={"items": [RUNNING], "next_cursor": None})
    result = invoke(make_state(tmp_path, api), "model", "show", "gold.churn_model", "--env", "dev")
    assert result.exit_code == 0, result.stderr
    assert (
        "A/B test: retention_jan runs, challenger 10%, first started 2026-12-07T12:00:00Z."
        in result.stdout
    )
    assert api.requests[-1].url.params["status"] == "running"
    api.on("GET", _TESTS, json={"items": [], "next_cursor": None})
    quiet = invoke(make_state(tmp_path, api), "model", "show", "gold.churn_model", "--env", "dev")
    assert "A/B test" not in quiet.stdout
    as_json = invoke(
        make_state(tmp_path, api),
        "--output",
        "json",
        "model",
        "show",
        "gold.churn_model",
        "--env",
        "dev",
    )
    assert json.loads(as_json.stdout)["name"] == "churn_model"


def test_cli_says_nothing_of_hidden_tables_when_there_are_none(tmp_path: Path) -> None:
    api = FakeApi()
    api.on("GET", f"{_TESTS}/retention_jan", json=RUNNING)
    api.on(
        "GET",
        f"{_TESTS}/retention_jan/runs",
        json={"items": RUNS, "next_cursor": None, "hidden_tables": 0},
    )
    for argv in (
        ("show", "gold.churn_model", "retention_jan"),
        ("run", "list", "gold.churn_model", "retention_jan"),
    ):
        result = invoke(make_state(tmp_path, api), "model", "ab-test", *argv, "--env", "dev")
        assert result.exit_code == 0, result.stderr
        assert "left out" not in result.stderr
