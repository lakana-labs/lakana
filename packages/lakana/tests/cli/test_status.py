"""Tests for `lakana status`: the instance's state in one line, and for administrators the bars."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from conftest import FakeApi, invoke, make_state
from test_runs_cmd import _WNOW, _worker

_STATUS = "/api/v1/status"
_GIB = 1024**3


@pytest.fixture(autouse=True)
def _worker_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the clock of the worker lines' `last_seen` column stand still.

    Parameters
    ----------
    monkeypatch
        Pytest's monkeypatch.
    """
    monkeypatch.setattr("lakana.cli.runs._now", lambda: _WNOW)


def _status(state: str, causes: list[str], detail: dict | None = None) -> dict:
    """Build an `InstanceStatusOut` body for one alive and one lost worker.

    Parameters
    ----------
    state
        `healthy`, `degraded` or `down`.
    causes
        The cause codes.
    detail
        The administrator's detail, if any.

    Returns
    -------
    dict
        The body.
    """
    return {
        "state": state,
        "causes": causes,
        "workers_alive": 1,
        "workers_total": 2,
        "detail": detail,
    }


def _run(tmp_path: Path, body: dict, *args: str) -> tuple[int, str]:
    """Run `lakana status` against a server that answers `body`.

    Parameters
    ----------
    tmp_path
        Holds the profile.
    body
        The status the server answers.
    *args
        Global options before the command.

    Returns
    -------
    tuple of (int, str)
        The exit code and standard output.
    """
    api = FakeApi()
    api.on("GET", _STATUS, json=body)
    result = invoke(make_state(tmp_path, api), *args, "status", env={"COLUMNS": "300"})
    return result.exit_code, result.stdout


def test_status_prints_the_state_and_for_admins_the_bars(tmp_path: Path) -> None:
    worker = _worker(
        "a:1:x",
        query_run_id="11111111-1111-4111-8111-111111111111",
        memory={
            "used_bytes": int(1.2 * _GIB),
            "limit_bytes": 4 * _GIB,
            "measured_at": _WNOW.isoformat(),
        },
    )
    detail = {
        "slots_busy": 1,
        "slots_total": 4,
        "memory_used_bytes": int(1.2 * _GIB),
        "memory_limit_bytes": 8 * _GIB,
        "workers": [worker, _worker("b:2:y", status="lost")],
    }
    code, out = _run(tmp_path, _status("degraded", ["worker_lost"], detail))
    assert code == 0
    lines = out.splitlines()
    assert lines[0] == "Degraded — Queries and runs may be slower: 1 of 2 workers is down."
    assert lines[1:3] == ["Compute: 1 of 4 slots busy", "Memory: 1.2 GiB of 8.0 GiB"]
    rows = [line for line in lines if line.startswith("│")]
    assert re.search(
        r"a:1:x\s+│.*│ alive\s+│ all\s+│ query 11111111\s+│ 1.2 GiB of 4.0 GiB", rows[0]
    )
    assert re.search(r"b:2:y\s+│.*│ lost\s+│", rows[1])


def test_a_reader_sees_one_line(tmp_path: Path) -> None:
    code, out = _run(tmp_path, _status("healthy", []))
    assert (code, out.strip()) == (0, "Healthy — Lakana is working normally.")


@pytest.mark.parametrize(
    ("state", "causes", "line"),
    [
        ("down", ["database"], "Down — The catalog database does not answer"),
        ("down", ["storage"], "Down — The storage of an environment does not answer"),
        ("down", ["no_worker"], "Down — No worker is running, so queries and runs wait."),
        ("degraded", ["memory_high"], "Degraded — A worker uses 90 % or more of its memory"),
        ("down", [], "Down — Lakana cannot do work right now; ask an administrator."),
        ("degraded", ["later_cause"], "Degraded — Lakana works, but slower than usual; ask an"),
    ],
)
def test_each_cause_has_its_sentence(
    tmp_path: Path, state: str, causes: list[str], line: str
) -> None:
    code, out = _run(tmp_path, _status(state, causes))
    assert code == (12 if state == "down" else 0)
    assert out.startswith(line)


def test_two_lost_workers_are_counted(tmp_path: Path) -> None:
    body = {**_status("degraded", ["worker_lost"]), "workers_alive": 1, "workers_total": 3}
    assert "2 of 3 workers are down." in _run(tmp_path, body)[1]


def test_memory_without_a_limit_and_no_alive_worker(tmp_path: Path) -> None:
    detail = {
        "slots_busy": 0,
        "slots_total": 2,
        "memory_used_bytes": _GIB,
        "memory_limit_bytes": None,
        "workers": [_worker("a:1:x")],
    }
    out = _run(tmp_path, _status("healthy", [], detail))[1]
    assert (
        "Memory: 1.0 GiB in use; limit unknown: a worker has not reported its memory yet "
        "(it just started, or runs an earlier release) or runs without a limit" in out
    )
    assert re.search(r"a:1:x\s+│.*│ -\s+│", out)
    nobody = {**_status("down", ["no_worker"]), "workers_alive": 0, "workers_total": 0}
    nobody["detail"] = {**detail, "slots_total": 0, "memory_used_bytes": 0, "workers": []}
    lines = _run(tmp_path, nobody)[1].splitlines()
    assert len(lines) == 1
    only_lost = {**nobody, "workers_total": 1}
    only_lost["detail"] = {**nobody["detail"], "workers": [_worker("l:1:x", status="lost")]}
    out = _run(tmp_path, only_lost)[1]
    assert "Compute" not in out and "Memory" not in out
    assert re.search(r"l:1:x\s+│.*│ lost\s+│", out)


def _detail(**fields: object) -> dict:
    """Build the detail of an instance with no worker.

    Parameters
    ----------
    **fields
        Further fields, such as `update`.

    Returns
    -------
    dict
        The detail.
    """
    return {
        "slots_busy": 0,
        "slots_total": 0,
        "memory_used_bytes": 0,
        "memory_limit_bytes": None,
        "workers": [],
        **fields,
    }


_NEWER = [
    "Lakana 0.28.0 is available. What is new: "
    "https://github.com/lakana-labs/lakana/releases/tag/v0.28.0",
    "How to upgrade: https://lakana-labs.github.io/lakana/explanation/upgrades/",
]
_FAILED = ["The server's last check for a new version of Lakana failed; its log says why."]


@pytest.mark.parametrize(
    ("check", "newer", "lines"),
    [
        ("ok", "0.28.0", _NEWER),
        ("failed", "0.28.0", _NEWER + _FAILED),
        ("failed", None, _FAILED),
        ("ok", None, []),
        ("off", None, []),
        ("waiting", None, []),
        ("a later word", None, []),
        ("ok", "0.28.0\x1b[31m", []),
        ("ok", "0.28.0 https://evil.example", []),
    ],
)
def test_a_newer_release_is_named_after_the_state(
    tmp_path: Path, check: str, newer: str | None, lines: list[str]
) -> None:
    update = {"check": check, "newer_version": newer, "checked_at": None}
    code, out = _run(tmp_path, _status("healthy", [], _detail(update=update)))
    assert code == 0
    assert out.splitlines() == ["Healthy — Lakana is working normally.", *lines]


def test_the_notice_is_in_the_json_and_changes_no_exit_code(tmp_path: Path) -> None:
    update = {
        "check": "failed",
        "newer_version": "0.28.0",
        "checked_at": "2026-12-29T12:00:00+00:00",
    }
    body = _status("down", ["no_worker"], _detail(update=update))
    code, out = _run(tmp_path, body, "--output", "json")
    assert (code, json.loads(out)) == (12, body)


def test_a_server_from_before_the_notice_has_none(tmp_path: Path) -> None:
    body = _status("healthy", [], _detail())
    code, out = _run(tmp_path, body, "--output", "json")
    assert (code, json.loads(out)["detail"]["update"]) == (0, None)


def test_status_json_keeps_the_body(tmp_path: Path) -> None:
    body = _status("healthy", [])
    code, out = _run(tmp_path, body, "--output", "json")
    assert (code, json.loads(out)) == (0, body)


def test_down_exits_with_its_own_code_also_as_json(tmp_path: Path) -> None:
    body = _status("down", ["no_worker"])
    code, out = _run(tmp_path, body, "--output", "json")
    assert (code, json.loads(out)) == (12, body)
    assert _run(tmp_path, _status("degraded", ["worker_lost"]))[0] == 0


def test_a_replaced_worker_is_shown_as_such(tmp_path: Path) -> None:
    detail = {
        "slots_busy": 0,
        "slots_total": 2,
        "memory_used_bytes": 0,
        "memory_limit_bytes": None,
        "workers": [_worker("a:1:x", status="lost", replaced=True), _worker("a:2:y")],
    }
    out = _run(tmp_path, _status("healthy", [], detail))[1]
    assert re.search(r"a:1:x\s+│.*│ lost \(replaced\)\s+│", out)
