"""Tests for `lakana table rename` and `lakana ns rename`: a dotted name, or its parts."""

from __future__ import annotations

import json
from pathlib import Path

from conftest import FakeApi, invoke, make_state


def test_table_rename_sends_each_part_given_with_parts(tmp_path: Path) -> None:
    """With `--parts` a part may hold a dot; the line names the old and the new name."""
    api = FakeApi()
    api.on(
        "POST",
        "/api/v1/environments/dev/table-renames",
        json={"environment": "dev", "name": "gold.a_b"},
    )

    result = invoke(
        make_state(tmp_path, api),
        "table",
        "rename",
        "--parts",
        "gold",
        "a.b",
        "--to",
        "a_b",
        "--env",
        "dev",
    )

    assert result.exit_code == 0, result.stderr
    assert result.stdout == "Renamed table dev/gold.a.b to gold.a_b\n"
    assert json.loads(api.requests[0].content) == {
        "namespace": ["gold"],
        "name": "a.b",
        "new_name": "a_b",
    }


def test_ns_rename_splits_one_dotted_argument_and_prints_json(tmp_path: Path) -> None:
    """Without `--parts` the one argument is dotted, as in every other command."""
    api = FakeApi()
    api.on(
        "POST",
        "/api/v1/environments/dev/namespace-renames",
        json={"environment": "dev", "name": "gold.eu2"},
    )

    result = invoke(
        make_state(tmp_path, api),
        "--output",
        "json",
        "ns",
        "rename",
        "gold.eu",
        "--to",
        "eu2",
        "--env",
        "dev",
    )

    assert result.exit_code == 0, result.stderr
    assert json.loads(result.stdout) == {"environment": "dev", "name": "gold.eu2"}
    assert json.loads(api.requests[0].content) == {"path": ["gold", "eu"], "new_name": "eu2"}


def test_ns_rename_with_parts_names_a_part_with_a_dot(tmp_path: Path) -> None:
    """The command the server proposes for a name from before dots were refused."""
    api = FakeApi()
    api.on(
        "POST",
        "/api/v1/environments/dev/namespace-renames",
        json={"environment": "dev", "name": "le_gacy"},
    )

    result = invoke(
        make_state(tmp_path, api),
        "ns",
        "rename",
        "--parts",
        "le.gacy",
        "--to",
        "le_gacy",
        "--env",
        "dev",
    )

    assert result.exit_code == 0, result.stderr
    assert result.stdout == "Renamed namespace dev/le.gacy to le_gacy\n"
    assert json.loads(api.requests[0].content)["path"] == ["le.gacy"]


def test_several_arguments_without_parts_are_a_usage_error(tmp_path: Path) -> None:
    """The message names `--parts`; nothing is sent."""
    api = FakeApi()

    result = invoke(
        make_state(tmp_path, api), "table", "rename", "gold", "a.b", "--to", "x", "--env", "dev"
    )

    assert result.exit_code == 2
    assert "pass --parts" in result.stderr
    assert "lakana table rename --parts PART... --to NEW_NAME" in result.stderr
    assert api.requests == []
