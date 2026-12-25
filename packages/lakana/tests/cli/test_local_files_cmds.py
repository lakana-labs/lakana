"""Every command that opens a local file reports one it cannot use in one way: exit 8.

The message is ``Cannot read PATH: reason.`` (or ``write``), and nothing on the server
is changed.
"""

from __future__ import annotations

import io
import os
from pathlib import Path
from types import SimpleNamespace

import pyarrow as pa
import pytest
from conftest import FakeApi, arrow_bytes, invoke, make_state, write_profile_file

_DEV = ("--env", "dev")
_ENV = "/api/v1/environments/dev"
_RUN = "3f2c9d1e-8b7a-4c55-9e0a-1b2c3d4e5f60"
_PROBES = "/api/v1/repositories/probes"

_READS: dict[str, tuple[str, ...]] = {
    "load": ("load", "gone.csv", "bronze.t", *_DEV),
    "table append": ("table", "append", "bronze.t", "gone.csv", *_DEV),
    "table merge": ("table", "merge", "bronze.t", "gone.parquet", "--key", "id", *_DEV),
    "table create --schema": ("table", "create", "bronze.t", "--schema", "gone", *_DEV),
    "repo create --known-hosts-file": (
        *("repo", "create", "r", "--kind", "ssh", "--url", "git@h:a/b.git"),
        *("--known-hosts-file", "gone"),
    ),
    "repo update --known-hosts-file": ("repo", "update", "r", "--known-hosts-file", "gone"),
    "connection create --ca-file": (
        *("connection", "create", "c", "--kind", "postgres", "--host", "db", "--database", "d"),
        *("--user", "u", "--ca-file", "gone", *_DEV),
    ),
    "ci-trust explain": ("ci-trust", "explain", "--claims", "gone", "--repo", "r", *_DEV),
    "access plan": ("access", "plan", "gone"),
    "access apply": ("access", "apply", "gone"),
    "artifact upload": ("artifact", "upload", "ml.churn", "gone", *_DEV),
}
"""Each command that reads a file, with one that is not there."""

_WRITES: dict[str, tuple[str, ...]] = {
    **{
        f"{command[0]} {suffix}": (*command, "--output-file", f"no/out.{suffix}")
        for command in (
            ("sql", "SELECT 1", *_DEV),
            ("query", "result", "q1", *_DEV),
            ("check", "rows", _RUN, "silver.orders/fresh", *_DEV),
        )
        for suffix in ("csv", "xlsx", "parquet", "arrow")
    },
    "access export": ("access", "export", "--output-file", "no/out.yaml"),
}
"""Each command that writes a file, into a folder that is not there."""


def _api() -> FakeApi:
    """Build a server on which every command that writes a file succeeds.

    Returns
    -------
    FakeApi
        The fake.
    """
    api = FakeApi()
    run = {"query_id": "q1", "status": "SUCCEEDED", "error_message": None, "lineage": None}
    api.on("POST", f"{_ENV}/queries", status=202, json=run)
    api.on("POST", f"{_ENV}/runs/{_RUN}/checks/rows", status=202, json=run)
    api.on("GET", f"{_ENV}/queries/q1", json=run)
    api.on("GET", f"{_ENV}/queries/q1/result", content=arrow_bytes(pa.table({"id": [1]})))
    api.on("GET", "/api/v1/access/export", json={"text": "version: 1\n"})
    return api


@pytest.mark.parametrize("words", _READS.values(), ids=_READS)
def test_a_file_that_is_not_there_is_one_message_and_exit_8(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, words: tuple[str, ...]
) -> None:
    monkeypatch.chdir(tmp_path)
    api = FakeApi()
    api.on(
        "GET",
        f"{_ENV}/namespaces/bronze/tables/t",
        json={
            "name": "t",
            "namespace": "bronze",
            "uuid": "u1",
            "metadata_location": "file:///m.json",
            "schema": [{"name": "id", "type": "long", "nullable": False}],
        },
    )
    name = next(word for word in words if word.startswith("gone"))

    result = invoke(make_state(tmp_path, api), *words)

    said = result.stderr.splitlines()[0]
    assert said == f"Error: Cannot read {name}: No such file or directory."
    assert result.exit_code == 8
    assert [r for r in api.requests if r.method != "GET"] == []


@pytest.mark.parametrize("words", _WRITES.values(), ids=_WRITES)
def test_a_folder_that_is_not_there_is_one_message_and_exit_8(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, words: tuple[str, ...]
) -> None:
    monkeypatch.chdir(tmp_path)

    result = invoke(make_state(tmp_path, _api()), *words)

    first = result.stderr.splitlines()[0]
    assert (result.exit_code, first) == (
        8,
        f"Error: Cannot write {words[-1]}: No such file or directory.",
    )
    assert list(tmp_path.glob("no*")) == []


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every file")
@pytest.mark.parametrize("words", [("init", "locked/p"), ("bundle", "init", "locked/b")])
def test_a_folder_that_refuses_new_files_exits_8(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, words: tuple[str, ...]
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("lakana.cli.deploy._init._cli_version", lambda: "0.4.0")
    locked = tmp_path / "locked"
    locked.mkdir(mode=0o500)

    result = invoke(make_state(tmp_path, FakeApi()), *words)

    assert result.exit_code == 8, result.output
    assert result.stderr.startswith("Error: Cannot write ")
    assert "Permission denied." in " ".join(result.stderr.split())
    assert list(locked.iterdir()) == []


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every file")
def test_a_profile_file_that_cannot_be_opened_exits_8(tmp_path: Path) -> None:
    """Every command reads the profile file; no traceback, and the file is named."""
    state = make_state(tmp_path, FakeApi())
    path = state.profile_path()
    write_profile_file(path, "")
    path.chmod(0o000)

    result = invoke(state, "profile", "list")

    assert result.exit_code == 8
    assert " ".join(result.stderr.split()) == f"Error: Cannot use {path}: Permission denied."


@pytest.mark.parametrize(
    "words",
    [
        ("secret", "create", "s", "--values-stdin", *_DEV),
        ("ci-trust", "explain", "--claims", "-", "--repo", "r", *_DEV),
        ("table", "create", "bronze.t", "--schema", "data.json", *_DEV),
    ],
    ids=["secret", "claims", "schema"],
)
@pytest.mark.parametrize("text", ["{hush", "[" * 60_000], ids=["broken", "deep"])
def test_data_that_is_not_json_exits_8_and_is_not_shown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, words: tuple[str, ...], text: str
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data.json").write_text(text)

    result = invoke(make_state(tmp_path, FakeApi()), *words, input=text)

    assert result.exit_code == 8, result.output
    assert result.stderr.startswith("Error: Cannot read ")
    assert "hush" not in result.output and "[[" not in result.output


@pytest.mark.parametrize(
    "words",
    [
        ("sql", "-", *_DEV),
        ("query", "submit", "-", *_DEV),
        ("query", "saved", "create", "n", "-", *_DEV),
        ("secret", "create", "s", "--values-stdin", *_DEV),
    ],
    ids=["sql", "submit", "saved", "secret"],
)
def test_standard_input_that_is_not_utf_8_exits_8(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, words: tuple[str, ...]
) -> None:
    stdin = io.TextIOWrapper(io.BytesIO(b"SELECT '\xfc'"), encoding="utf-8")
    monkeypatch.setattr("lakana.cli._local_files.sys", SimpleNamespace(stdin=stdin))

    result = invoke(make_state(tmp_path, FakeApi()), *words)

    assert result.exit_code == 8, result.output
    assert "Cannot read standard input: it is not UTF-8 text (byte 8)." in result.stderr
