"""What a monitoring system is told about the instance: numbers only, read in one go.

`read_facts` answers the server's metrics route (`lakana_server.metrics`). Its rules:

- **Numbers under closed lists.** Nothing a person chose leaves this module: no name, id, host,
  environment or text. A stored word is used only when it is a member of an enumeration here.
- **Facts of the instance.** Everything comes from the database, so every server answers the same.
  What ended is counted over the last `WINDOW` instead of since the beginning: rows go when an
  environment or a repository is deleted, and a total made from them would go backwards.
- **Times to 10 seconds.** Every time is put on a grid of 10 s before it is compared with another
  (`_on_grid`), so an age or a count of what ended tells the moment of a single query no better,
  however often it is read. A count of live work changes when the work does, seen once in 10 s.
- **Cheap on a large history.** About ten short statements. Those on large tables use an index to
  read only live work or the window, so the history's size does not matter.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import ColumnElement, Engine, SQLColumnExpression, case, func, select, text
from sqlalchemy.orm import InstrumentedAttribute, Session

from lakana_core.db import db_now, seconds_between
from lakana_core.models import (
    DeployRun,
    DeployStatus,
    Environment,
    QueryErrorCause,
    QueryRun,
    QueryRunStatus,
    Run,
    RunStatus,
    SchedulerLease,
    TaskRun,
    TaskStatus,
    Worker,
)
from lakana_core.models.run import SCHEDULER_LEASE_ID
from lakana_core.runs import pools
from lakana_core.runs.instance_status import replaced_by_restart
from lakana_core.runs.tasks import claimable
from lakana_core.runs.workers import alive_ids

WINDOW = timedelta(minutes=10)
"""How far back what ended is counted. Part of the meaning of every "recent" metric: a promise."""

STEP_SECONDS = 10
"""The grid of every time, as long as a server keeps one answer. It divides a minute."""

KINDS = (pools.INTERACTIVE, pools.PIPELINE)
"""The two kinds of work, in the words of `LAKANA_WORKER__TAKES`."""

ENDED = ("succeeded", "failed", "cancelled")
"""How a run or a query ends."""

UNKNOWN_CAUSE = "unknown"
"""The cause of a failed query that recorded none, or one this release does not know."""

QUERY_FAILURE_CAUSES = (
    *(cause.value for cause in QueryErrorCause if cause is not QueryErrorCause.CANCELLED),
    UNKNOWN_CAUSE,
)
"""Why a query failed; a cancelled one did not fail."""

QUERY_SECONDS = (0.1, 0.5, 1.0, 5.0, 10.0, 30.0, 60.0, 300.0, 600.0)
"""The upper bounds of the classes of a query's duration and of its wait."""

RUN_SECONDS = (10.0, 30.0, 60.0, 300.0, 600.0, 1800.0, 3600.0, 7200.0, 14400.0)
"""The upper bounds of the classes of a run's duration."""


@dataclass(frozen=True)
class Work:
    """The live work of one kind.

    Parameters
    ----------
    queued
        How much waits for a worker.
    running
        How much runs. A query of a task is part of its task.
    oldest_wait_seconds
        How long the longest-waiting one has waited, in steps of `STEP_SECONDS`; 0 when nothing
        waits.
    slots
        How much the alive workers can run at once.
    """

    queued: int = 0
    running: int = 0
    oldest_wait_seconds: float = 0.0
    slots: int = 0


@dataclass(frozen=True)
class Spread:
    """How many took at most how long.

    Parameters
    ----------
    bounds
        The upper bounds of the classes, in seconds.
    counts
        How many took at most that long, per bound; then all of them.
    """

    bounds: tuple[float, ...]
    counts: tuple[int, ...]


@dataclass(frozen=True)
class Facts:
    """What the instance does and did in the last `WINDOW`.

    Parameters
    ----------
    work
        The live work, by each of `KINDS`.
    workers_alive
        The workers whose heartbeat is younger than the lease.
    workers_lost
        The workers that stopped reporting and that no restart on their host replaced; the row of
        one goes after an hour.
    memory_highest_ratio
        The largest share of its memory limit an alive worker reported; `None` when none did.
    scheduler_silence_seconds
        The age of the scheduler role's heartbeat, in steps of `STEP_SECONDS`; `None` when no
        worker holds the role.
    runs
        The runs that ended, by each of `ENDED`.
    run_seconds
        How long those that started took.
    queries
        The interactive queries that ended, by each of `ENDED`.
    query_failures
        Those that failed, by each of `QUERY_FAILURE_CAUSES`.
    query_seconds
        How long those that started took, without their wait.
    query_wait_seconds
        How long those that started had waited for a worker.
    """

    work: Mapping[str, Work]
    workers_alive: int
    workers_lost: int
    memory_highest_ratio: float | None
    scheduler_silence_seconds: float | None
    runs: Mapping[str, int]
    run_seconds: Spread
    queries: Mapping[str, int]
    query_failures: Mapping[str, int]
    query_seconds: Spread
    query_wait_seconds: Spread


def read_facts(engine: Engine, *, lease_seconds: int, timeout_seconds: float) -> Facts:
    """Read every fact, in one transaction that writes nothing.

    Parameters
    ----------
    engine
        The metadata database.
    lease_seconds
        `LAKANA_RUN__LEASE_SECONDS`: a worker is alive while its heartbeat is younger.
    timeout_seconds
        How long one statement may take; PostgreSQL ends one that takes longer.

    Returns
    -------
    Facts
        The facts.
    """
    with Session(engine) as session:
        if pools.on_postgres(session):
            limit = int(timeout_seconds * 1000)
            session.execute(text(f"SET LOCAL statement_timeout = {limit}"))  # nosec B608
        now = db_now(session)
        workers = list(session.scalars(select(Worker)))
        living = alive_ids(session, now, lease_seconds)
        alive = [w for w in workers if w.id in living]
        starts = [(w.host, w.started_at) for w in alive]
        shares = [
            (w.memory_used_bytes or 0) / w.memory_limit_bytes
            for w in alive
            if w.memory_measured_at is not None and w.memory_limit_bytes
        ]
        beat = session.scalar(
            select(SchedulerLease.heartbeat_at).where(SchedulerLease.id == SCHEDULER_LEASE_ID)
        )
        runs, _, (run_seconds,) = _ended(
            session,
            select_from=Run,
            status=Run.status,
            where=_in_window(Run.finished_at, now),
            spreads=((Run.started_at, Run.finished_at, RUN_SECONDS),),
        )
        environments = list(session.scalars(select(Environment.id)))
        queries, failures, (query_seconds, query_wait_seconds) = _ended(
            session,
            select_from=QueryRun,
            status=QueryRun.status,
            cause=QueryRun.error_cause,
            # The environments let the index on environment and end serve every one of them. As a
            # list, not a subquery: without statistics PostgreSQL expects too many of them.
            where=(
                QueryRun.environment_id.in_(environments),
                *_in_window(QueryRun.finished_at, now),
                # Not the bare condition: for its `task_run_id IS NULL`, both databases may walk
                # the index on that column, over every query a person ever sent.
                case((pools.is_interactive(), 1), else_=0) == 1,
            ),
            spreads=(
                (QueryRun.started_at, QueryRun.finished_at, QUERY_SECONDS),
                (QueryRun.created_at, QueryRun.started_at, QUERY_SECONDS),
            ),
        )
        return Facts(
            work=_work(session, now, [w.takes for w in alive]),
            workers_alive=len(alive),
            workers_lost=sum(
                not replaced_by_restart(w.host, w.heartbeat_at, starts)
                for w in workers
                if w.id not in living
            ),
            memory_highest_ratio=max(shares, default=None),
            scheduler_silence_seconds=None if beat is None else _age(now, beat),
            runs=runs,
            run_seconds=run_seconds,
            queries=queries,
            query_failures=failures,
            query_seconds=query_seconds,
            query_wait_seconds=query_wait_seconds,
        )


def _on_grid(moment: datetime) -> datetime:
    """Move a time back to the last full step of `STEP_SECONDS`.

    Rounding an age is not enough: read at many moments, it jumps when the exact age does, and that
    tells the start. From two times on the grid, no moment of reading tells more than the step.

    Parameters
    ----------
    moment
        The time.

    Returns
    -------
    datetime
        The start of its step.
    """
    return moment.replace(second=moment.second - moment.second % STEP_SECONDS, microsecond=0)


def _age(now: datetime, since: datetime | None) -> float:
    """Measure how long ago something was, on the grid.

    Never less than 0, also when two clocks differ.

    Parameters
    ----------
    now
        The database's current time.
    since
        The time; `None` counts as now.

    Returns
    -------
    float
        The seconds.
    """
    return 0.0 if since is None else max(0.0, (_on_grid(now) - _on_grid(since)).total_seconds())


def _in_window(
    finished_at: InstrumentedAttribute[datetime | None], now: datetime
) -> tuple[ColumnElement[bool], ColumnElement[bool]]:
    """Build "it ended in the window".

    The window is on the grid: else what ended would tell its time twice, when it comes and when it
    goes. Both ends are written out: a database without statistics takes a range with one end for a
    third of the table, and then PostgreSQL reads all of it.

    Parameters
    ----------
    finished_at
        When it ended.
    now
        The database's current time; the window ends at the grid's step before it.

    Returns
    -------
    tuple of ColumnElement[bool]
        The conditions, to be joined by `AND`.
    """
    end = _on_grid(now)
    return finished_at > end - WINDOW, finished_at <= end


def _work(session: Session, now: datetime, takes: Sequence[str]) -> dict[str, Work]:
    """Read the live work.

    Parameters
    ----------
    session
        Database session.
    now
        The database's current time.
    takes
        What each alive worker takes.

    Returns
    -------
    dict of str to Work
        By each of `KINDS`.
    """
    queued = dict.fromkeys(KINDS, 0)
    running = dict.fromkeys(KINDS, 0)
    waits = dict.fromkeys(KINDS, 0.0)

    def waiting(kind: str, count: int, oldest: datetime | None) -> None:
        """Add waiting work of one kind.

        Parameters
        ----------
        kind
            Its kind.
        count
            How much.
        oldest
            Since when the first of it waits.
        """
        queued[kind] += count
        waits[kind] = max(waits[kind], _age(now, oldest))

    kind = case((pools.is_pipeline(), pools.PIPELINE), else_=pools.INTERACTIVE).label("of_kind")
    own = func.sum(case((QueryRun.task_run_id.is_(None), 1), else_=0))
    for status, of_kind, count, without_task, oldest in session.execute(
        select(QueryRun.status, kind, func.count(), own, func.min(QueryRun.created_at))
        .where(QueryRun.status.in_((QueryRunStatus.QUEUED, QueryRunStatus.RUNNING)))
        .group_by(QueryRun.status, "of_kind")
    ):
        if status is QueryRunStatus.QUEUED:
            waiting(of_kind, count, oldest)
        else:
            running[of_kind] += without_task
    for status, count, oldest in session.execute(
        select(DeployRun.status, func.count(), func.min(DeployRun.created_at))
        .where(DeployRun.status.in_((DeployStatus.QUEUED, DeployStatus.RUNNING)))
        .group_by(DeployRun.status)
    ):
        if status is DeployStatus.QUEUED:
            waiting(pools.PIPELINE, count, oldest)
        else:
            running[pools.PIPELINE] += count
    count, oldest = session.execute(
        select(func.count(), func.min(TaskRun.ready_at))
        .select_from(TaskRun)
        .join(Run, Run.id == TaskRun.run_id)
        .where(*claimable())
    ).one()
    waiting(pools.PIPELINE, count, oldest)
    running[pools.PIPELINE] += (
        session.scalar(select(func.count()).where(TaskRun.status == TaskStatus.RUNNING)) or 0
    )
    return {
        kind: Work(
            queued=queued[kind],
            running=running[kind],
            oldest_wait_seconds=waits[kind],
            slots=sum(pools.takes_kind(each, kind) for each in takes),
        )
        for kind in KINDS
    }


_SpreadOf = tuple[SQLColumnExpression[Any], SQLColumnExpression[Any], tuple[float, ...]]
"""What is spread over classes: from when, to when, and the classes' bounds."""


def _ended(
    session: Session,
    *,
    select_from: type[Run] | type[QueryRun],
    status: InstrumentedAttribute[RunStatus] | InstrumentedAttribute[QueryRunStatus],
    where: Sequence[ColumnElement[bool]],
    spreads: Sequence[_SpreadOf],
    cause: InstrumentedAttribute[str | None] | None = None,
) -> tuple[dict[str, int], dict[str, int], list[Spread]]:
    """Count what ended, in one statement that answers one row per status and cause.

    Parameters
    ----------
    session
        Database session.
    select_from
        `Run` or `QueryRun`.
    status
        Its status.
    where
        Which rows count: those that ended in the window.
    spreads
        The durations to spread over classes.
    cause
        Why a failed one failed, when the table says it.

    Returns
    -------
    tuple
        How many by each of `ENDED`; the failed ones by each of `QUERY_FAILURE_CAUSES`; and the
        spreads, in their order.
    """
    columns: list[ColumnElement[int]] = []
    for start, end, bounds in spreads:
        seconds = seconds_between(session, start, end)
        columns += [func.sum(case((seconds <= bound, 1), else_=0)) for bound in bounds]
        columns.append(func.sum(case((seconds.is_not(None), 1), else_=0)))
    # Not the bare column: to group by it, SQLite walks the index on it, over the whole history.
    of_status = func.coalesce(status, status)
    groups = [of_status] if cause is None else [of_status, cause]
    by_status = dict.fromkeys(ENDED, 0)
    by_cause = dict.fromkeys(QUERY_FAILURE_CAUSES, 0)
    totals = [0] * len(columns)
    for row in session.execute(
        select(func.count(), *columns, *groups)
        .select_from(select_from)
        .where(*where)
        .group_by(*groups)
    ):
        ended = row[len(columns) + 1].value.lower()
        if ended not in by_status:
            continue
        by_status[ended] += row[0]
        totals = [total + int(more) for total, more in zip(totals, row[1:], strict=False)]
        if ended == "failed" and cause is not None:
            known = row[-1] if row[-1] in by_cause else UNKNOWN_CAUSE
            by_cause[known] += row[0]
    found: list[Spread] = []
    for _, _, bounds in spreads:
        size = len(bounds) + 1
        found.append(Spread(bounds, tuple(totals[:size])))
        totals = totals[size:]
    return by_status, by_cause, found
