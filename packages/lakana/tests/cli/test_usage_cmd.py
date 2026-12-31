"""`lakana usage list`: what a person sees, and what they are told about an open period."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from conftest import FakeApi, invoke, make_state


def _entry(kind: str, **values: object) -> dict[str, object]:
    """Make an entry as the server sends it.

    Parameters
    ----------
    kind
        Its kind.
    **values
        What is not `null`.

    Returns
    -------
    dict
        The entry.
    """
    names = (
        "environment repository asset table worker_seconds failed_worker_seconds cpu_seconds "
        "memory_gib_seconds bytes_read bytes_written live_bytes history_bytes"
    )
    return {"kind": kind, **dict.fromkeys(names.split()), **values}


def _api(**page: object) -> FakeApi:
    """Answer with one page of two entries.

    Parameters
    ----------
    **page
        What differs in the page.

    Returns
    -------
    FakeApi
        The server.
    """
    api = FakeApi()
    body: dict[str, Any] = {
        "items": [
            _entry("task", environment="prod", repository="shop", worker_seconds=12.345),
            _entry("table_storage", environment="prod", live_bytes=3 * 2**30),
        ],
        "next_cursor": None,
        "since": "2026-12-01",
        "until": "2026-12-28",
        "complete": True,
        "storage_days": 27,
        "measured_worker_seconds": 12.345,
        **page,
    }
    api.on("GET", "/api/v1/usage", json=body)
    return api


def test_a_finished_period_is_a_table(tmp_path: Path) -> None:
    """Times to a tenth of a second, sizes with their unit, nothing about an open period."""
    result = invoke(make_state(tmp_path, _api()), "usage", "list", "--by", "repository")
    assert result.exit_code == 0, result.stderr
    for text in ("task", "shop", "12.3", "table_storage", "3.0 GiB"):
        assert text in result.stdout
    assert "12.345" not in result.stdout
    assert "not complete" not in result.stdout + result.stderr


def test_an_open_period_says_so_and_names_the_next_page(tmp_path: Path) -> None:
    """The answer says why, and the next page is a command to copy."""
    api = _api(complete=False, next_cursor="abc")
    result = invoke(make_state(tmp_path, api), "usage", "list", "--since", "2026-12-01")
    shown = " ".join((result.stdout + result.stderr).split())
    assert "2026-12-01 to 2026-12-28 is not complete: its last day is not over" in shown
    assert "lakana usage list --by environment --since 2026-12-01 --cursor abc" in shown


def test_json_keeps_the_period_beside_the_entries(tmp_path: Path) -> None:
    """A script can tell an open period from a finished one."""
    state = make_state(tmp_path, _api(complete=False))
    body = json.loads(invoke(state, "--output", "json", "usage", "list").stdout)
    assert (body["complete"], body["until"], len(body["items"])) == (False, "2026-12-28", 2)


@pytest.mark.parametrize("flag", ["--since", "--until"])
def test_a_day_must_be_a_day(tmp_path: Path, flag: str) -> None:
    """The message names the option and shows how to write it.

    Parameters
    ----------
    tmp_path
        The profile's directory.
    flag
        The option.
    """
    result = invoke(make_state(tmp_path, FakeApi()), "usage", "list", flag, "december")
    assert result.exit_code != 0
    assert f"{flag} 'december' is not a day. Write it like 2026-12-01." in result.stderr
