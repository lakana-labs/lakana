"""Tests for what the metrics of an instance are read from."""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from scripts.test_support import metrics_world
from sqlalchemy import event
from sqlalchemy.orm import Session

from lakana_core.models import Environment, QueryOrigin, QueryRun, QueryRunStatus
from lakana_core.runs import metrics
from lakana_core.runs.metrics import Facts, Work, read_facts

BASE = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
"""A time on the grid of 10 s."""


def _read(session: Session, monkeypatch: pytest.MonkeyPatch, now: datetime) -> Facts:
    """Read the facts at one moment.

    Parameters
    ----------
    session
        Database session.
    monkeypatch
        Holds the database's time.
    now
        The moment.

    Returns
    -------
    Facts
        The facts.
    """
    monkeypatch.setattr(metrics, "db_now", lambda _: now)
    return read_facts(session.connection().engine, lease_seconds=60, timeout_seconds=5)


def test_every_fact_counts_what_it_says(session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    now = metrics_world.fill(session)

    assert _read(session, monkeypatch, now) == metrics_world.FACTS


def test_an_instance_without_work_or_workers_answers_zeros(session: Session) -> None:
    facts = read_facts(session.connection().engine, lease_seconds=60, timeout_seconds=5)

    assert set(facts.work.values()) == {Work()}
    assert (facts.workers_alive, facts.workers_lost) == (0, 0)
    assert facts.memory_highest_ratio is None and facts.scheduler_silence_seconds is None
    assert set(facts.runs.values()) == set(facts.query_failures.values()) == {0}
    assert set(facts.run_seconds.counts) == set(facts.query_seconds.counts) == {0}


def test_every_statement_reads_the_window_or_the_open_work_only(session: Session) -> None:
    """The index and its columns of every read of a table that grows with the history.

    A plan that says SEARCH may still read all of it: by `task_run_id IS NULL`, say. SQLite has no
    statistics unless somebody runs ANALYZE, and nothing in Lakana does.
    """
    connection = session.connection()
    sent: list[tuple[str, tuple[object, ...]]] = []
    event.listen(
        connection.engine,
        "before_cursor_execute",
        lambda c, cur, statement, parameters, ctx, many: sent.append((statement, parameters)),
    )
    read_facts(connection.engine, lease_seconds=60, timeout_seconds=5)

    tables = "SELECT count(*) FROM sqlite_master WHERE name LIKE 'sqlite_stat%'"
    assert connection.exec_driver_sql(tables).scalar() == 0
    plans = [
        str(row[3])
        for statement, parameters in list(sent)
        if statement.startswith("SELECT")
        for row in connection.exec_driver_sql(f"EXPLAIN QUERY PLAN {statement}", parameters)
    ]
    history = re.compile(r"(SCAN|SEARCH) (runs|query_runs|task_runs|deploy_runs)\b")
    assert sorted(p.replace(" COVERING", "") for p in plans if history.match(p)) == [
        "SEARCH deploy_runs USING INDEX ix_deploy_runs_status (status=?)",
        "SEARCH query_runs USING INDEX ix_query_runs_environment_id_finished_at "
        "(environment_id=? AND finished_at>? AND finished_at<?)",
        "SEARCH query_runs USING INDEX ix_query_runs_status_created_at (status=?)",
        "SEARCH runs USING INDEX ix_runs_finished_at (finished_at>? AND finished_at<?)",
        "SEARCH runs USING INDEX sqlite_autoindex_runs_1 (id=?)",
        "SEARCH task_runs USING INDEX ix_task_runs_status (status=?)",
        "SEARCH task_runs USING INDEX ix_task_runs_status (status=?)",
    ]


def _series(
    session: Session, monkeypatch: pytest.MonkeyPatch, query: QueryRun, **moments: float
) -> list[tuple[float, int]]:
    """Read one query's traces at many moments: its age while it waits, and that it ended.

    Parameters
    ----------
    session
        Database session.
    monkeypatch
        Holds the database's time.
    query
        The only query.
    **moments
        The times to give it, in seconds after `BASE`.

    Returns
    -------
    list of tuple of (float, int)
        The oldest wait and the queries that ended, every 1.4 s, also when it leaves the window.
    """
    for name, seconds in moments.items():
        setattr(query, name, BASE + timedelta(seconds=seconds))
    session.commit()
    found = []
    for step in (*range(15, 50, 2), *range(850, 890, 2)):
        facts = _read(session, monkeypatch, BASE + timedelta(seconds=step * 0.7))
        found.append((facts.work["interactive"].oldest_wait_seconds, sum(facts.queries.values())))
    return found


@pytest.mark.parametrize("name", ["created_at", "finished_at"])
def test_no_series_of_reads_tells_a_query_s_moment_better_than_ten_seconds(
    session: Session, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """Two moments of the same 10 s look the same at every time of reading."""
    environment = Environment(
        id=uuid.uuid4(), name="dev", storage_root="file:///x", storage_options={}, properties={}
    )
    ended = name == "finished_at"
    query = QueryRun(
        id=uuid.uuid4(),
        environment_id=environment.id,
        origin=QueryOrigin.WRITTEN,
        sql_text="SELECT 1",
        status=QueryRunStatus.SUCCEEDED if ended else QueryRunStatus.QUEUED,
    )
    session.add(environment)
    session.flush()
    session.add(query)

    early = _series(session, monkeypatch, query, **{name: 1.234})
    late = _series(session, monkeypatch, query, **{name: 9.876})
    next_step = _series(session, monkeypatch, query, **{name: 10.001})

    assert early == late != next_step
    if ended:
        assert {count for _, count in early} == {0, 1}
    else:
        assert {10.0, 20.0} <= {wait for wait, _ in early}
        assert all(wait % 10 == 0 for wait, _ in early)
