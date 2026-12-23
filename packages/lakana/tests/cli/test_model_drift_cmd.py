"""`lakana model drift list`, `lakana model profile show` and the drift line (#341)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from conftest import FakeApi, invoke, make_state
from test_models_cmd import _CHURN, _VERSION, _flat
from test_table_profile_cmd import _AMOUNT

_FIRED: dict[str, Any] = {
    "id": "r1",
    "version": 2,
    "pointer": "champion",
    "run_id": "7d1b6f3a-0f2e-4c61-8f0a-2b3c4d5e6f70",
    "kind": "feature",
    "column": "tenure",
    "segment": None,
    "state": "fired",
    "measure": "psi",
    "observed": {"measure": "psi", "psi": 3.14159, "null_rate": 0.0},
    "band": {"threshold": 0.2, "null_rate": 0.0, "reference": "training"},
    "alert": "gold.churn_model version 2 (champion): feature tenure drifted from its training data",
    "table": "gold.churn_scores",
    "scoring_set": "customers",
    "snapshots": {"gold.customers": 21},
    "observed_at": "2026-12-10T06:00:00Z",
}
_NULLS: dict[str, Any] = {
    **_FIRED,
    "id": "r2",
    "kind": "prediction",
    "column": "q50",
    "segment": {"horizon": 3},
    "measure": "null_rate",
    "observed": {"measure": "null_rate", "psi": None, "null_rate": 0.25},
    "alert": None,
    "state": "ok",
}
_UNJUDGED: dict[str, Any] = {
    **_FIRED,
    "id": "r3",
    "column": "plan",
    "state": "no_metrics",
    "measure": None,
    "observed": {"reason": "no_training_profile"},
    "band": None,
    "alert": None,
}
_EMPTY: dict[str, Any] = {**_UNJUDGED, "id": "r4", "column": "x", "observed": None}
_PROFILE: dict[str, Any] = {
    "version": 2,
    "state": "ready",
    "profiled_at": "2026-12-09T06:00:00Z",
    "training_sets": [
        {"parameter": "train", "rows": 1500, "sampled": None, "columns": [_AMOUNT]},
        {"parameter": "recent", "rows": 9, "sampled": 5, "columns": []},
        {"parameter": "broken", "rows": None, "sampled": None, "columns": []},
    ],
}
_WIDE = {"COLUMNS": "250"}


def test_cli_drift_list_prints_the_page_as_json(tmp_path: Path) -> None:
    api = FakeApi()
    api.on("GET", f"{_CHURN}/drift", json={"items": [_FIRED], "next_cursor": "c2"})

    result = invoke(
        make_state(tmp_path, api),
        "--output",
        "json",
        "model",
        "drift",
        "list",
        "gold.churn_model",
        "--env",
        "dev",
        "--version",
        "2",
        "--kind",
        "feature",
        "--column",
        "tenure",
        "--state",
        "fired",
        "--run",
        "7d1b6f3a-0f2e-4c61-8f0a-2b3c4d5e6f70",
        "--days",
        "7",
        "--limit",
        "1",
    )

    assert result.exit_code == 0, result.stderr
    shown = json.loads(result.stdout)
    assert shown["next_cursor"] == "c2"
    assert shown["items"][0]["alert"] == _FIRED["alert"]
    assert dict(api.requests[-1].url.params) == {
        "version": "2",
        "kind": "feature",
        "column": "tenure",
        "state": "fired",
        "run_id": "7d1b6f3a-0f2e-4c61-8f0a-2b3c4d5e6f70",
        "days": "7",
        "limit": "1",
    }
    assert "--cursor c2" in result.stderr and "--state fired" in result.stderr


def test_cli_drift_list_prints_one_line_per_result(tmp_path: Path) -> None:
    api = FakeApi()
    page = {"items": [_FIRED, _NULLS, _UNJUDGED, _EMPTY], "next_cursor": None}
    api.on("GET", f"{_CHURN}/drift", json=page)

    result = invoke(
        make_state(tmp_path, api),
        "model",
        "drift",
        "list",
        "gold.churn_model",
        "--env",
        "dev",
        env=_WIDE,
    )

    assert result.exit_code == 0, result.stderr
    text = _flat(result.stdout)
    assert "fired 2 champion feature tenure PSI 3.14 gold.churn_model version 2" in text
    assert "ok 2 champion prediction q50 horizon=3 null rate 25.0 %" in text
    assert "no_metrics 2 champion feature plan no_training_profile" in text


def test_cli_drift_list_says_when_there_is_none(tmp_path: Path) -> None:
    api = FakeApi()
    api.on("GET", f"{_CHURN}/drift", json={"items": [], "next_cursor": None})

    result = invoke(
        make_state(tmp_path, api), "model", "drift", "list", "gold.churn_model", "--env", "dev"
    )

    assert result.exit_code == 0, result.stderr
    assert _flat(result.stdout) == (
        "No drift results of gold.churn_model in this period. A model's versions are judged "
        "each time an asset scores with them."
    )


def test_cli_profile_show_defaults_to_the_newest_version(tmp_path: Path) -> None:
    api = FakeApi()
    api.on("GET", f"{_CHURN}/versions/current/profile", json=_PROFILE)
    api.on("GET", f"{_CHURN}/versions/1/profile", json={**_PROFILE, "version": 1})

    result = invoke(
        make_state(tmp_path, api),
        "model",
        "profile",
        "show",
        "gold.churn_model",
        "--env",
        "dev",
        env=_WIDE,
    )

    assert result.exit_code == 0, result.stderr
    text = _flat(result.stdout)
    assert "Version 2, profiled 2026-12-09 06:00 UTC." in text
    assert "Training set train: 1500 rows, every row read." in text
    assert "amount number 1500 2.0 % median 50, p10" in text
    assert "Training set recent: 9 rows, values from 5." in text
    assert "Training set broken: the stored profile cannot be read." in text
    as_json = invoke(
        make_state(tmp_path, api),
        "--output",
        "json",
        "model",
        "profile",
        "show",
        "gold.churn_model",
        "--version",
        "1",
        "--env",
        "dev",
    )
    assert as_json.exit_code == 0, as_json.stderr
    assert json.loads(as_json.stdout)["version"] == 1
    assert api.requests[-1].url.path == f"{_CHURN}/versions/1/profile"


def test_cli_profile_show_says_what_each_state_means(tmp_path: Path) -> None:
    api = FakeApi()
    words = {
        "none": "Version 2 has no training profile: it was trained before Lakana kept them.",
        "due": "Version 2's training profile is still being made.",
        "failed": "Version 2's training profile could not be made; its features are not judged.",
        "ready": "Version 2.",
    }
    for state, expected in words.items():
        body = {**_PROFILE, "state": state, "profiled_at": None, "training_sets": []}
        api.on("GET", f"{_CHURN}/versions/current/profile", json=body)
        result = invoke(
            make_state(tmp_path, api),
            "model",
            "profile",
            "show",
            "gold.churn_model",
            "--env",
            "dev",
        )
        assert result.exit_code == 0, result.stderr
        assert _flat(result.stdout).startswith(expected), state


def test_version_show_prints_a_drift_line(tmp_path: Path) -> None:
    api = FakeApi()
    summary = {
        "state": "fired",
        "fired": 2,
        "checked_at": "2026-12-10T06:00:00Z",
        "run_id": "run-9",
    }
    api.on("GET", f"{_CHURN}/versions/2", json={**_VERSION, "drift": summary})
    api.on("GET", f"{_CHURN}/versions/1", json={**_VERSION, "version": 1, "drift": None})
    quiet = {**summary, "state": "ok", "fired": 0, "run_id": None}
    api.on("GET", f"{_CHURN}/versions/3", json={**_VERSION, "version": 3, "drift": quiet})

    def shown(number: str) -> str:
        result = invoke(
            make_state(tmp_path, api),
            "model",
            "version",
            "show",
            "gold.churn_model",
            number,
            "--env",
            "dev",
            env=_WIDE,
        )
        assert result.exit_code == 0, result.stderr
        return _flat(result.stdout)

    assert "drift fired, 2 column(s) fired in run run-9, 2026-12-10 06:00 UTC" in shown("2")
    assert "drift no drift results yet" in shown("1")
    assert "drift ok, 2026-12-10 06:00 UTC" in shown("3")
