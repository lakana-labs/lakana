"""Every command's stdout is one JSON document with `--output json`, also on this machine."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from conftest import FakeApi, invoke, make_state

from lakana.cli.deploy import _init


@pytest.mark.parametrize(
    "command",
    [
        ("init", "{tmp}/project"),
        ("bundle", "init", "{tmp}/stack"),
        ("server", "stop", "--data-dir", "{tmp}/data"),
        ("server", "reset", "--local", "--data-dir", "{tmp}/data", "--yes"),
        ("access", "export", "--output-file", "{tmp}/access.yaml"),
    ],
    ids=" ".join,
)
def test_a_command_that_returns_nothing_prints_the_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: tuple[str, ...]
) -> None:
    """What a person reads, such as the next steps, is not printed; stdout parses."""
    monkeypatch.setattr(_init, "_cli_version", lambda: "0.4.0")  # a release has an image
    api = FakeApi()
    api.on("GET", "/api/v1/access/export", json={"text": "version: 1\n"})
    argv = [word.format(tmp=tmp_path) for word in command]
    result = invoke(make_state(tmp_path, api), "--output", "json", *argv)
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == {"status": "ok"}
