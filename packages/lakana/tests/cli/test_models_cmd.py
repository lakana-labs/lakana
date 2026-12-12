"""Tests for `lakana model *`."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from conftest import FakeApi, invoke, make_state

_MODELS = "/api/v1/environments/dev/models"
_CHURN = "/api/v1/environments/dev/namespaces/gold/models/churn_model"
_MODEL: dict[str, Any] = {
    "name": "churn_model",
    "namespace": "gold",
    "uuid": "0b8f6c1e-3e1f-4d6a-9a43-5d4f6e1f2a10",
    "current_version": 2,
    "versions": 3,
    "latest_format": "pickle",
    "runs_code_versions": 1,
    "defined_by": {"repository": "analytics", "path": "assets/gold/churn_model.py"},
}
_VERSION: dict[str, Any] = {
    "version": 2,
    "manifest_sha256": "a" * 64,
    "size_bytes": 5,
    "file_count": 1,
    "is_directory": False,
    "task_run_id": None,
    "run_id": "7d1b6f3a-0f2e-4c61-8f0a-2b3c4d5e6f70",
    "project_version_id": None,
    "commit_sha": "c" * 40,
    "created_by": "etl",
    "created_at": "2026-12-05T12:00:00Z",
    "deleted_at": None,
    "deleted_by": None,
    "files": [{"path": "model.pkl", "size": 5, "sha256": "b" * 64}],
    "deleted_versions": [],
    "actions": [],
    "format": "pickle",
    "runs_code": True,
    "library": "scikit-learn",
    "library_version": "1.5.2",
    "model_class": "sklearn.linear_model.LogisticRegression",
    "features": [{"name": "tenure", "type": "long"}, {"name": "plan", "type": None}],
    "training_sets": [
        {
            "parameter": "train",
            "spine": "gold.churn_spine",
            "time": "as_of",
            "tables": [
                {
                    "table": "gold.customer_features",
                    "key": ["customer_id"],
                    "time": "day",
                    "columns": ["tenure", "plan"],
                }
            ],
        }
    ],
    "inputs": [],
    "restricted": ["gold.customer_features"],
    "params": {"C": 1.0},
    "metrics": {"auc": 0.91},
}


def _flat(text: str) -> str:
    """Join a table's wrapped lines into one line of words.

    Parameters
    ----------
    text
        The output.

    Returns
    -------
    str
        Its words, one space apart, without the lines of a table or a panel.
    """
    return " ".join(text.translate({ord(c): " " for c in "│┌┐└┘─┬┴├┤┼━┃┏┓┗┛┡┩╇"}).split())


def test_model_list_shows_formats_and_code_and_pages(tmp_path: Path) -> None:
    api = FakeApi()
    api.on("GET", _MODELS, json={"items": [_MODEL], "next_cursor": "next-1"})
    result = invoke(
        make_state(tmp_path, api), "model", "list", "--env", "dev", "--namespace", "gold"
    )
    assert result.exit_code == 0, result.stderr
    text = _flat(result.stdout)
    assert "churn_model" in text and "pickle" in text
    assert "analytics/assets/gold/churn_model.py" in text
    assert "More results: lakana model list --env dev --namespace gold --cursor next-1" in text
    assert api.requests[-1].url.params["namespace"] == "gold"
    as_json = invoke(make_state(tmp_path, api), "--output", "json", "model", "list", "--env", "dev")
    page = json.loads(as_json.stdout)
    assert (page["items"][0]["runs_code_versions"], page["next_cursor"]) == (1, "next-1")


def test_cli_model_list_search_and_drift_column(tmp_path: Path) -> None:
    api = FakeApi()
    drifting = {
        **_MODEL,
        "trained_at": "2026-12-10T06:00:00Z",
        "drift": {
            "state": "fired",
            "fired": 2,
            "checked_at": "2026-12-11T06:00:00Z",
            "run_id": None,
            "version": 7,
        },
    }
    quiet = {**_MODEL, "name": "price", "trained_at": None, "drift": None}
    api.on("GET", _MODELS, json={"items": [drifting, quiet], "next_cursor": "next-1"})
    result = invoke(make_state(tmp_path, api), "model", "list", "--env", "dev", "--search", "CHURN")
    assert result.exit_code == 0, result.stderr
    assert api.requests[-1].url.params["q"] == "CHURN"
    text = _flat(result.stdout)
    assert "drift" in text and "trained" in text
    assert "fired v7" in text
    assert "2026-12-10 06:00 UTC" in text
    assert "More results: lakana model list --env dev --search CHURN --cursor next-1" in text
    as_json = invoke(make_state(tmp_path, api), "--output", "json", "model", "list", "--env", "dev")
    first = json.loads(as_json.stdout)["items"][0]
    assert first["drift"]["version"] == 7
    assert first["trained_at"].startswith("2026-12-10T06:00:00")


@pytest.mark.parametrize(
    ("columns", "left_out"),
    [
        (200, None),
        (120, "defined in"),
        (100, "defined in, trained"),
        (82, "defined in, trained, drift"),
        (72, "defined in, trained, drift, runs_code"),
    ],
)
def test_cli_model_list_drops_the_new_columns_before_the_old_ones(
    tmp_path: Path, columns: int, left_out: str | None
) -> None:
    api = FakeApi()
    drifting = {
        **_MODEL,
        "trained_at": "2026-12-10T06:00:00Z",
        "drift": {"state": "fired", "fired": 2, "checked_at": "2026-12-11T06:00:00Z", "version": 7},
    }
    api.on("GET", _MODELS, json={"items": [drifting], "next_cursor": None})
    out = invoke(
        make_state(tmp_path, api), "model", "list", "--env", "dev", env={"COLUMNS": str(columns)}
    ).stdout
    hint = [line for line in out.splitlines() if line.startswith("Not shown")]
    if left_out is None:
        assert hint == []
    else:
        pronoun = "it" if "," not in left_out else "them"
        assert hint == [f"Not shown: {left_out}. Use --output json to see {pronoun}."]
    assert "churn_model" in out and "…" not in out


def test_model_lists_take_a_limit_up_to_1000(tmp_path: Path) -> None:
    api = FakeApi()
    api.on("GET", _MODELS, json={"items": [], "next_cursor": None})
    api.on("GET", f"{_CHURN}/versions", json={"items": [], "next_cursor": None})
    for command in (["model", "list"], ["model", "version", "list", "gold.churn_model"]):
        taken = invoke(make_state(tmp_path, api), *command, "--env", "dev", "--limit", "1000")
        assert taken.exit_code == 0, taken.stderr
        assert api.requests[-1].url.params["limit"] == "1000"
        refused = invoke(make_state(tmp_path, api), *command, "--env", "dev", "--limit", "1001")
        assert refused.exit_code == 2


def test_model_list_of_a_model_nobody_declares(tmp_path: Path) -> None:
    api = FakeApi()
    plain = {**_MODEL, "defined_by": None, "latest_format": None, "current_version": None}
    api.on("GET", _MODELS, json={"items": [plain], "next_cursor": None})
    result = invoke(make_state(tmp_path, api), "model", "list", "--env", "dev")
    assert result.exit_code == 0, result.stderr
    assert "More results" not in result.stdout
    api.on("GET", _MODELS, json={"items": [], "next_cursor": None})
    assert "(none)" in invoke(make_state(tmp_path, api), "model", "list", "--env", "dev").stdout


def test_model_show_shows_one_model(tmp_path: Path) -> None:
    api = FakeApi()
    drift = {"state": "ok", "fired": 0, "checked_at": "2026-12-11T06:00:00Z", "version": 2}
    api.on("GET", _CHURN, json={**_MODEL, "trained_at": "2026-12-10T06:00:00Z", "drift": drift})
    api.on("GET", f"{_CHURN}/ab-tests", json={"items": [], "next_cursor": None})
    result = invoke(make_state(tmp_path, api), "model", "show", "gold.churn_model", "--env", "dev")
    assert result.exit_code == 0, result.stderr
    text = _flat(result.stdout)
    assert "current_version 2" in text
    assert "latest_format pickle" in text
    assert "trained_at 2026-12-10T06:00:00" in text
    assert '"state": "ok"' in text and '"version": 2' in text


def test_cli_version_list_prints_the_page_as_json(tmp_path: Path) -> None:
    api = FakeApi()
    deleted = {
        **_VERSION,
        "version": 1,
        "deleted_at": "2026-12-06T12:00:00Z",
        "library": None,
        "library_version": None,
        "metrics": {},
    }
    api.on("GET", f"{_CHURN}/versions", json={"items": [_VERSION, deleted], "next_cursor": "v-1"})
    result = invoke(
        make_state(tmp_path, api), "model", "version", "list", "gold.churn_model", "--env", "dev"
    )
    assert result.exit_code == 0, result.stderr
    text = _flat(result.stdout)
    assert "scikit-learn 1.5.2" in text
    assert "auc=0.91" in text
    assert "2026-12-06T12:00:00Z" in text
    assert "More results: lakana model version list gold.churn_model --env dev --cursor v-1" in text
    as_json = invoke(
        make_state(tmp_path, api),
        "--output",
        "json",
        "model",
        "version",
        "list",
        "gold.churn_model",
        "--env",
        "dev",
    )
    page = json.loads(as_json.stdout)
    assert [v["format"] for v in page["items"]] == ["pickle", "pickle"]
    assert page["next_cursor"] == "v-1"


def test_model_version_show_shows_what_it_was_trained_on(tmp_path: Path) -> None:
    api = FakeApi()
    api.on("GET", f"{_CHURN}/versions/current", json=_VERSION)
    api.on("GET", f"{_CHURN}/versions/2", json={**_VERSION, "training_sets": []})
    result = invoke(
        make_state(tmp_path, api), "model", "version", "show", "gold.churn_model", "--env", "dev"
    )
    assert result.exit_code == 0, result.stderr
    text = _flat(result.stdout)
    assert "tenure (long), plan" in text
    assert "train: gold.churn_spine with gold.customer_features" in text
    assert "C=1.0" in text and "auc=0.91" in text
    assert "runs_code True" in text
    numbered = invoke(
        make_state(tmp_path, api),
        "model",
        "version",
        "show",
        "gold.churn_model",
        "2",
        "--env",
        "dev",
    )
    assert numbered.exit_code == 0, numbered.stderr
    assert api.requests[-1].url.path == f"{_CHURN}/versions/2"
    as_json = invoke(
        make_state(tmp_path, api),
        "--output",
        "json",
        "model",
        "version",
        "show",
        "gold.churn_model",
        "--env",
        "dev",
    )
    assert json.loads(as_json.stdout)["features"][0] == {"name": "tenure", "type": "long"}


_POINTER: dict[str, Any] = {
    "pointer": "champion",
    "version": 2,
    "set_at": "2026-12-07T12:00:00Z",
    "commit_sha": "d" * 40,
    "deployed_by": "ana",
    "project_version_id": "5c1f2a3b-0000-4000-8000-000000000001",
}
_MOVES: list[dict[str, Any]] = [
    {
        "pointer": "champion",
        "from": 1,
        "to": 2,
        "change": "moved",
        "at": "2026-12-07T12:00:00Z",
        "commit_sha": "d" * 40,
        "deployed_by": "ana",
        "project_version_id": None,
    },
    {
        "pointer": "champion",
        "from": None,
        "to": 1,
        "change": "set",
        "at": "2026-12-06T12:00:00Z",
        "commit_sha": "e" * 40,
        "deployed_by": None,
        "project_version_id": None,
    },
]


def test_cli_pointer_list_shows_each_pointer_and_pages(tmp_path: Path) -> None:
    api = FakeApi()
    api.on("GET", f"{_CHURN}/pointers", json={"items": [_POINTER], "next_cursor": "p-1"})
    result = invoke(
        make_state(tmp_path, api), "model", "pointer", "list", "gold.churn_model", "--env", "dev"
    )
    assert result.exit_code == 0, result.stderr
    text = _flat(result.stdout)
    assert "champion 2 2026-12-07T12:00:00Z" in text
    assert "d" * 40 in text and "ana" in text
    assert "More results: lakana model pointer list gold.churn_model --env dev --cursor p-1" in text
    as_json = invoke(
        make_state(tmp_path, api),
        "--output",
        "json",
        "model",
        "pointer",
        "list",
        "gold.churn_model",
        "--env",
        "dev",
    )
    page = json.loads(as_json.stdout)
    assert (page["items"][0]["pointer"], page["next_cursor"]) == ("champion", "p-1")
    assert page["items"][0]["version_record"] is None


def test_cli_pointer_get_prints_version_and_commit(tmp_path: Path) -> None:
    api = FakeApi()
    api.on("GET", f"{_CHURN}/pointers/champion", json={**_POINTER, "version_record": _VERSION})
    result = invoke(
        make_state(tmp_path, api),
        "model",
        "pointer",
        "show",
        "gold.churn_model",
        "champion",
        "--env",
        "dev",
    )
    assert result.exit_code == 0, result.stderr
    text = _flat(result.stdout)
    assert "version 2" in text
    assert f"commit_sha {'d' * 40}" in text
    assert "deployed_by ana" in text
    assert "auc=0.91" in text and "runs_code True" in text
    as_json = invoke(
        make_state(tmp_path, api),
        "--output",
        "json",
        "model",
        "pointer",
        "show",
        "gold.churn_model",
        "champion",
        "--env",
        "dev",
    )
    body = json.loads(as_json.stdout)
    assert (body["version"], body["version_record"]["format"]) == (2, "pickle")
    api.on(
        "GET",
        f"{_CHURN}/pointers/shadow",
        status=404,
        json={
            "detail": "gold.churn_model has no pointer `shadow` in dev.",
            "type": "NotFoundError",
            "code": "model_pointer_not_found",
        },
    )
    missing = invoke(
        make_state(tmp_path, api),
        "model",
        "pointer",
        "show",
        "gold.churn_model",
        "shadow",
        "--env",
        "dev",
    )
    assert missing.exit_code == 6
    assert "gold.churn_model has no pointer `shadow` in dev." in missing.stderr


def test_cli_pointer_history_lists_every_move(tmp_path: Path) -> None:
    api = FakeApi()
    api.on(
        "GET", f"{_CHURN}/pointers/champion/history", json={"items": _MOVES, "next_cursor": "h-1"}
    )
    result = invoke(
        make_state(tmp_path, api),
        "model",
        "pointer",
        "history",
        "gold.churn_model",
        "champion",
        "--env",
        "dev",
        "--limit",
        "2",
    )
    assert result.exit_code == 0, result.stderr
    text = _flat(result.stdout)
    assert "2026-12-07T12:00:00Z moved 1 2" in text
    assert "2026-12-06T12:00:00Z set 1" in text
    assert (
        "More results: lakana model pointer history gold.churn_model champion --env dev "
        "--limit 2 --cursor h-1"
    ) in text
    assert api.requests[-1].url.params["limit"] == "2"
    as_json = invoke(
        make_state(tmp_path, api),
        "--output",
        "json",
        "model",
        "pointer",
        "history",
        "gold.churn_model",
        "champion",
        "--env",
        "dev",
    )
    page = json.loads(as_json.stdout)
    assert [(m["from"], m["to"], m["change"]) for m in page["items"]] == [
        (1, 2, "moved"),
        (None, 1, "set"),
    ]
    assert page["next_cursor"] == "h-1"


def test_cli_version_list_shows_pointers(tmp_path: Path) -> None:
    api = FakeApi()
    older = {**_VERSION, "version": 1, "pointers": ["challenger", "shadow"]}
    api.on(
        "GET",
        f"{_CHURN}/versions",
        json={"items": [{**_VERSION, "pointers": ["champion"]}, older], "next_cursor": None},
    )
    result = invoke(
        make_state(tmp_path, api), "model", "version", "list", "gold.churn_model", "--env", "dev"
    )
    assert result.exit_code == 0, result.stderr
    text = _flat(result.stdout)
    assert "pointers" in text
    assert "2 champion" in text
    assert "1 challenger, shadow" in text
    api.on("GET", _CHURN, json={**_MODEL, "pointers": {"champion": 2}})
    shown = invoke(make_state(tmp_path, api), "model", "show", "gold.churn_model", "--env", "dev")
    assert '"champion": 2' in _flat(shown.stdout)
