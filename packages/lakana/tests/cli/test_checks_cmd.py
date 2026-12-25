"""`lakana check list`: the results of the data quality checks a run made."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pyarrow as pa
import pyarrow.ipc
import pyarrow.parquet as pq
from conftest import FakeApi, arrow_bytes, invoke, make_state

_RUN = "3f2c9d1e-8b7a-4c55-9e0a-1b2c3d4e5f60"
_CHECKS = "/api/v1/environments/dev/checks"
_RUN_CHECKS = f"/api/v1/environments/dev/runs/{_RUN}/checks"


def result_body(check: str = "unique_reading", **more: object) -> dict[str, object]:
    """Build a `CheckResultOut` body for a passed blocking check of one table.

    Parameters
    ----------
    check
        The check's short name.
    **more
        Fields that differ.

    Returns
    -------
    dict
        The body.
    """
    table = str(more.get("table", "silver.station_temperatures"))
    return {
        "run_id": _RUN,
        "task": table,
        "name": f"{table}/{check}",
        "check": check,
        "path": f"checks/{table.replace('.', '/')}/{check}.sql",
        "table": table,
        "table_id": None,
        "on_failure": "block",
        "outcome": "passed",
        "failing_rows": 0,
        "error": None,
        "checked_snapshot_id": "7",
        "rollback_outcome": None,
        "policy_applied": False,
        "policy_note": None,
        "query_run_id": None,
        "started_at": "2026-10-11T12:00:00+00:00",
        "finished_at": "2026-10-11T12:00:01+00:00",
        "generated": False,
        **more,
    }


def _page(*items: dict[str, object]) -> dict[str, object]:
    """Build a `CheckResultPage` body without a next page.

    Parameters
    ----------
    *items
        The results.

    Returns
    -------
    dict
        The body.
    """
    return {"items": list(items), "next_cursor": None}


def _fake_run(api: FakeApi, hidden: int = 0) -> None:
    """Answer `GET .../runs/{_RUN}` with a run whose one task left out `hidden` checks.

    Parameters
    ----------
    api
        The fake API.
    hidden
        The task's `hidden_checks`.
    """
    from test_runs_cmd import _checked, _run

    run = _run("failed", {**_checked("silver.a", result_body("a")), "hidden_checks": hidden})
    api.on("GET", f"/api/v1/environments/dev/runs/{_RUN}", json={**run, "id": _RUN})


def test_check_list_shows_results_newest_first(tmp_path: Path) -> None:
    api = FakeApi()
    api.on(
        "GET",
        _CHECKS,
        json=_page(
            result_body("unique_reading", outcome="failed", failing_rows=3),
            result_body("plausible_range", outcome="warned", on_failure="warn", failing_rows=12),
        ),
    )
    result = invoke(
        make_state(tmp_path, api), "check", "list", "--env", "dev", env={"COLUMNS": "200"}
    )
    assert result.exit_code == 0, result.stderr
    header = next(line for line in result.stdout.splitlines() if "outcome" in line)
    cells = [cell.strip() for cell in header.split("┃")[1:-1]]
    assert cells == ["run", "table", "check", "outcome", "rows", "on_failure", "finished_at"]
    rows = [line for line in result.stdout.splitlines() if line.startswith("│")]
    assert "unique_reading" in rows[0] and "plausible_range" in rows[1]
    assert _RUN[:8] in rows[0]
    assert _RUN not in result.stdout
    assert re.search(r"failed\s+│ 3\s+│ block", rows[0])
    assert re.search(r"warned\s+│ 12\s+│ warn", rows[1])
    assert api.requests[-1].url.params["limit"] == "50"


def test_check_list_marks_a_generated_check(tmp_path: Path) -> None:
    api = FakeApi()
    api.on(
        "GET",
        _CHECKS,
        json=_page(result_body("key_unique", generated=True), result_body("unique_reading")),
    )
    result = invoke(
        make_state(tmp_path, api), "check", "list", "--env", "dev", env={"COLUMNS": "200"}
    )
    assert result.exit_code == 0, result.stderr
    rows = [line for line in result.stdout.splitlines() if line.startswith("│")]
    assert "key_unique (generated)" in rows[0]
    assert "(generated)" not in rows[1]


def test_a_result_from_an_older_server_is_not_marked_generated(tmp_path: Path) -> None:
    body = result_body("key_unique")
    del body["generated"]
    api = FakeApi()
    api.on("GET", _CHECKS, json=_page(body))
    result = invoke(make_state(tmp_path, api), "--output", "json", "check", "list", "--env", "dev")
    (row,) = json.loads(result.stdout)["items"]
    assert row["generated"] is False


def test_check_list_of_one_run(tmp_path: Path) -> None:
    api = FakeApi()
    api.on(
        "GET",
        _RUN_CHECKS,
        json={"items": [result_body("a"), result_body("b")], "next_cursor": None},
    )
    _fake_run(api)
    result = invoke(
        make_state(tmp_path, api),
        "check",
        "list",
        "--env",
        "dev",
        "--run",
        _RUN,
        env={"COLUMNS": "200"},
    )
    assert result.exit_code == 0, result.stderr
    rows = [line for line in result.stdout.splitlines() if line.startswith("│")]
    assert len(rows) == 2
    assert api.requests[0].url.path == _RUN_CHECKS


def test_check_list_filters_by_table(tmp_path: Path) -> None:
    api = FakeApi()
    api.on("GET", _CHECKS, json=_page(result_body()))
    invoke(make_state(tmp_path, api), "check", "list", "--env", "dev", "--table", "silver.a")
    assert api.requests[-1].url.params["table"] == "silver.a"
    api.on(
        "GET",
        _RUN_CHECKS,
        json={
            "items": [result_body("a"), result_body("b", table="gold.other")],
            "next_cursor": None,
        },
    )
    _fake_run(api)
    result = invoke(
        make_state(tmp_path, api),
        "check",
        "list",
        "--env",
        "dev",
        "--run",
        _RUN,
        "--table",
        "gold.other",
        env={"COLUMNS": "200"},
    )
    rows = [line for line in result.stdout.splitlines() if line.startswith("│")]
    assert len(rows) == 1 and "gold.other" in rows[0]


def test_check_list_follows_pages_up_to_the_limit(tmp_path: Path) -> None:
    api = FakeApi()
    api.on(
        "GET",
        _CHECKS,
        json={"items": [result_body("a"), result_body("b")], "next_cursor": "more"},
    )
    result = invoke(
        make_state(tmp_path, api),
        "check",
        "list",
        "--env",
        "dev",
        "--limit",
        "3",
        env={"COLUMNS": "200"},
    )
    rows = [line for line in result.stdout.splitlines() if line.startswith("│")]
    assert len(rows) == 3
    assert api.requests[1].url.params["cursor"] == "more"


def test_a_script_goes_on_after_the_last_result_it_was_shown(tmp_path: Path) -> None:
    api = FakeApi()
    api.on("GET", _CHECKS, json={"items": [result_body("a")], "next_cursor": "more"})
    argv = ("--output", "json", "check", "list", "--env", "dev", "--limit", "1", "--cursor", "c0")
    result = invoke(make_state(tmp_path, api), *argv)
    assert json.loads(result.stdout)["next_cursor"] == "more"
    assert [r.url.params["cursor"] for r in api.requests] == ["c0"]
    assert "lakana check list --env dev --limit 1 --cursor more" in result.stderr


def test_the_results_of_one_run_have_no_cursor_and_say_what_the_limit_cut(tmp_path: Path) -> None:
    api = FakeApi()
    rows = [result_body("a"), result_body("b"), result_body("c")]
    api.on("GET", _RUN_CHECKS, json={"items": rows, "next_cursor": None})
    _fake_run(api)
    argv = ("--output", "json", "check", "list", "--env", "dev", "--run", _RUN)
    cut = invoke(make_state(tmp_path, api), *argv, "--limit", "1")
    page = json.loads(cut.stdout)
    assert (len(page["items"]), page["next_cursor"]) == (1, None)
    assert "2 more of this run; raise --limit to see them." in cut.stderr
    assert invoke(make_state(tmp_path, api), *argv, "--cursor", "c0").exit_code == 2


def test_check_list_says_when_there_is_nothing(tmp_path: Path) -> None:
    api = FakeApi()
    api.on("GET", _CHECKS, json=_page())
    api.on("GET", _RUN_CHECKS, json={"items": [], "next_cursor": None})
    _fake_run(api)
    state = make_state(tmp_path, api)
    listed = invoke(state, "check", "list", "--env", "dev")
    assert (listed.exit_code, listed.stdout.strip()) == (0, "No check results in dev.")
    one = invoke(state, "check", "list", "--env", "dev", "--run", _RUN)
    assert (one.exit_code, one.stdout.strip()) == (0, f"Run {_RUN} has no check results.")


def test_check_list_json_keeps_the_results_as_they_are(tmp_path: Path) -> None:
    body = result_body("a", outcome="failed", failing_rows=3)
    api = FakeApi()
    api.on("GET", _CHECKS, json=_page(body))
    result = invoke(make_state(tmp_path, api), "--output", "json", "check", "list", "--env", "dev")
    (row,) = json.loads(result.stdout)["items"]
    assert set(row) == set(body)
    assert row["run_id"] == _RUN
    empty = FakeApi()
    empty.on("GET", _CHECKS, json=_page())
    nothing = invoke(
        make_state(tmp_path, empty), "--output", "json", "check", "list", "--env", "dev"
    )
    assert json.loads(nothing.stdout) == {"items": [], "next_cursor": None, "hidden": 0}


def test_a_check_text_cannot_inject_terminal_controls(tmp_path: Path) -> None:
    api = FakeApi()
    api.on(
        "GET",
        _CHECKS,
        json=_page(result_body("a\x1b[2Jb", table="s.t\x07x", outcome="x\x1b[31my")),
    )
    result = invoke(
        make_state(tmp_path, api), "check", "list", "--env", "dev", env={"COLUMNS": "200"}
    )
    assert "\x1b" not in result.stdout
    assert "\x07" not in result.stdout
    api.on("GET", _CHECKS, json=_page())
    odd = invoke(make_state(tmp_path, api), "check", "list", "--env", "d\x1b[2Jev")
    assert "\x1b" not in odd.stdout


_ROWS = f"/api/v1/environments/dev/runs/{_RUN}/checks/rows"
_QUERIES = "/api/v1/environments/dev/queries"
_CHECK = "silver.orders/unique_id"


def _rows_api(table: pa.Table, *, status: str = "SUCCEEDED", error: str | None = None) -> FakeApi:
    """Build a fake that queues the rows of a check, reports `status` and serves `table`.

    Parameters
    ----------
    table
        The rows the query found.
    status
        The final status of the query.
    error
        The error message of a failed query.

    Returns
    -------
    FakeApi
        The fake.
    """
    api = FakeApi()
    run = {"query_id": "q1", "status": status, "error_message": error, "lineage": None}
    api.on("POST", _ROWS, status=202, json={"query_id": "q1"})
    api.on("GET", f"{_QUERIES}/q1", json=run)
    api.on("GET", f"{_QUERIES}/q1/result", content=arrow_bytes(table))
    return api


def test_check_rows_queues_the_query_waits_and_prints_the_rows(tmp_path: Path) -> None:
    api = _rows_api(pa.table({"id": [1, 2]}))

    result = invoke(make_state(tmp_path, api), "check", "rows", _RUN, _CHECK, "--env", "dev")

    assert result.exit_code == 0, result.stderr
    assert "2 rows" in result.stdout
    post = api.requests[0]
    assert (post.method, post.url.path, json.loads(post.content)) == (
        "POST",
        _ROWS,
        {"check": _CHECK},
    )


def test_check_rows_prints_json_and_writes_a_file_like_sql(tmp_path: Path) -> None:
    table = pa.table({"id": list(range(30))})
    as_json = invoke(
        make_state(tmp_path, _rows_api(table)),
        "--output",
        "json",
        "check",
        "rows",
        _RUN,
        _CHECK,
        "--env",
        "dev",
    )
    assert json.loads(as_json.stdout) == [{"id": n} for n in range(30)]
    out = tmp_path / "rows.parquet"
    written = invoke(
        make_state(tmp_path, _rows_api(table)),
        "check",
        "rows",
        _RUN,
        _CHECK,
        "--env",
        "dev",
        "--output-file",
        str(out),
        "--max-rows",
        "5",
    )
    assert written.exit_code == 0, written.stderr
    assert "Wrote 30 rows" in written.stdout
    assert pq.read_table(out).equals(table)


def test_check_rows_to_a_csv_file_reports_the_runs_rows_and_the_files_size(
    tmp_path: Path,
) -> None:
    """The server makes the CSV; `rows` still comes from the run, as for a Parquet file."""
    csv = b'"id"\r\n1\r\n2\r\n'
    api = FakeApi()
    run = {"query_id": "q1", "status": "SUCCEEDED", "error_message": None, "lineage": None}
    api.on("POST", _ROWS, status=202, json={"query_id": "q1"})
    api.on("GET", f"{_QUERIES}/q1", json={**run, "result_rows": 2})
    api.on("GET", f"{_QUERIES}/q1/result", content=csv)
    out = tmp_path / "rows.csv"

    as_json = invoke(
        make_state(tmp_path, api),
        "--output",
        "json",
        "check",
        "rows",
        _RUN,
        _CHECK,
        "--env",
        "dev",
        "--output-file",
        str(out),
    )

    assert as_json.exit_code == 0, as_json.stderr
    assert json.loads(as_json.stdout) == {"rows": 2, "path": str(out), "size_bytes": len(csv)}
    assert out.read_bytes() == csv


def test_check_rows_refuses_an_unknown_out_extension_before_it_queues_anything(
    tmp_path: Path,
) -> None:
    api = _rows_api(pa.table({"id": [1]}))

    result = invoke(
        make_state(tmp_path, api),
        "check",
        "rows",
        _RUN,
        _CHECK,
        "--env",
        "dev",
        "--output-file",
        str(tmp_path / "rows.txt"),
    )

    assert result.exit_code == 2
    assert api.requests == []


def test_check_rows_without_any_environment_is_a_usage_error(tmp_path: Path) -> None:
    api = _rows_api(pa.table({"id": [1]}))

    result = invoke(make_state(tmp_path, api), "check", "rows", _RUN, _CHECK)

    assert result.exit_code == 2
    assert "No environment" in result.stderr
    assert api.requests == []


def test_check_rows_prints_the_servers_refusals_as_errors(tmp_path: Path) -> None:
    for status, code in ((404, 6), (409, 7), (403, 5)):
        message = f"the server says {status}"
        api = FakeApi()
        api.on("POST", _ROWS, status=status, json={"detail": message})

        result = invoke(make_state(tmp_path, api), "check", "rows", _RUN, _CHECK, "--env", "dev")

        assert result.exit_code == code, (status, result.stderr)
        assert message in result.stderr
        assert result.stdout == ""


def test_check_rows_prints_the_message_of_a_failed_query_with_exit_9(tmp_path: Path) -> None:
    message = (
        "The rows of this check can no longer be read: the snapshot it checked is no longer "
        "in `silver.orders`."
    )
    api = _rows_api(pa.table({}), status="FAILED", error=message)

    result = invoke(make_state(tmp_path, api), "check", "rows", _RUN, _CHECK, "--env", "dev")

    assert result.exit_code == 9
    assert message in result.stderr


def test_check_rows_help_says_what_it_shows_and_what_it_needs(tmp_path: Path) -> None:
    result = invoke(make_state(tmp_path, FakeApi()), "check", "rows", "--help")
    text = " ".join(result.output.split())
    description = text.split("╭─ Arguments")[0].strip()

    assert result.exit_code == 0
    assert description == (
        "Usage: root check rows [OPTIONS] {RUN} {CHECK} Show the rows a check found in a run. "
        "These are the rows this check found in that run, as they were then, also after the "
        "table was set back. It runs as a query of yours, under your own rights, row filters "
        "and column masks: you see the rows the check found that you may read, and every other "
        "table the check's SQL reads is read as it is now. It needs the right to read the run "
        "and to submit queries, and the right to read every table the check's SQL reads: "
        "without it, the command refuses and shows neither rows nor SQL. The rows stay "
        "readable for seven days after a failed blocking check; then `lakana table maintain` "
        "removes the snapshot, and the number of rows remains in `lakana check list`. A check "
        "that read no snapshot (a view, or SQL that does not read its table) has no rows to "
        "show; the message says where to run its SQL yourself. Prints a table like "
        "`lakana sql`; --output-file writes every row to a file instead."
    )
    options = re.findall(r"--[a-z-]+", text.split("╭─ Options")[1])
    assert options == ["--env", "--output-file", "--format", "--max-rows", "--timeout", "--help"]


_WITHHELD = "1 check of a reference to a table you cannot read is not shown."


def test_check_list_counts_the_checks_it_does_not_show(tmp_path: Path) -> None:
    """The server leaves out a reference check of a target the reader may not read."""
    api = FakeApi()
    api.on("GET", _CHECKS, json={**_page(result_body("positive")), "hidden": 1})
    result = invoke(
        make_state(tmp_path, api), "check", "list", "--env", "dev", env={"COLUMNS": "200"}
    )
    assert result.exit_code == 0, result.stderr
    assert "positive" in result.stdout
    assert _WITHHELD in result.stdout


def test_check_list_of_one_run_counts_the_checks_it_does_not_show(tmp_path: Path) -> None:
    api = FakeApi()
    api.on("GET", _RUN_CHECKS, json={"items": [result_body("positive")], "next_cursor": None})
    _fake_run(api, hidden=1)
    result = invoke(
        make_state(tmp_path, api),
        "check",
        "list",
        "--env",
        "dev",
        "--run",
        _RUN,
        env={"COLUMNS": "200"},
    )
    assert result.exit_code == 0, result.stderr
    assert _WITHHELD in result.stdout


def test_check_list_says_nothing_about_withheld_checks_when_there_are_none(
    tmp_path: Path,
) -> None:
    api = FakeApi()
    api.on("GET", _CHECKS, json=_page(result_body("positive")))
    result = invoke(make_state(tmp_path, api), "check", "list", "--env", "dev")
    assert "cannot read" not in result.stdout


def test_a_run_whose_every_check_is_withheld_says_so(tmp_path: Path) -> None:
    api = FakeApi()
    api.on("GET", _RUN_CHECKS, json={"items": [], "next_cursor": None})
    _fake_run(api, hidden=2)
    result = invoke(make_state(tmp_path, api), "check", "list", "--env", "dev", "--run", _RUN)
    assert result.stdout.splitlines() == [
        f"Run {_RUN} has no check results.",
        "2 checks of references to tables you cannot read are not shown.",
    ]
