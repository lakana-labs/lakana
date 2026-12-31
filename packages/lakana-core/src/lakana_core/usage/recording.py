"""Write what a worker measured to `usage_work`.

A worker holds the running totals of a day in memory and writes them again and again. Each row is
one thing on one day and keeps the id the worker made for it, so a write whose answer was lost can
be repeated: it sets the same totals. Names are looked up here, away from the work itself.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta
from itertools import islice
from typing import TypeVar

from sqlalchemy import JSON, Text, cast, column, false, func, insert, literal, select, text, update
from sqlalchemy.orm import Session

from lakana_core.models import (
    Environment,
    Repository,
    Run,
    TaskRun,
    UsageKind,
    UsageStorage,
    UsageWork,
)

OPEN_DAYS = 2
"""How many days before today a worker may still write; older ones are folded
(`lakana_core.usage.upkeep`), and a row written then would be counted twice."""

_CHUNK = 500
"""The most ids of one ``IN`` list, and the most rows of one transaction of `write_totals`."""

_JSON_ROWS = 10_000
"""The most rows of one ``INSERT`` on PostgreSQL."""

_LOCK_TIMEOUT_SECONDS = 2
"""How long a statement of the usage records waits for a lock on PostgreSQL."""

LARGEST = 2**62
"""The largest figure that is stored or answered. A process says itself what it read, so sums stop
here, inside a ``BIGINT``, instead of failing the statement that holds everyone else's rows."""

_T = TypeVar("_T")
_Number = TypeVar("_Number", int, float)


def limited(value: _Number | None, most: float = LARGEST) -> _Number | None:
    """Bring a figure into the range that can be stored and added.

    Parameters
    ----------
    value
        The figure.
    most
        The largest it may be.

    Returns
    -------
    int or float or None
        The figure, at most `most`; `None` for one below 0 and for what is not a number.
    """
    if value is None or not value >= 0:
        return None
    return min(value, type(value)(most))


def limited_bytes(value: float | None) -> int | None:
    """Bring a sum of bytes that was added up as doubles back to a whole number.

    Parameters
    ----------
    value
        The sum.

    Returns
    -------
    int or None
        The bytes, `limited`.
    """
    value = limited(value)
    return None if value is None else round(value)


@dataclass(frozen=True)
class Work:
    """One piece of work, as the worker knows it without asking the database.

    Parameters
    ----------
    kind
        What it is.
    environment_id
        Its environment; `None` for a task, whose run says it, and for idle time.
    task_run_id
        The task run it belongs to; kept in the worker's memory only.
    repository_id
        The repository of a deploy.
    name
        The table of a maintenance run, dotted.
    """

    kind: UsageKind
    environment_id: uuid.UUID | None = None
    task_run_id: uuid.UUID | None = None
    repository_id: uuid.UUID | None = None
    name: str | None = None


@dataclass(frozen=True)
class Subject:
    """What a record is about.

    Parameters
    ----------
    kind
        What it is.
    environment_id
        Its environment, if it has one that still exists.
    repository_id
        Its repository, if it has one that still exists.
    name
        The asset or the table, dotted, if there is one.
    """

    kind: UsageKind
    environment_id: uuid.UUID | None = None
    repository_id: uuid.UUID | None = None
    name: str | None = None


@dataclass(frozen=True)
class Figures:
    """What work took. The three figures of processes are `None` when nothing was measured.

    Parameters
    ----------
    worker_seconds
        The worker's time.
    failed_worker_seconds
        The time of work that ended in a failure.
    cpu_seconds
        The processor time of its processes.
    memory_gib_seconds
        The peak memory of each process times how long it ran: an upper bound.
    bytes_read
        What its processes read.
    """

    worker_seconds: float = 0.0
    failed_worker_seconds: float = 0.0
    cpu_seconds: float | None = None
    memory_gib_seconds: float | None = None
    bytes_read: int | None = None

    def plus(self, other: Figures) -> Figures:
        """Add two figures; what is unknown in both stays unknown, and no sum passes `LARGEST`.

        Parameters
        ----------
        other
            What to add.

        Returns
        -------
        Figures
            The sums.
        """
        return Figures(
            _sum(self.worker_seconds, other.worker_seconds) or 0.0,
            _sum(self.failed_worker_seconds, other.failed_worker_seconds) or 0.0,
            _sum(self.cpu_seconds, other.cpu_seconds),
            _sum(self.memory_gib_seconds, other.memory_gib_seconds),
            _sum(self.bytes_read, other.bytes_read),
        )


def _sum(one: _Number | None, other: _Number | None) -> _Number | None:
    """Add two numbers that may be unknown.

    Parameters
    ----------
    one
        A number or `None`.
    other
        A number or `None`.

    Returns
    -------
    int or float or None
        The sum of what is known, at most `LARGEST`; `None` when neither is.
    """
    if one is None or other is None:
        return limited(other if one is None else one)
    return limited(one + other)


@dataclass(frozen=True)
class DayTotal:
    """A row of `usage_work` as its worker holds it.

    Parameters
    ----------
    id
        The row's id, made by the worker.
    day
        The UTC day.
    subject
        What it is about.
    figures
        The day's total so far.
    """

    id: uuid.UUID
    day: date
    subject: Subject
    figures: Figures


def _chunks(ids: Iterable[_T]) -> Iterator[list[_T]]:
    """Cut ids into lists that fit one statement.

    Parameters
    ----------
    ids
        The ids.

    Yields
    ------
    list
        At most `_CHUNK` of them.
    """
    left = iter(ids)
    while chunk := list(islice(left, _CHUNK)):
        yield chunk


def subjects(session: Session, works: Collection[Work]) -> dict[Work, Subject]:
    """Find what pieces of work are about.

    Parameters
    ----------
    session
        Database session.
    works
        The work.

    Returns
    -------
    dict
        The subject of each. Work whose task run is gone keeps its kind alone.
    """
    tasks: dict[uuid.UUID, Subject] = {}
    for ids in _chunks({w.task_run_id for w in works if w.task_run_id is not None}):
        rows = session.execute(
            select(TaskRun.id, Run.environment_id, Run.repository_id, TaskRun.asset)
            .join(Run, Run.id == TaskRun.run_id)
            .where(TaskRun.id.in_(ids))
        )
        tasks |= {row[0]: Subject(UsageKind.TASK, *row[1:]) for row in rows}
    return {
        work: tasks.get(work.task_run_id, Subject(work.kind))
        if work.task_run_id is not None
        else Subject(work.kind, work.environment_id, work.repository_id, work.name)
        for work in works
    }


def _values(figures: Figures, kind: UsageKind) -> dict[str, float | int | None]:
    """Give the figures of a row, without those that are never kept.

    An administrator could read one person's query out of a day's processor time, memory or bytes
    by looking before and after it, so interactive queries have none of the three.

    Parameters
    ----------
    figures
        The figures.
    kind
        The row's kind.

    Returns
    -------
    dict
        The values by column.
    """
    if kind is UsageKind.INTERACTIVE:
        figures = replace(figures, cpu_seconds=None, memory_gib_seconds=None, bytes_read=None)
    return dict(vars(figures))


def hold_parents(
    session: Session,
    environments: Iterable[uuid.UUID | None],
    repositories: Iterable[uuid.UUID | None],
) -> tuple[set[uuid.UUID], set[uuid.UUID]]:
    """Keep the environments and repositories of usage rows from being removed until the commit.

    Everything that writes usage rows calls it first, and a removal locks its row before it takes
    the names off (`lakana_core.usage.upkeep.forget_environment`, `forget_repository`). So a name
    is written before a removal, which then finds it, or not at all. A row that a removal has
    locked is not waited for: the usage records give way, and a removal never deadlocks with them.

    Parameters
    ----------
    session
        Database session; a transaction that has not written yet.
    environments
        Ids of environments, `None` among them.
    repositories
        Ids of repositories, `None` among them.

    Returns
    -------
    tuple
        The ids that are gone, and the ids that are locked now: their usage waits.
    """
    if session.get_bind().dialect.name == "postgresql":
        session.execute(text(f"SET LOCAL lock_timeout = '{_LOCK_TIMEOUT_SECONDS}s'"))  # nosec B608
    else:
        # SQLite has no row locks: a write, even of nothing, takes the one lock there is.
        session.execute(update(UsageWork).where(false()).values(worker_id=None))
    gone: set[uuid.UUID] = set()
    busy: set[uuid.UUID] = set()
    for model, ids in ((Environment, environments), (Repository, repositories)):
        for chunk in _chunks(sorted({i for i in ids if i is not None})):
            these = select(model.id).where(model.id.in_(chunk))
            held = set(
                session.scalars(these.with_for_update(read=True, key_share=True, skip_locked=True))
            )
            there = set(session.scalars(these))
            gone |= set(chunk) - held - there
            busy |= there - held
    return gone, busy


def insert_rows(
    session: Session,
    model: type[UsageWork] | type[UsageStorage],
    rows: Sequence[Mapping[str, object]],
) -> None:
    """Insert usage rows quickly, because a removal may wait for the transaction.

    Parameters
    ----------
    session
        Database session.
    model
        The table.
    rows
        The rows, all with the same columns.
    """
    if not rows:
        return
    if session.get_bind().dialect.name != "postgresql":
        session.execute(insert(model), rows)
        return
    # The driver sends a statement for each row; as JSON a thousand of them are one.
    names = list(rows[0])
    types = model.__table__.c
    for start in range(0, len(rows), _JSON_ROWS):
        given = json.dumps(rows[start : start + _JSON_ROWS], default=str)
        table = (
            func.json_to_recordset(cast(literal(given, Text), JSON))
            .table_valued(*(column(name, types[name].type) for name in names))
            .render_derived(with_types=True)
        )
        session.execute(insert(model).from_select(names, select(*table.c)))


def write_totals(
    session: Session, worker_id: str, totals: Collection[DayTotal], *, today: date
) -> set[uuid.UUID]:
    """Store a worker's totals: new rows are inserted, known ones get the new figures.

    A known row's names are left alone, because a removed environment or repository clears them.

    Parameters
    ----------
    session
        Database session; commits after every `_CHUNK` rows, so that nobody waits long for it.
    worker_id
        The worker.
    totals
        Its rows, each with the whole total of its day.
    today
        The day by the database's clock; rows of days that may be folded are left out.

    Returns
    -------
    set of uuid.UUID
        The rows to try again later: their environment or repository is locked, perhaps because
        it is being removed.
    """
    oldest = today - timedelta(days=OPEN_DAYS)
    waiting: set[uuid.UUID] = set()
    for chunk in _chunks(sorted((t for t in totals if t.day >= oldest), key=lambda t: t.id)):
        gone, busy = hold_parents(
            session,
            [t.subject.environment_id for t in chunk],
            [t.subject.repository_id for t in chunk],
        )
        ready = [t for t in chunk if not {t.subject.environment_id, t.subject.repository_id} & busy]
        waiting |= {t.id for t in chunk} - {t.id for t in ready}
        ids = [t.id for t in ready]
        known = set(session.scalars(select(UsageWork.id).where(UsageWork.id.in_(ids))))
        old = [{"id": t.id, **_values(t.figures, t.subject.kind)} for t in ready if t.id in known]
        new = [_new_row(t, worker_id, gone) for t in ready if t.id not in known]
        if old:
            session.execute(update(UsageWork), old)
        insert_rows(session, UsageWork, new)
        session.commit()
    return waiting


def _new_row(total: DayTotal, worker_id: str, gone: Collection[uuid.UUID]) -> dict[str, object]:
    """Give the values of a row that is not stored yet.

    Parameters
    ----------
    total
        The total.
    worker_id
        The worker.
    gone
        The environments and repositories that no longer exist; their work gets no name.

    Returns
    -------
    dict
        The values by column.
    """
    subject = total.subject
    if subject.environment_id in gone:
        subject = Subject(subject.kind)
    elif subject.repository_id in gone:
        subject = Subject(subject.kind, subject.environment_id)
    return {
        "id": total.id,
        "day": total.day,
        "worker_id": worker_id,
        **vars(subject),
        **_values(total.figures, subject.kind),
    }
