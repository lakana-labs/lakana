"""The MCP tools that query, against the real server and worker: what is refused and filtered."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

import anyio
import httpx
import pyarrow as pa
import pytest
from fastapi.testclient import TestClient
from mcp import Client as Agent
from sqlalchemy.orm import Session

import lakana
from lakana.mcp._server import build_server
from lakana_core.grants.authorization import GrantAuthorization
from lakana_core.runs.service import task_log_path
from lakana_core.storage.resolver import StorageResolver
from lakana_worker.pipeline import run_one
from tests.api.platform.test_hidden_reference_checks import _reader, _run_with_checks

_ROWS = pa.table(
    {"id": pa.array([1, 2, 3], pa.int64()), "email": pa.array(["a@x.org", "b@x.org", "c@x.org"])}
)


@pytest.fixture
def submitted(client: TestClient) -> list[str]:
    """Let a worker run each query at once, before its submitter hears of it.

    Parameters
    ----------
    client
        The test client that every request goes through.

    Returns
    -------
    list of str
        The ids of the queries, filled as they come.
    """
    ids: list[str] = []

    def work(response: httpx.Response) -> None:
        if response.status_code == 202:
            ids.append(json.loads(response.read())["query_id"])
            with Session(client.app.state.engine) as session:
                run_one(session, uuid.UUID(ids[-1]), GrantAuthorization(session))

    client.event_hooks = {"request": [], "response": [work]}
    return ids


@pytest.fixture
def admin(lakana_client: lakana.Client, tmp_path: Path) -> lakana.Client:
    """Make the table `gold.people` in `dev`.

    Parameters
    ----------
    lakana_client
        The client of an administrator.
    tmp_path
        Where the environment stores its tables.

    Returns
    -------
    lakana.Client
        The client of the administrator, who may write to the table.
    """
    storage = {"scheme": "file", "root": f"file://{tmp_path}/lake", "options": {}}
    lakana_client.environments.create("dev", storage=storage)
    lakana_client.tables.create("dev", "gold.people", schema=_ROWS.schema)
    lakana_client.tables.append("dev", "gold.people", _ROWS)
    return lakana_client


def _call(client: lakana.Client, tool: str, **arguments: object) -> Any:  # ruff: ignore[any-type]
    """Call a tool in `dev` as an agent does.

    Parameters
    ----------
    client
        The client of the person the agent works for.
    tool
        The tool.
    **arguments
        Its other arguments.

    Returns
    -------
    CallToolResult
        The result.
    """

    async def run() -> object:
        async with Agent(build_server(client)) as agent:
            return await agent.call_tool(tool, {"environment": "dev", **arguments})

    return anyio.run(run)


def test_no_statement_that_writes_gets_through(
    admin: lakana.Client, submitted: list[str], tmp_path: Path
) -> None:
    """Not even for an administrator; the agent gets the code and the text the API stored."""
    out = tmp_path / "out.csv"
    writes = [
        "DELETE FROM gold.people",
        "INSERT INTO gold.people VALUES (4, 'd@x.org')",
        "UPDATE gold.people SET email = NULL",
        "MERGE INTO gold.people USING (SELECT 1 AS id) s ON people.id = s.id "
        "WHEN MATCHED THEN DELETE",
        "TRUNCATE gold.people",
        "DROP TABLE gold.people",
        "ALTER TABLE gold.people ADD COLUMN x INTEGER",
        "CREATE TABLE gold.copy AS SELECT * FROM gold.people",
        "CREATE VIEW gold.copy AS SELECT * FROM gold.people",
        f"COPY gold.people TO '{out}'",
        f"COPY (SELECT * FROM gold.people) TO '{out}'",
        f"EXPORT DATABASE '{tmp_path}/export'",
        f"ATTACH '{tmp_path}/other.db' AS other",
        "SET memory_limit = '1GB'",
        "PRAGMA memory_limit = '1GB'",
        "INSTALL httpfs",
        "CALL pragma_version()",
        "EXPLAIN ANALYZE DELETE FROM gold.people",
        "PREPARE d AS DELETE FROM gold.people",
        "SELECT 1; DELETE FROM gold.people",
        "WITH gone AS (DELETE FROM gold.people RETURNING *) SELECT * FROM gone",
        "/* SELECT */ DELETE FROM gold.people",
    ]
    files = set(tmp_path.iterdir())
    for sql in writes:
        result = _call(admin, "run_query", sql=sql)
        assert result.is_error, sql
        stored = admin.queries.get("dev", submitted[-1]).status()
        assert json.loads(result.content[0].text) == {
            "code": stored.error_cause,
            "detail": stored.error_message,
            "status": None,
        }
        assert (stored.status, stored.error_cause) == ("FAILED", "invalid_query"), sql
    assert len(submitted) == len(writes)
    assert [table.name for table in admin.tables.list("dev", "gold")] == ["people"]
    assert set(tmp_path.iterdir()) == files
    left = _call(admin, "run_query", sql="SELECT * FROM gold.people ORDER BY id").structured_content
    assert left["rows"] == [[str(row["id"]), row["email"]] for row in _ROWS.to_pylist()]


def test_no_query_reads_a_file_or_an_address(
    admin: lakana.Client, submitted: list[str], tmp_path: Path
) -> None:
    """The person's rights end at the tables; what the worker's machine holds is not theirs."""
    secret = tmp_path / "secret.csv"
    secret.write_text("password\nhunter2\n")
    reads = [
        f"SELECT * FROM read_csv('{secret}')",
        f"SELECT * FROM '{secret}'",
        f"SELECT * FROM read_text('{secret}')",
        f"SELECT * FROM read_blob('{secret}')",
        f"SELECT * FROM glob('{tmp_path}/*')",
        "SELECT * FROM read_csv('https://127.0.0.1:9/x.csv')",
        "SELECT * FROM 'https://127.0.0.1:9/x.parquet'",
        "SELECT * FROM read_parquet('s3://bucket/x.parquet')",
        "SELECT getenv('HOME')",
    ]
    for sql in reads:
        result = _call(admin, "run_query", sql=sql)
        assert result.is_error, sql
        stored = admin.queries.get("dev", submitted[-1]).status()
        error = json.loads(result.content[0].text)
        assert (error["code"], error["detail"]) == (stored.error_cause, stored.error_message)
        assert stored.error_cause == "invalid_query", sql
        assert "hunter2" not in error["detail"]


def test_what_the_api_cuts_is_marked_and_the_advice_reads_on(
    admin: lakana.Client, submitted: list[str]
) -> None:
    cut = _call(admin, "run_query", sql="SELECT range(1000) AS n, repeat('ab', 9000) AS t")
    answer = cut.structured_content
    assert answer["truncated"]
    assert "`n`" in answer["note"]
    assert "`t`" in answer["note"]
    assert "list_slice(column, 101, 200)" in answer["note"]
    assert answer["rows"][0][0][-1] == {"cut": True}
    more = _call(admin, "run_query", sql="SELECT list_slice(range(1000), 101, 200) AS n")
    assert more.structured_content["rows"] == [[[str(i) for i in range(100, 200)]]]
    assert not more.structured_content["truncated"]


def test_the_advice_for_a_value_without_a_start_leads_to_its_start(
    admin: lakana.Client, submitted: list[str]
) -> None:
    """A list cut for its size has few elements: reading on after the 100th would find nothing."""
    wide = "list_transform(range(50), i -> repeat('x', 200) || i)"
    fields = ", ".join(f"'a_field_with_a_long_name_{i}': {i}" for i in range(30))
    sql = f"SELECT {wide} AS n, {{{fields}}} AS s"
    answer = _call(admin, "run_query", sql=sql).structured_content
    assert answer["rows"][0][0] == {"cut": True}
    assert "Cells of `n` are cut" in answer["note"]
    assert "list_slice(column, 1, 5)" in answer["note"]
    assert "The type of `s` is cut" in answer["note"]
    sql = f"SELECT list_slice({wide}, 1, 5) AS n, typeof({{{fields}}}) AS s"
    more = _call(admin, "run_query", sql=sql).structured_content
    assert more["rows"][0][0] == ["x" * 200 + str(i) for i in range(5)]
    assert "a_field_with_a_long_name_29" in more["rows"][0][1]
    assert not more["truncated"]


def test_check_results_a_reader_may_not_see_are_counted(client: TestClient) -> None:
    """An agent that did not hear of them would say that all other checks are all there are."""
    run_id = _run_with_checks(client)
    token = _reader(client)["Authorization"].removeprefix("Bearer ")
    rita = lakana.Client(url="http://testserver", token=token, http_client=client)
    run = _call(rita, "get_run", run_id=run_id).structured_content
    assert [task["hidden_checks"] for task in run["tasks"]] == [1]
    checks = _call(rita, "get_check_results", run_id=run_id).structured_content
    assert [item["check"] for item in checks["items"]] == ["positive"]
    by_sdk = rita.checks.for_run("dev", run_id)
    assert [item["check"] for item in checks["items"]] == [result.check for result in by_sdk]
    every = _call(rita, "get_check_results").structured_content
    for answer in (run, checks, every):
        assert answer["note"].startswith("1 check result of this ")
        assert "dim_store" not in json.dumps(answer)


def test_a_log_is_read_from_its_end_to_its_beginning(
    lakana_client: lakana.Client, client: TestClient
) -> None:
    """Through the real route, with characters that a page's first byte falls into."""
    run_id = _run_with_checks(client)
    asked = {"run_id": run_id, "asset": "silver.clean"}
    empty = _call(lakana_client, "read_task_log", **asked).structured_content
    assert (empty["text"], empty["next_cursor"]) == ("", None)
    log = "".join(f"{i} 日本語ü\n" for i in range(9_000)) + "日" * 30_000
    with Session(client.app.state.engine) as session:
        StorageResolver(session).for_environment("dev").storage.write(
            task_log_path(uuid.UUID(run_id), "silver.clean"), log.encode()
        )
    pages: list[str] = []
    cursor = None
    while cursor or not pages:
        more = {"cursor": cursor} if cursor else {}
        answer = _call(lakana_client, "read_task_log", **asked, **more).structured_content
        assert 0 < len(answer["text"].encode()) <= 64 * 1024
        pages.append(answer["text"])
        cursor = answer["next_cursor"]
    assert len(pages) > 3
    assert "".join(reversed(pages)) == log


def test_a_restricted_reader_s_agent_sees_what_the_reader_sees(
    admin: lakana.Client, client: TestClient, submitted: list[str]
) -> None:
    """The row filter and the column mask of the person apply to both tools that show rows."""
    admin.principals.create("bob", "USER")
    admin.grants.grant(principal="bob", role="ANALYST", kind="ENVIRONMENT", environment="dev")
    place = {"principal": "bob", "environment": "dev", "namespace": "gold", "table": "people"}
    admin.row_filters.create(**place, expression="id > 1")
    admin.column_masks.create(**place, column="email", expression="'hidden'")
    token = admin.tokens.issue("bob", "laptop").token
    bob = lakana.Client(url="http://testserver", token=token, http_client=client)

    sql = "SELECT id, email FROM gold.people ORDER BY id"
    by_sdk = bob.queries.submit("dev", sql).page()
    asked = _call(bob, "run_query", sql=sql).structured_content
    previewed = _call(bob, "preview_table", table="gold.people").structured_content
    expected = [["2", "hidden"], ["3", "hidden"]]
    assert [list(row) for row in by_sdk.rows] == expected
    assert asked["rows"] == expected
    assert sorted(previewed["rows"]) == expected
    for answer in (asked, previewed):
        assert answer["masked_columns"] == [{"table": "gold.people", "column": "email"}]
        assert answer["row_count"] == 2

    others = admin.queries.submit("dev", sql).id
    for tool in ("get_query_result", "cancel_query"):
        refused = _call(bob, tool, query_id=others)
        assert refused.is_error
        assert json.loads(refused.content[0].text)["status"] == 404
        assert "a@x.org" not in refused.model_dump_json()
