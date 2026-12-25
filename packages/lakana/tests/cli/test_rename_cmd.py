"""Tests for `lakana table rename` and `lakana ns rename`."""

from __future__ import annotations

import json
from pathlib import Path

from conftest import FakeApi, invoke, make_state


def test_table_rename_names_the_old_and_the_new_name(tmp_path: Path) -> None:
    """The API is sent the parts of the dotted name."""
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
        "gold.ab",
        "--to",
        "a_b",
        "--env",
        "dev",
    )

    assert result.exit_code == 0, result.stderr
    assert result.stdout == "Renamed table dev/gold.ab to gold.a_b\n"
    assert json.loads(api.requests[0].content) == {
        "namespace": ["gold"],
        "name": "ab",
        "new_name": "a_b",
    }


def test_ns_rename_splits_one_dotted_argument_and_prints_json(tmp_path: Path) -> None:
    """The name is dotted, as in every other command."""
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
