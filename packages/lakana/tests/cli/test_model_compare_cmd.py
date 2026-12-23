"""Tests for `lakana model compare`: versions side by side and their outcome tables."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from conftest import FakeApi, invoke, make_state
from typer.testing import Result

_CHURN = "/api/v1/environments/dev/namespaces/gold/models/churn_model"
_METRICS_TABLE: dict[str, Any] = {
    "table": "gold.churn_comparison",
    "kind": "metrics",
    "by": ["model_version", "model_pointer"],
    "columns": ["model_version", "model_pointer", "metric", "value"],
}
_GROUPS_TABLE: dict[str, Any] = {
    "table": "gold.churn_ab_result",
    "kind": "groups",
    "by": ["ab_group"],
    "columns": ["ab_group", "rows", "estimate"],
}


def _version(
    number: int,
    metrics: dict[str, float],
    *,
    pointers: tuple[str, ...] = (),
    deleted_at: str | None = None,
) -> dict[str, Any]:
    """Build a model version as the server sends it.

    Parameters
    ----------
    number
        The version's number.
    metrics
        Its metrics.
    pointers
        The pointers that name it.
    deleted_at
        When it was deleted, if it was.

    Returns
    -------
    dict
        The version's JSON body.
    """
    return {
        "version": number,
        "manifest_sha256": "a" * 64,
        "size_bytes": 5,
        "file_count": 1,
        "is_directory": False,
        "task_run_id": None,
        "run_id": None,
        "project_version_id": None,
        "commit_sha": "c" * 40,
        "created_by": "etl",
        "created_at": f"2026-12-0{number % 9 + 1}T12:00:00Z",
        "deleted_at": deleted_at,
        "deleted_by": None if deleted_at is None else "ana",
        "files": [{"path": "model.skops", "size": 5, "sha256": "b" * 64}],
        "deleted_versions": [],
        "actions": [],
        "format": "skops",
        "runs_code": False,
        "params": {},
        "metrics": metrics,
        "pointers": list(pointers),
    }


def _pointer(name: str, version: int) -> dict[str, Any]:
    """Build a pointer as the server lists it.

    Parameters
    ----------
    name
        The pointer's name.
    version
        The version it names.

    Returns
    -------
    dict
        The pointer's JSON body.
    """
    return {
        "pointer": name,
        "version": version,
        "set_at": "2026-12-07T12:00:00Z",
        "commit_sha": "d" * 40,
        "deployed_by": "ana",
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
        Its words, one space apart, without the lines of a table.
    """
    return " ".join(text.translate({ord(c): " " for c in "│┌┐└┘─┬┴├┤┼━┃┏┓┗┛┡┩╇┳"}).split())


def _api(
    *,
    pointers: list[dict[str, Any]],
    versions: list[dict[str, Any]],
    comparisons: list[dict[str, Any]] | None = None,
    truncated: bool = False,
) -> FakeApi:
    """Build a fake server that holds one model.

    Parameters
    ----------
    pointers
        The pointers that stand on it.
    versions
        Its versions, newest first, as the list answers them.
    comparisons
        Its comparison tables.
    truncated
        Whether the comparisons search was cut.

    Returns
    -------
    FakeApi
        The fake.
    """
    api = FakeApi()
    api.on("GET", f"{_CHURN}/pointers", json={"items": pointers, "next_cursor": None})
    api.on("GET", f"{_CHURN}/versions", json={"items": versions, "next_cursor": None})
    for version in versions:
        api.on("GET", f"{_CHURN}/versions/{version['version']}", json=version)
    api.on(
        "GET",
        f"{_CHURN}/comparisons",
        json={"items": comparisons or [], "next_cursor": None, "truncated": truncated},
    )
    return api


def _compare(tmp_path: Path, api: FakeApi, *args: str) -> Result:
    """Run `lakana model compare` in dev against a fake server.

    Parameters
    ----------
    tmp_path
        Pytest's per-test directory.
    api
        The fake server.
    *args
        The command line after `model compare`, or with `--output json` first.

    Returns
    -------
    Result
        The run.
    """
    if args[:2] == ("--output", "json"):
        line = [*args[:2], "model", "compare", *args[2:]]
    else:
        line = ["model", "compare", *args]
    return invoke(make_state(tmp_path, api), *line, "--env", "dev")


_CHAMPION_AND_CHALLENGER: dict[str, Any] = {
    "pointers": [_pointer("challenger", 4), _pointer("champion", 3)],
    "versions": [
        _version(4, {"auc": 0.83}, pointers=("challenger",)),
        _version(3, {"auc": 0.81, "log_loss": 0.42}, pointers=("champion",)),
    ],
}


def test_model_compare_defaults_to_champion_and_challenger(tmp_path: Path) -> None:
    api = _api(**_CHAMPION_AND_CHALLENGER)
    result = _compare(tmp_path, api, "gold.churn_model")
    assert result.exit_code == 0, result.stderr
    out = _flat(result.stdout)
    assert out.startswith("metric version 3 (champion) version 4 (challenger)")
    assert "auc 0.81 0.83" in out
    assert "log_loss 0.42 No outcome" in out  # an empty cell for version 4


def test_model_compare_defaults_to_the_two_newest_without_pointers(tmp_path: Path) -> None:
    api = _api(
        pointers=[],
        versions=[
            _version(5, {"auc": 0.9}),
            _version(4, {"auc": 0.8}, deleted_at="2026-12-08T12:00:00Z"),
            _version(3, {"auc": 0.7}),
        ],
    )
    result = _compare(tmp_path, api, "gold.churn_model")
    assert result.exit_code == 0, result.stderr
    out = _flat(result.stdout)
    assert out.startswith("metric version 3 version 5")
    assert "auc 0.7 0.9" in out


def test_model_compare_fills_up_from_the_newest_beside_a_lone_champion(tmp_path: Path) -> None:
    api = _api(
        pointers=[_pointer("champion", 2), _pointer("shadow", 1)],
        versions=[
            _version(3, {"auc": 0.9}),
            _version(2, {"auc": 0.8}, pointers=("champion",)),
            _version(1, {"auc": 0.7}, pointers=("shadow",)),
        ],
    )
    result = _compare(tmp_path, api, "gold.churn_model")
    assert result.exit_code == 0, result.stderr
    assert _flat(result.stdout).startswith("metric version 2 (champion) version 3")


def test_model_compare_takes_versions_in_the_order_given(tmp_path: Path) -> None:
    api = _api(
        pointers=[],
        versions=[_version(7, {"auc": 0.9}), _version(2, {"auc": 0.6}, pointers=("champion",))],
    )
    result = _compare(tmp_path, api, "gold.churn_model", "7", "2", "7")
    assert result.exit_code == 0, result.stderr
    assert _flat(result.stdout).startswith("metric version 7 version 2 (champion)")
    asked = [r.url.path for r in api.requests if "/versions" in r.url.path]
    assert asked == [f"{_CHURN}/versions/7", f"{_CHURN}/versions/2"]


def test_model_compare_refuses_more_than_ten_versions(tmp_path: Path) -> None:
    api = FakeApi()
    numbers = [str(n) for n in range(1, 12)]
    result = _compare(tmp_path, api, "gold.churn_model", *numbers)
    assert result.exit_code == 2
    assert result.stderr.strip() == "Error: Compare at most 10 versions at a time."
    assert api.requests == []


def test_model_compare_with_one_version_says_how_to_get_another(tmp_path: Path) -> None:
    api = _api(pointers=[], versions=[_version(1, {"auc": 0.8})])
    result = _compare(tmp_path, api, "gold.churn_model")
    assert result.exit_code == 0, result.stderr
    assert _flat(result.stdout).startswith("metric version 1 auc 0.8")
    assert result.stderr == "gold.churn_model has one version; train it again to compare two.\n"


def test_model_compare_without_a_version_says_how_to_make_one(tmp_path: Path) -> None:
    api = _api(pointers=[], versions=[])
    result = _compare(tmp_path, api, "gold.churn_model")
    assert result.exit_code == 6
    assert result.stderr.strip() == (
        "Error: gold.churn_model has no version yet; run the asset that trains it."
    )


def test_model_compare_leaves_a_metric_a_version_lacks_empty(tmp_path: Path) -> None:
    api = _api(
        pointers=[],
        versions=[_version(2, {"rmse": 1.5}), _version(1, {"auc": 0.8})],
    )
    result = _compare(tmp_path, api, "gold.churn_model")
    assert result.exit_code == 0, result.stderr
    lines = [line for line in result.stdout.splitlines() if "auc" in line or "rmse" in line]
    cells = [[cell.strip() for cell in line.split("│")[1:-1]] for line in lines]
    assert cells == [["auc", "0.8", ""], ["rmse", "", "1.5"]]


def test_model_compare_escapes_metric_names(tmp_path: Path) -> None:
    api = _api(pointers=[], versions=[_version(2, {"a\x1b[31m": 1.0}), _version(1, {})])
    result = _compare(tmp_path, api, "gold.churn_model")
    assert result.exit_code == 0, result.stderr
    assert "\x1b" not in result.stdout
    assert "a\\x1b[31m" in result.stdout


def test_model_compare_marks_a_deleted_version(tmp_path: Path) -> None:
    api = _api(
        pointers=[],
        versions=[
            _version(3, {"auc": 0.9}),
            _version(2, {"auc": 0.8}, deleted_at="2026-12-08T12:00:00Z"),
        ],
    )
    result = _compare(tmp_path, api, "gold.churn_model", "2", "3")
    assert result.exit_code == 0, result.stderr
    assert _flat(result.stdout).startswith("metric version 2 (deleted) version 3")


_REFUSAL = {
    "detail": "'ana' may not READ_TABLE this.",
    "type": "PermissionDenied",
    "code": "permission_denied",
}
"""The server's answer to a reader without READ_TABLE on a model's name, whether or not the model
exists: the name is checked before anything is looked up, and the text names neither."""


@pytest.mark.parametrize("output", [[], ["--output", "json"]], ids=["table", "json"])
@pytest.mark.parametrize("named", [[], ["3", "4"]], ids=["default", "named"])
def test_model_compare_refused_alike_for_a_missing_and_an_unreadable_model(
    tmp_path: Path, output: list[str], named: list[str]
) -> None:
    first = "versions/3" if named else "pointers"
    # The unreadable model exists: every route behind the refused one would answer with its
    # data, so a second request, or a different word for it, changes the output.
    unreadable = _api(**_CHAMPION_AND_CHALLENGER, comparisons=[_METRICS_TABLE])
    unreadable.on("GET", f"{_CHURN}/{first}", status=403, json=_REFUSAL)
    # The missing one has nothing behind the refusal.
    missing_model = "/api/v1/environments/dev/namespaces/gold/models/nope_model"
    missing = FakeApi()
    missing.on("GET", f"{missing_model}/{first}", status=403, json=_REFUSAL)
    answers = []
    for api, name in ((unreadable, "gold.churn_model"), (missing, "gold.nope_model")):
        result = _compare(tmp_path, api, *output, name, *named)
        requests = [r.url.path.replace("nope_model", "churn_model") for r in api.requests]
        answers.append((result.exit_code, result.stdout, result.stderr, requests))
    assert answers[0] == answers[1]
    exit_code, stdout, stderr, requests = answers[0]
    assert (exit_code, stdout, requests) == (5, "", [f"{_CHURN}/{first}"])
    if output:
        assert json.loads(stderr) == {
            "error": {
                "type": "PermissionDenied",
                "message": "'ana' may not READ_TABLE this.",
                "code": "permission_denied",
            }
        }
    else:
        assert stderr == "Error: 'ana' may not READ_TABLE this.\n"


def test_model_compare_a_missing_version_names_the_next_step(tmp_path: Path) -> None:
    api = _api(pointers=[], versions=[_version(1, {})])
    api.on(
        "GET",
        f"{_CHURN}/versions/9",
        status=404,
        json={"detail": "gold.churn_model has no version 9.", "type": "NotFoundError"},
    )
    result = _compare(tmp_path, api, "gold.churn_model", "9")
    assert result.exit_code == 6
    assert _flat(result.stderr) == (
        "Error: gold.churn_model has no version 9. List its versions with: lakana model "
        "version list gold.churn_model --env dev"
    )


def test_model_compare_lists_outcome_tables_with_the_command_to_read_them(
    tmp_path: Path,
) -> None:
    api = _api(**_CHAMPION_AND_CHALLENGER, comparisons=[_GROUPS_TABLE, _METRICS_TABLE])
    result = _compare(tmp_path, api, "gold.churn_model")
    assert result.exit_code == 0, result.stderr
    tail = result.stdout[result.stdout.index("Outcome comparisons:") :]
    assert tail == (
        "Outcome comparisons:\n"
        "  gold.churn_ab_result  groups by ab_group\n"
        "    lakana table preview gold.churn_ab_result --env dev\n"
        "  gold.churn_comparison  metrics by model_version, model_pointer\n"
        "    lakana table preview gold.churn_comparison --env dev\n"
    )
    assert result.stderr == ""


def test_model_compare_reads_every_page_of_outcome_tables(tmp_path: Path) -> None:
    api = _api(**_CHAMPION_AND_CHALLENGER)

    def pages(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("cursor") == "c-1":
            body = {"items": [_METRICS_TABLE], "next_cursor": None, "truncated": False}
        else:
            body = {"items": [_GROUPS_TABLE], "next_cursor": "c-1", "truncated": False}
        return httpx.Response(200, json=body)

    api.routes["GET", f"{_CHURN}/comparisons"] = pages
    result = _compare(tmp_path, api, "--output", "json", "gold.churn_model")
    assert result.exit_code == 0, result.stderr
    tables = [c["table"] for c in json.loads(result.stdout)["comparisons"]]
    assert tables == ["gold.churn_ab_result", "gold.churn_comparison"]


def test_model_compare_says_when_the_list_was_cut(tmp_path: Path) -> None:
    api = _api(**_CHAMPION_AND_CHALLENGER, comparisons=[_METRICS_TABLE], truncated=True)
    result = _compare(tmp_path, api, "gold.churn_model")
    assert result.exit_code == 0, result.stderr
    assert result.stderr == (
        "The search for comparison tables stopped at its limit; more may lie further downstream.\n"
    )


def test_model_compare_with_no_outcome_table_says_how_to_make_one(tmp_path: Path) -> None:
    api = _api(**_CHAMPION_AND_CHALLENGER)
    result = _compare(tmp_path, api, "gold.churn_model")
    assert result.exit_code == 0, result.stderr
    assert result.stdout.endswith(
        "\nNo outcome comparison yet: an asset that writes lakana.compare or "
        "lakana.compare_groups output adds one.\n"
    )


def test_model_compare_prints_one_object_as_json(tmp_path: Path) -> None:
    api = _api(**_CHAMPION_AND_CHALLENGER, comparisons=[_METRICS_TABLE])
    result = _compare(tmp_path, api, "--output", "json", "gold.churn_model")
    assert result.exit_code == 0, result.stderr
    body = json.loads(result.stdout)
    assert list(body) == ["versions", "comparisons", "comparisons_truncated"]
    assert [v["artifact"]["version"] for v in body["versions"]] == [3, 4]
    assert body["versions"][0]["metrics"] == {"auc": 0.81, "log_loss": 0.42}
    assert body["comparisons"] == [_METRICS_TABLE]
    assert body["comparisons_truncated"] is False
    assert result.stderr == ""


def test_model_compare_shows_an_unknown_comparison_kind_as_sent(tmp_path: Path) -> None:
    odd = {"table": "gold.x", "kind": "forecast", "by": ["day"], "columns": ["day"]}
    bare = {"table": "gold.y", "kind": "metrics", "by": [], "columns": ["metric"]}
    api = _api(**_CHAMPION_AND_CHALLENGER, comparisons=[odd, bare])
    result = _compare(tmp_path, api, "gold.churn_model")
    assert result.exit_code == 0, result.stderr
    assert "  gold.x  forecast by day\n" in result.stdout
    assert "  gold.y  metrics\n" in result.stdout


def test_model_compare_escapes_a_table_name_in_its_command(tmp_path: Path) -> None:
    odd = {**_METRICS_TABLE, "table": "gold.odd name\x1b[2J"}
    api = _api(**_CHAMPION_AND_CHALLENGER, comparisons=[odd])
    result = _compare(tmp_path, api, "gold.churn_model")
    assert result.exit_code == 0, result.stderr
    assert "\x1b" not in result.stdout
    assert "    lakana table preview 'gold.odd name\\x1b[2J' --env dev\n" in result.stdout


def test_model_compare_takes_one_version_once_when_both_pointers_name_it(tmp_path: Path) -> None:
    api = _api(
        pointers=[_pointer("challenger", 3), _pointer("champion", 3)],
        versions=[
            _version(4, {"auc": 0.9}),
            _version(3, {"auc": 0.8}, pointers=("champion", "challenger")),
        ],
    )
    result = _compare(tmp_path, api, "gold.churn_model")
    assert result.exit_code == 0, result.stderr
    assert _flat(result.stdout).startswith("metric version 3 (champion, challenger) version 4")


def test_model_compare_with_one_live_version_says_how_many_were_deleted(tmp_path: Path) -> None:
    gone = "2026-12-08T12:00:00Z"
    api = _api(
        pointers=[],
        versions=[
            _version(3, {"auc": 0.9}, deleted_at=gone),
            _version(2, {"auc": 0.8}),
            _version(1, {"auc": 0.7}, deleted_at=gone),
        ],
    )
    result = _compare(tmp_path, api, "gold.churn_model")
    assert result.exit_code == 0, result.stderr
    assert _flat(result.stdout).startswith("metric version 2 auc 0.8")
    assert result.stderr == (
        "gold.churn_model has one live version (2 versions were deleted); train it again to "
        "compare two.\n"
    )


def test_model_compare_without_a_live_version_says_they_were_deleted(tmp_path: Path) -> None:
    api = _api(pointers=[], versions=[_version(1, {"auc": 0.7}, deleted_at="2026-12-08T12:00:00Z")])
    result = _compare(tmp_path, api, "gold.churn_model")
    assert result.exit_code == 6
    assert _flat(result.stderr) == (
        "Error: gold.churn_model has no live version: 1 version was deleted; run the asset that "
        "trains it to store a new one."
    )


def test_model_compare_does_not_call_a_deleted_pointer_version_live(tmp_path: Path) -> None:
    gone = "2026-12-08T12:00:00Z"
    api = _api(
        pointers=[_pointer("champion", 2)],
        versions=[
            _version(2, {"auc": 0.8}, pointers=("champion",), deleted_at=gone),
            _version(1, {"auc": 0.7}, deleted_at=gone),
        ],
    )
    result = _compare(tmp_path, api, "gold.churn_model")
    assert result.exit_code == 0, result.stderr
    assert _flat(result.stdout).startswith("metric version 2 (champion, deleted) auc 0.8")
    assert result.stderr == (
        "gold.churn_model has no live version: 2 versions were deleted; run the asset that "
        "trains it to store a new one.\n"
    )


_BUSY = {
    "detail": "The lineage graph is busy; try again in a minute.",
    "type": "GraphBusyError",
    "code": "graph_busy",
}


def test_model_compare_keeps_the_versions_when_the_outcome_tables_cannot_be_listed(
    tmp_path: Path,
) -> None:
    api = _api(**_CHAMPION_AND_CHALLENGER)
    api.on("GET", f"{_CHURN}/comparisons", status=503, json=_BUSY)
    result = _compare(tmp_path, api, "gold.churn_model")
    assert result.exit_code == 11
    out = _flat(result.stdout)
    assert out == ("metric version 3 (champion) version 4 (challenger) auc 0.81 0.83 log_loss 0.42")
    assert _flat(result.stderr) == _flat(
        "The outcome comparison tables could not be listed; the versions above are complete. "
        "Run the command again later to list them.\n"
        "Error: The lineage graph is busy; try again in a minute."
    )


def test_model_compare_as_json_has_no_outcome_tables_when_they_cannot_be_listed(
    tmp_path: Path,
) -> None:
    api = _api(**_CHAMPION_AND_CHALLENGER)
    api.on("GET", f"{_CHURN}/comparisons", status=503, json=_BUSY)
    result = _compare(tmp_path, api, "--output", "json", "gold.churn_model")
    assert result.exit_code == 11
    body = json.loads(result.stdout)
    assert [v["artifact"]["version"] for v in body["versions"]] == [3, 4]
    assert (body["comparisons"], body["comparisons_truncated"]) == (None, None)
    assert json.loads(result.stderr)["error"]["message"] == _BUSY["detail"]
