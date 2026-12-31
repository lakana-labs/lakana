"""Keep the usage records small, and record what the instance stores.

One call of `sweep_usage` in the worker's housekeeping does three things, each in transactions of
its own: it deletes the days past the kept period, writes yesterday's storage once, and folds the
days no worker writes any more into one row per thing. A step that fails does not keep the others
from running, and a sweep that stops half way goes on where it was, because each step finds its
work from the rows.
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from sqlalchemy import (
    BigInteger,
    ColumnElement,
    Double,
    cast,
    delete,
    exists,
    func,
    select,
    update,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from lakana_core.db import db_now, rowcount
from lakana_core.identifiers import NAMESPACE_SEPARATOR
from lakana_core.log_events import LogEvent, log_event
from lakana_core.models import (
    ArtifactBlob,
    EnvironmentDeployment,
    JobVersion,
    Namespace,
    Repository,
    Table,
    TableLocation,
    TableLocationState,
    TableType,
    UsageKind,
    UsageStorage,
    UsageWork,
)
from lakana_core.projects.manifest import manifest_tables
from lakana_core.usage.recording import OPEN_DAYS, hold_parents, insert_rows, limited, limited_bytes

logger = logging.getLogger(__name__)

KEEP_MONTHS = 13
"""How many whole months are kept before the running one, so that a month can be compared with the
same month a year before."""

REMOVE_BATCH = 10_000
"""The most rows one statement deletes."""

UPKEEP_MAX_SECONDS = 60.0
"""How long one call of `sweep_usage` may start new steps."""

_IDS = uuid.UUID("5b0c7c54-2f5e-4f6b-9a53-7f0f1c1d0113")
"""The namespace of the ids of storage rows."""


def oldest_kept_day(today: date) -> date:
    """Give the first day that is kept.

    Parameters
    ----------
    today
        The UTC day.

    Returns
    -------
    datetime.date
        The first day of the month `KEEP_MONTHS` before the running one.
    """
    months = today.year * 12 + today.month - 1 - KEEP_MONTHS
    return date(months // 12, months % 12 + 1, 1)


def sweep_usage(
    session: Session,
    *,
    should_stop: Callable[[], bool] = lambda: False,
    max_seconds: float = UPKEEP_MAX_SECONDS,
    clock: Callable[[], float] = time.monotonic,
) -> None:
    """Delete, record and fold what is due; a step that fails is logged, and the next one runs.

    Parameters
    ----------
    session
        Database session; commits after each step.
    should_stop
        Set at shutdown; asked before each step.
    max_seconds
        How long steps may start.
    clock
        Monotonic seconds; a test replaces it.
    """
    today = db_now(session).date()
    deadline = clock() + max_seconds

    def over() -> bool:
        """Say whether no further step may start.

        Returns
        -------
        bool
            `True` at shutdown and past the deadline.
        """
        return should_stop() or clock() >= deadline

    def store() -> bool:
        """Record yesterday's storage.

        Returns
        -------
        bool
            `False`: once is enough, whether or not it was written.
        """
        record_storage(session, today - timedelta(days=1))
        return False

    oldest, closed = oldest_kept_day(today), today - timedelta(days=OPEN_DAYS)
    # Removal comes first: the promise that old days go must not depend on the other two.
    steps: tuple[tuple[str, Callable[[], bool]], ...] = (
        ("removing old work", lambda: _remove_batch(session, UsageWork, oldest)),
        ("removing old storage", lambda: _remove_batch(session, UsageStorage, oldest)),
        ("recording the storage", store),
        ("adding up a day", lambda: _fold_oldest_day(session, closed)),
    )
    for what, more in steps:
        try:
            while not over() and more():
                pass
        except Exception as exc:
            session.rollback()
            logger.warning(
                "The usage record sweep failed while %s (%s).",
                what,
                type(exc).__name__,
                exc_info=True,
                extra=log_event(LogEvent.SWEEP_FAILED),
            )


def _remove_batch(
    session: Session, model: type[UsageWork] | type[UsageStorage], before: date
) -> bool:
    """Delete some rows of days that are no longer kept.

    Parameters
    ----------
    session
        Database session; commits.
    model
        The table.
    before
        The first day that is kept.

    Returns
    -------
    bool
        Whether there may be more.
    """
    # A row that a deletion is taking the name off is left for the next sweep, not waited for.
    old = session.scalars(
        select(model.id)
        .where(model.day < before)
        .limit(REMOVE_BATCH)
        .with_for_update(skip_locked=True)
    ).all()
    removed = rowcount(
        session.execute(
            delete(model).where(model.id.in_(old)).execution_options(synchronize_session=False)
        )
    )
    session.commit()
    return removed == REMOVE_BATCH


def _fold_oldest_day(session: Session, before: date) -> bool:
    """Replace the workers' rows of the oldest open day by one row per thing.

    Parameters
    ----------
    session
        Database session; commits.
    before
        Days from this one on are left to the workers.

    Returns
    -------
    bool
        Whether a day was folded; `False` also while one of its environments or repositories is
        being removed, and the next sweep tries again.
    """
    day = session.scalar(
        select(func.min(UsageWork.day)).where(
            UsageWork.day < before, UsageWork.worker_id.is_not(None)
        )
    )
    if day is None:
        session.rollback()
        return False
    parents = (
        session.scalars(select(column).where(UsageWork.day == day).distinct()).all()
        for column in (UsageWork.environment_id, UsageWork.repository_id)
    )
    _gone, busy = hold_parents(session, *parents)
    if busy:
        session.rollback()
        return False
    subject = (UsageWork.kind, UsageWork.environment_id, UsageWork.repository_id, UsageWork.name)
    sums = (
        UsageWork.worker_seconds,
        UsageWork.failed_worker_seconds,
        UsageWork.cpu_seconds,
        UsageWork.memory_gib_seconds,
        UsageWork.bytes_read,
    )
    rows: Sequence[Any] = session.execute(
        select(func.count(), *subject, *(func.sum(cast(column, Double)) for column in sums))
        .where(UsageWork.day == day)
        .group_by(*subject)
    ).all()
    # Two sweeps may overlap while the scheduler role changes hands: the second waits for the
    # first one's delete and then finds other rows than it added up, so it changes nothing.
    removed = rowcount(
        session.execute(
            delete(UsageWork)
            .where(UsageWork.day == day)
            .execution_options(synchronize_session=False)
        )
    )
    if removed != sum(row[0] for row in rows):
        session.rollback()
        return False
    names = [column.key for column in subject]
    insert_rows(
        session,
        UsageWork,
        [
            {
                "id": uuid.uuid4(),
                "day": day,
                "worker_id": None,
                **dict(zip(names, values, strict=True)),
                "worker_seconds": limited(seconds),
                "failed_worker_seconds": limited(failed),
                "cpu_seconds": limited(cpu),
                "memory_gib_seconds": limited(memory),
                "bytes_read": limited_bytes(size),
            }
            for _count, *values, seconds, failed, cpu, memory, size in rows
        ],
    )
    session.commit()
    return True


@dataclass(frozen=True)
class _Stored:
    """What one table, or an environment's artifacts or code, stores now.

    Parameters
    ----------
    kind
        What it is.
    environment_id
        Where it is.
    live_bytes
        What its current version takes, or the whole of a sum.
    table_id
        The table, if it is one.
    name
        The table's dotted name.
    history_bytes
        What only older versions take.
    written_total
        What was ever written.
    """

    kind: UsageKind
    environment_id: uuid.UUID
    live_bytes: int | None
    table_id: uuid.UUID | None = None
    name: str | None = None
    history_bytes: int | None = None
    written_total: int | None = None


def record_storage(session: Session, day: date) -> bool:
    """Write what every environment stores, once per day.

    Parameters
    ----------
    session
        Database session; commits.
    day
        The day that ended; what was written since the record before this one counts for it.

    Returns
    -------
    bool
        Whether it was written; `False` when the day has its records, and while an environment or
        a repository is being removed.
    """
    if session.scalar(select(exists().where(UsageStorage.day == day))):
        session.rollback()
        return False
    before = _written_before(session, day)
    repositories = _repositories(session)
    stored = list(_stored(session))
    gone, busy = hold_parents(session, (it.environment_id for it in stored), repositories.values())
    if busy:
        session.rollback()
        return False
    declared = {table: found for table, found in repositories.items() if found not in gone}
    rows = [
        {
            "id": uuid.uuid5(_IDS, f"{day}/{it.kind}/{it.environment_id}/{it.table_id}"),
            "day": day,
            "repository_id": declared.get((it.environment_id, it.name)),
            "bytes_written": _written(it.written_total, before.get(it.table_id)),
            **vars(it),
        }
        for it in stored
        if it.environment_id not in gone
    ]
    try:
        insert_rows(session, UsageStorage, rows)
        session.commit()
    except IntegrityError:
        # Another sweep wrote the day meanwhile.
        session.rollback()
        return False
    return True


def _written(total: int | None, before: int | None) -> int | None:
    """Say what was written between two readings of a total.

    Parameters
    ----------
    total
        The total now; `None` for a table that was not counted yet.
    before
        The total at the record before; `None` when there was none.

    Returns
    -------
    int or None
        The difference, never below 0.
    """
    return None if total is None else max(total - (before or 0), 0)


def _written_before(session: Session, day: date) -> Mapping[uuid.UUID | None, int | None]:
    """Read the written totals of the last record before a day.

    Parameters
    ----------
    session
        Database session.
    day
        The day.

    Returns
    -------
    Mapping
        The totals by table id.
    """
    last = select(func.max(UsageStorage.day)).where(UsageStorage.day < day).scalar_subquery()
    rows = session.execute(
        select(UsageStorage.table_id, UsageStorage.written_total).where(
            UsageStorage.day == last, UsageStorage.table_id.is_not(None)
        )
    )
    return {table_id: total for table_id, total in rows}


def _repositories(session: Session) -> dict[tuple[uuid.UUID, str | None], uuid.UUID]:
    """Find the repository whose current deployment declares each table.

    Parameters
    ----------
    session
        Database session.

    Returns
    -------
    dict
        The repository by environment and dotted table name.
    """
    found: dict[tuple[uuid.UUID, str | None], uuid.UUID] = {}
    rows = session.execute(
        select(
            EnvironmentDeployment.environment_id,
            EnvironmentDeployment.repository_id,
            JobVersion.manifest_json,
        )
        .join(JobVersion, JobVersion.id == EnvironmentDeployment.current_job_version_id)
        .execution_options(yield_per=10)
    )
    for environment_id, repository, manifest in rows:
        for table in manifest_tables(manifest):
            found[environment_id, table] = repository
    return found


def _stored(session: Session) -> Iterator[_Stored]:
    """Read what is stored now, from figures the catalog holds.

    Parameters
    ----------
    session
        Database session.

    Yields
    ------
    _Stored
        Every managed table, every dropped one in its undo period, and per environment the
        artifacts and the code archives.
    """
    for environment_id, live, table_id, path, name, history, total in session.execute(
        select(
            Namespace.environment_id,
            Table.size_bytes,
            Table.id,
            Namespace.path,
            Table.name,
            Table.history_bytes,
            Table.bytes_written_total,
        )
        .join(Namespace, Namespace.id == Table.namespace_id)
        .where(Table.table_type == TableType.ICEBERG)
    ):
        dotted = f"{path.replace(NAMESPACE_SEPARATOR, '.')}.{name}"
        yield _Stored(
            UsageKind.TABLE_STORAGE, environment_id, live, table_id, dotted, history, total
        )
    # As text, then BIGINT: `as_integer` casts to INTEGER, which a size above 2 GiB overflows.
    kept = TableLocation.dropped_table
    for environment_id, live, table_id, namespace, name, history, total in session.execute(
        select(
            TableLocation.environment_id,
            cast(kept["row", "size_bytes"].as_string(), BigInteger),
            TableLocation.table_id,
            kept["namespace"],
            kept["row", "name"].as_string(),
            cast(kept["row", "history_bytes"].as_string(), BigInteger),
            cast(kept["row", "bytes_written_total"].as_string(), BigInteger),
        ).where(
            TableLocation.state == TableLocationState.DROPPED,
            TableLocation.purge_started_at.is_(None),
            TableLocation.dropped_table.is_not(None),
        )
    ):
        dotted = ".".join([*namespace, name])
        yield _Stored(
            UsageKind.DROPPED_TABLE_STORAGE, environment_id, live, table_id, dotted, history, total
        )
    artifacts = (
        select(Namespace.environment_id, func.sum(cast(ArtifactBlob.size_bytes, Double)))
        .join(Table, Table.id == ArtifactBlob.artifact_id)
        .join(Namespace, Namespace.id == Table.namespace_id)
        .group_by(Namespace.environment_id)
    )
    code = select(
        JobVersion.environment_id, func.sum(cast(JobVersion.code_bytes, Double))
    ).group_by(JobVersion.environment_id)
    for kind, sums in ((UsageKind.ARTIFACT_STORAGE, artifacts), (UsageKind.CODE_STORAGE, code)):
        found: Sequence[Any] = session.execute(sums).all()
        for environment_id, size in found:
            yield _Stored(kind, environment_id, limited_bytes(size))


def forget_environment(session: Session, environment_id: uuid.UUID) -> None:
    """Take the names off the work of an environment that is removed for good.

    The time stays as a total without a name, so that past months still add up. Its storage rows
    go with its row.

    Parameters
    ----------
    session
        Database session, in the removal's transaction, which has locked the environment's row.
    environment_id
        The environment.
    """
    for model in (UsageWork, UsageStorage):
        _lock_in_id_order(session, model, model.environment_id == environment_id)
    session.execute(
        update(UsageWork)
        .where(UsageWork.environment_id == environment_id)
        .values(environment_id=None, repository_id=None, name=None)
        .execution_options(synchronize_session=False)
    )


def forget_repository(session: Session, repository_id: uuid.UUID) -> None:
    """Take the names of a deleted repository's assets off the records.

    The repository itself goes from them with its row, by their foreign keys. Locks the row first,
    so that no worker writes a name meanwhile (`lakana_core.usage.recording.hold_parents`).

    Parameters
    ----------
    session
        Database session, in the deletion's transaction.
    repository_id
        The repository.
    """
    session.execute(select(Repository.id).where(Repository.id == repository_id).with_for_update())
    for model in (UsageWork, UsageStorage):
        _lock_in_id_order(session, model, model.repository_id == repository_id)
    session.execute(
        update(UsageWork)
        .where(UsageWork.repository_id == repository_id)
        .values(repository_id=None, name=None)
        .execution_options(synchronize_session=False)
    )


def _lock_in_id_order(
    session: Session, model: type[UsageWork] | type[UsageStorage], mine: ColumnElement[bool]
) -> None:
    """Lock the usage rows a removal changes, so that two removals never wait for each other.

    An environment and a repository can share rows, and each statement would take them in an order
    of its own.

    Parameters
    ----------
    session
        Database session.
    model
        The table.
    mine
        The removal's rows.
    """
    rows = select(model.id).where(mine).order_by(model.id).with_for_update().subquery()
    session.execute(select(func.count()).select_from(rows))
