"""The filters, the cursor and the next-page line of `runs list`, `deploys list` and `--since`."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from conftest import FakeApi, invoke, make_state
from test_deploys_cmd import _deploy
from test_runs_cmd import _run

from lakana.cli._paging import parse_since
from lakana.errors import ValidationError

_RUNS = "/api/v1/environments/dev/runs"
_DEPLOYS = "/api/v1/environments/dev/deploys"


def _paged(path: str, body: Sequence[Mapping[str, object]], cursor: str | None) -> FakeApi:
    """Build a fake whose list route answers with `body` and, if given, a next cursor.

    Parameters
    ----------
    path
        The route.
    body
        The rows.
    cursor
        The cursor of the next page, or `None` for none.

    Returns
    -------
    FakeApi
        The fake.
    """
    api = FakeApi()
    page = {"items": body, "next_cursor": cursor}
    api.routes["GET", path] = lambda request: httpx.Response(200, json=page)
    return api


def test_runs_list_sends_every_filter(tmp_path: Path) -> None:
    api = _paged(_RUNS, [_run("failed")], None)
    result = invoke(
        make_state(tmp_path, api),
        "runs",
        "list",
        "--env",
        "dev",
        "--repo",
        "analytics",
        "--status",
        "failed",
        "--status",
        "cancelled,queued",
        "--trigger",
        "schedule",
        "--job",
        "nightly",
        "--since",
        "2026-10-18T09:30:00Z",
        "--limit",
        "20",
        "--cursor",
        "abc",
    )
    assert result.exit_code == 0, result.stderr
    assert dict(api.requests[-1].url.params) == {
        "repository": "analytics",
        "status": "failed,cancelled,queued",
        "trigger": "schedule",
        "job": "nightly",
        "since": "2026-10-18T09:30:00+00:00",
        "limit": "20",
        "cursor": "abc",
    }
    assert "More results" not in result.stdout


def test_runs_list_names_the_command_for_the_next_page(tmp_path: Path) -> None:
    api = _paged(_RUNS, [_run("failed")], "next-1")
    result = invoke(
        make_state(tmp_path, api),
        "runs",
        "list",
        "--env",
        "dev",
        "--status",
        "failed",
        "--since",
        "2026-10-18",
        "--limit",
        "1",
    )
    assert result.exit_code == 0, result.stderr
    assert (
        "More results: lakana runs list --env dev --status failed --since 2026-10-18 "
        "--limit 1 --cursor next-1" in result.stdout
    )


def test_runs_list_json_carries_the_cursor_and_the_hint_goes_to_stderr(tmp_path: Path) -> None:
    api = _paged(_RUNS, [_run("failed")], "next-1")
    result = invoke(make_state(tmp_path, api), "--output", "json", "runs", "list", "--env", "dev")
    assert result.exit_code == 0, result.stderr
    page = json.loads(result.stdout)
    assert (len(page["items"]), page["next_cursor"]) == (1, "next-1")
    assert "More results: lakana runs list --env dev --cursor next-1" in result.stderr


def test_runs_list_refuses_a_since_it_cannot_read(tmp_path: Path) -> None:
    api = _paged(_RUNS, [], None)
    result = invoke(
        make_state(tmp_path, api), "runs", "list", "--env", "dev", "--since", "yesterday"
    )
    assert result.exit_code == 2
    assert "--since 'yesterday' is not a date or time" in result.stderr
    assert "2026-10-18T09:30:00Z" in result.stderr
    assert api.requests == []


def test_a_server_refusal_of_a_filter_is_printed(tmp_path: Path) -> None:
    api = FakeApi()
    api.on(
        "GET",
        _RUNS,
        status=422,
        json={
            "detail": "Unknown status 'done': `status` must be one of queued, running.",
            "code": "invalid",
        },
    )
    result = invoke(make_state(tmp_path, api), "runs", "list", "--env", "dev", "--status", "done")
    assert result.exit_code != 0
    assert "`status` must be one of queued, running" in result.stderr


def test_deploys_list_sends_its_filters_and_names_the_next_page(tmp_path: Path) -> None:
    api = _paged(_DEPLOYS, [_deploy("succeeded")], "d-next")
    result = invoke(
        make_state(tmp_path, api),
        "deploys",
        "list",
        "--env",
        "dev",
        "--repo",
        "analytics",
        "--limit",
        "1",
        "--cursor",
        "d0",
    )
    assert result.exit_code == 0, result.stderr
    assert dict(api.requests[-1].url.params) == {
        "repository": "analytics",
        "limit": "1",
        "cursor": "d0",
    }
    assert (
        "More results: lakana deploys list --env dev --repo analytics --limit 1 "
        "--cursor d-next" in result.stdout
    )


def test_deploys_list_without_a_next_page_prints_no_line(tmp_path: Path) -> None:
    api = _paged(_DEPLOYS, [_deploy("succeeded")], None)
    result = invoke(make_state(tmp_path, api), "deploys", "list", "--env", "dev")
    assert result.exit_code == 0, result.stderr
    assert "More results" not in result.stdout
    assert dict(api.requests[-1].url.params) == {}


def test_a_value_in_the_next_page_line_is_quoted_and_made_safe(tmp_path: Path) -> None:
    api = _paged(_RUNS, [_run("failed")], "next-1")
    result = invoke(
        make_state(tmp_path, api), "runs", "list", "--env", "dev", "--job", "two words; rm\x1b[2J"
    )
    assert result.exit_code == 0, result.stderr
    assert "\x1b" not in result.stdout
    assert "--job 'two words; rm" in result.stdout


def test_since_is_read_in_the_local_time_zone_unless_it_has_one() -> None:
    assert parse_since(None) is None
    aware = parse_since("2026-10-18T09:30:00+02:00")
    assert aware == datetime(2026, 10, 18, 7, 30, tzinfo=UTC)
    naive = parse_since("2026-10-18")
    assert naive is not None
    assert naive.tzinfo is not None
    assert naive.replace(tzinfo=None) == datetime(2026, 10, 18)


def test_a_refused_filter_in_the_sdk_is_a_validation_error(tmp_path: Path) -> None:
    api = FakeApi()
    api.on("GET", _RUNS, status=422, json={"detail": "bad", "code": "invalid"})
    with pytest.raises(ValidationError):
        api.client().runs.list("dev", status="done")


def test_runs_list_sends_the_sort_and_keeps_it_in_the_next_page(tmp_path: Path) -> None:
    api = _paged(_RUNS, [_run("failed")], "next-1")
    result = invoke(
        make_state(tmp_path, api),
        "runs",
        "list",
        "--env",
        "dev",
        "--sort",
        "name",
        "--order",
        "desc",
    )
    assert result.exit_code == 0, result.stderr
    assert dict(api.requests[-1].url.params) == {"sort": "name", "order": "desc"}
    assert (
        "More results: lakana runs list --env dev --sort name --order desc --cursor next-1"
        in result.stdout
    )


def test_deploys_list_sends_the_sort_and_keeps_it_in_the_next_page(tmp_path: Path) -> None:
    api = _paged(_DEPLOYS, [_deploy("succeeded")], "d-1")
    result = invoke(
        make_state(tmp_path, api), "deploys", "list", "--env", "dev", "--sort", "status"
    )
    assert result.exit_code == 0, result.stderr
    assert dict(api.requests[-1].url.params) == {"sort": "status"}
    assert "More results: lakana deploys list --env dev --sort status --cursor d-1" in result.stdout


@pytest.mark.parametrize(
    ("args", "path", "body"),
    [
        (["job", "list", "--env", "dev"], "/api/v1/environments/dev/jobs", []),
        (
            ["connection", "list", "--env", "dev"],
            "/api/v1/environments/dev/connections",
            {"items": [], "next_cursor": None},
        ),
        (
            ["connection", "list", "--all-environments"],
            "/api/v1/connections",
            {"items": [], "next_cursor": None},
        ),
        (
            ["query", "saved", "list", "--env", "dev"],
            "/api/v1/environments/dev/saved-queries",
            {"items": [], "next_cursor": None},
        ),
        (["principal", "list"], "/api/v1/principals", []),
    ],
)
def test_the_other_sortable_lists_send_the_sort(
    tmp_path: Path, args: list[str], path: str, body: object
) -> None:
    api = FakeApi()
    api.routes["GET", path] = lambda request: httpx.Response(
        200, json={"items": body, "next_cursor": None} if isinstance(body, list) else body
    )
    result = invoke(make_state(tmp_path, api), *args, "--sort", "name", "--order", "desc")
    assert result.exit_code == 0, result.stderr
    assert (api.requests[-1].url.params["sort"], api.requests[-1].url.params["order"]) == (
        "name",
        "desc",
    )


def test_audit_list_sends_the_order(tmp_path: Path) -> None:
    api = FakeApi()
    api.routes["GET", "/api/v1/audit-events"] = lambda request: httpx.Response(
        200, json={"items": [], "next_cursor": None}
    )
    result = invoke(make_state(tmp_path, api), "audit", "list", "--order", "asc")
    assert result.exit_code == 0, result.stderr
    assert api.requests[-1].url.params["order"] == "asc"


def test_the_next_page_line_gives_a_long_cursor_whole(tmp_path: Path) -> None:
    """A cursor cut short would be refused, so the line to copy never shortens it."""
    cursor = "c" * 700
    api = _paged(_RUNS, [_run("failed")], cursor)
    result = invoke(make_state(tmp_path, api), "runs", "list", "--env", "dev")
    assert cursor in result.stdout.replace("\n", "")
