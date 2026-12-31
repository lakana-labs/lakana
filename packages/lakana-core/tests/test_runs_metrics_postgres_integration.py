"""The metrics on Postgres: the same facts as on SQLite, read by index, in bounded time."""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import pytest
from scripts.test_support import metrics_world
from scripts.test_support.postgres import shared_postgres
from sqlalchemy import Engine, event, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from lakana_core.config import DatabaseConfig
from lakana_core.db import create_engine
from lakana_core.runs import metrics
from lakana_core.runs.metrics import read_facts

pytestmark = pytest.mark.integration


HISTORY = {
    "query_runs": "status = 'SUCCEEDED' AND task_run_id IS NULL",
    "runs": "status = 'SUCCEEDED'",
    "task_runs": "status = 'PENDING'",
    "deploy_runs": "status = 'QUEUED'",
}
"""The tables that grow with the history, and which of their rows to copy."""


def _add_history(engine: Engine) -> None:
    """Copy one row of each table 5,000 times, ended before the window, and gather no statistics.

    Parameters
    ----------
    engine
        The database.
    """
    with engine.begin() as connection:
        for table, one in HISTORY.items():
            other = ", 'asset', 'old.' || i" if table == "task_runs" else ""
            connection.execute(text(f"ALTER TABLE {table} SET (autovacuum_enabled = false)"))
            connection.execute(
                text(
                    f"INSERT INTO {table} SELECT copy.* "
                    f"FROM (SELECT * FROM {table} WHERE {one} LIMIT 1) t, "
                    f"generate_series(1, 5000) i, jsonb_populate_record(NULL::{table}, to_jsonb(t) "
                    "|| jsonb_build_object('id', gen_random_uuid(), 'status', 'SUCCEEDED', "
                    "'finished_at', now() - interval '11 minutes' - i * interval '1 minute'"
                    f"{other})) copy"
                )
            )


def _reads(
    engine: Engine, statement: str, parameters: tuple[Any, ...]
) -> Iterator[tuple[str, str, int]]:
    """Run a statement and see how many rows it touched of the tables with a history.

    Parameters
    ----------
    engine
        The database.
    statement
        The statement.
    parameters
        Its parameters.

    Yields
    ------
    tuple of (str, str, int)
        The table (or its index), how it was read, and the rows or index entries looked at.
    """
    explain = f"EXPLAIN (ANALYZE, FORMAT JSON) {statement}"
    with engine.connect() as connection:
        answer = connection.exec_driver_sql(explain, parameters).scalar_one()
    nodes = [(answer if isinstance(answer, list) else json.loads(answer))[0]["Plan"]]
    while nodes:
        node = nodes.pop()
        nodes += node.get("Plans", [])
        table = node.get("Relation Name", "")
        index = node.get("Index Name", "")
        if table in HISTORY or any(f"_{name}_" in index for name in HISTORY):
            removed = node.get("Rows Removed by Filter", 0)
            touched = (node["Actual Rows"] + removed) * node["Actual Loops"]
            yield table, index or node["Node Type"], round(touched)


def test_postgres_answers_the_same_facts_by_index_and_ends_a_slow_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One database serves the three: the facts, the plans, and the time limit."""
    with shared_postgres(schema="orm") as database:
        engine = create_engine(DatabaseConfig(url=database.get_connection_url()))
        try:
            with Session(engine) as session:
                now = metrics_world.fill(session)
            sent: list[tuple[str, tuple[Any, ...]]] = []
            event.listen(
                engine,
                "before_cursor_execute",
                lambda c, cur, statement, parameters, ctx, many: sent.append(
                    (statement, parameters)
                ),
            )
            with monkeypatch.context() as patch:
                patch.setattr(metrics, "db_now", lambda _: now)
                facts = read_facts(engine, lease_seconds=60, timeout_seconds=5)
            assert facts == metrics_world.FACTS

            _add_history(engine)
            for statistics in ("none", "fresh"):
                for statement, parameters in [s for s in sent if s[0].startswith("SELECT")]:
                    for table, index, rows in _reads(engine, statement, parameters):
                        assert rows < 100, f"{statistics}: {table} by {index}: {rows}: {statement}"
                with engine.begin() as connection:
                    connection.execute(text("ANALYZE"))

            with engine.connect() as holder:
                holder.execute(text("LOCK TABLE workers IN ACCESS EXCLUSIVE MODE"))
                with pytest.raises(DBAPIError, match="statement timeout"):
                    read_facts(engine, lease_seconds=60, timeout_seconds=0.05)
        finally:
            engine.dispose()
