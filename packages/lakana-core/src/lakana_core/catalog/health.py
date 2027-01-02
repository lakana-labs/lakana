"""A table's health: the numbers of its snapshot, its last maintenance, its checks and its readers.

Everything here is read from rows the platform already keeps, except the reads: the worker adds
one to a table's count for the day each time a query that read it succeeds
(`record_table_reads`), and `sweep_table_reads` removes the days past
``LAKANA_TABLE_READS__KEEP_DAYS``. A Python task reads its inputs through the query API, so its
reads are counted the same way.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from pyiceberg.table.metadata import TableMetadata
from pyiceberg.table.snapshots import Snapshot
from sqlalchemy import (
    and_,
    delete,
    false,
    func,
    literal,
    or_,
    select,
    true,
    union_all,
    update,
)
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from lakana_core.catalog.identity import resolve_table_id
from lakana_core.catalog.maintenance import COMPACT
from lakana_core.catalog.table_locks import lock_tables_in_id_order
from lakana_core.compaction_mark import compaction_of
from lakana_core.errors import ValidationError
from lakana_core.identifiers import NamespacePath
from lakana_core.models import (
    CheckOutcome,
    CheckResult,
    Principal,
    QueryRun,
    QueryRunStatus,
    RollbackOutcome,
    Table,
    TableRead,
    WriteMode,
)

if TYPE_CHECKING:
    from lakana_core.catalog.health_read import SignalView

__all__ = [
    "CheckHealth",
    "LastCompaction",
    "LastMaintenance",
    "Reader",
    "SnapshotStats",
    "StoredStats",
    "TableHealth",
    "check_health",
    "last_runs",
    "latest_checks",
    "readers",
    "record_table_reads",
    "snapshot_rows",
    "snapshot_stats",
    "stored_stats",
    "sweep_table_reads",
]


@dataclass(frozen=True)
class SnapshotStats:
    """What the current snapshot of a table says about it.

    Parameters
    ----------
    last_write_at
        When the snapshot was committed; `None` without a snapshot.
    row_count
        The rows of the table (``total-records``); `None` when the summary does not say.
    size_bytes
        The size of its data files (``total-files-size``); `None` when the summary does not say.
    file_count
        Its data files (``total-data-files``); `None` when the summary does not say.
    """

    last_write_at: datetime | None
    row_count: int | None
    size_bytes: int | None
    file_count: int | None


def _whole_number(value: object) -> int | None:
    """Read a summary entry as a count.

    The summary is written by the committing client, so it is not trusted to be a number.

    Parameters
    ----------
    value
        The entry.

    Returns
    -------
    int or None
        The value as a whole number of zero or more; `None` for a missing, non-numeric or
        negative entry.
    """
    try:
        number = int(str(value))
    except ValueError:
        return None
    return number if number >= 0 else None


def snapshot_stats(metadata: TableMetadata) -> SnapshotStats:
    """Read the numbers a table's current snapshot carries.

    Parameters
    ----------
    metadata
        The table's current metadata.

    Returns
    -------
    SnapshotStats
        All `None` for a table without a snapshot.
    """
    snapshot = (
        None
        if metadata.current_snapshot_id is None
        else metadata.snapshot_by_id(metadata.current_snapshot_id)
    )
    if snapshot is None:
        return SnapshotStats(None, None, None, None)
    summary: Mapping[str, Any] = {} if snapshot.summary is None else snapshot.summary
    try:
        mark = compaction_of(snapshot)
        last_write_at = (
            datetime.fromtimestamp(snapshot.timestamp_ms / 1000, tz=UTC)
            if mark is None
            else mark.data_committed_at
        )
    except (ValueError, OverflowError, OSError):
        last_write_at = None
    return SnapshotStats(
        last_write_at=last_write_at,
        row_count=_whole_number(summary.get("total-records")),
        size_bytes=_whole_number(summary.get("total-files-size")),
        file_count=_whole_number(summary.get("total-data-files")),
    )


@dataclass(frozen=True)
class StoredStats:
    """The numbers kept on a table's row, read from its metadata.

    Parameters
    ----------
    row_count
        The rows of the table; `None` without a snapshot or when the summary does not say.
    size_bytes
        The size of its data files; ``0`` without a snapshot, `None` when the summary does not
        say (a value the summary does not state is null, never guessed).
    last_write_at
        When the snapshot was committed; `None` without a snapshot.
    history_bytes
        The size of the files that only older snapshots name; see `history_bytes`.
    added_bytes
        The size of the files that the commit's own snapshots added; 0 for the sweep.
    """

    row_count: int | None
    size_bytes: int | None
    last_write_at: datetime | None
    history_bytes: int | None = None
    added_bytes: int = 0


LARGEST_SIZE = 2**62
"""A size a summary states above this is no size. Half of what a ``BIGINT`` holds, so that a
total below it plus one more size always fits: a client's summary never makes a commit fail."""


def _stated_size(snapshot: Snapshot, key: str) -> int | None:
    """Read a size from a snapshot's summary.

    Parameters
    ----------
    snapshot
        The snapshot.
    key
        The summary's entry.

    Returns
    -------
    int or None
        The size; `None` when the summary does not state one that can be stored.
    """
    size = None if snapshot.summary is None else _whole_number(snapshot.summary.get(key))
    return size if size is not None and size <= LARGEST_SIZE else None


LARGEST_ROW_HINT = 2**40
"""The most rows a read tells DuckDB's planner, about a trillion. The planner multiplies the numbers
of joined tables, so this lies far below what its own numbers hold; `LARGEST_SIZE` does not."""


def snapshot_rows(metadata: TableMetadata, snapshot_id: int | None) -> int | None:
    """Read how many rows a snapshot of a table holds, for DuckDB's planner.

    Parameters
    ----------
    metadata
        The table's metadata.
    snapshot_id
        The snapshot; `None` for a table without one.

    Returns
    -------
    int or None
        The number its summary states. The committing client wrote it, so it is good for a hint
        and never for a result; `None` when it states none, or one above `LARGEST_ROW_HINT`.
    """
    snapshot = None if snapshot_id is None else metadata.snapshot_by_id(snapshot_id)
    rows = None if snapshot is None else _stated_size(snapshot, "total-records")
    return rows if rows is not None and rows <= LARGEST_ROW_HINT else None


def history_bytes(metadata: TableMetadata) -> int | None:
    """Add up the files that a table keeps only for its older snapshots.

    Every file of a table is in the first snapshot of a line or was added by a later one, so all
    of them together are the whole size of the snapshots without a kept parent plus what every
    other snapshot added. What the current snapshot names is taken off. Subtracting what
    snapshots removed instead would be wrong after a table was set back.

    Parameters
    ----------
    metadata
        The table's metadata.

    Returns
    -------
    int or None
        The size; `None` when a snapshot does not state its sizes. Too high when lines without a
        common parent share files.
    """
    kept = {snapshot.snapshot_id for snapshot in metadata.snapshots}
    total = 0
    live = 0
    for snapshot in metadata.snapshots:
        whole = snapshot.parent_snapshot_id not in kept
        size = _stated_size(snapshot, "total-files-size" if whole else "added-files-size")
        if size is None and not whole and _adds_no_files(snapshot):
            size = 0
        if size is None:
            return None
        total += size
        if snapshot.snapshot_id == metadata.current_snapshot_id:
            now = _stated_size(snapshot, "total-files-size")
            if now is None:
                return None
            live = now
    return min(max(total - live, 0), LARGEST_SIZE)


def _adds_no_files(snapshot: Snapshot) -> bool:
    """Say whether a summary without an added size means that nothing was added.

    A writer leaves a count of zero out, so a snapshot that only deletes states no added size.

    Parameters
    ----------
    snapshot
        The snapshot.

    Returns
    -------
    bool
        `True` when it states its whole size and names no added file.
    """
    return (
        _stated_size(snapshot, "total-files-size") is not None
        and snapshot.summary is not None
        and snapshot.summary.get("added-data-files") is None
        and snapshot.summary.get("added-delete-files") is None
    )


def stored_stats(metadata: TableMetadata, added: Collection[int] = ()) -> StoredStats:
    """Read what a commit and the size sweep store on the table's row.

    One function for both, so they store the same values for the same metadata.

    Parameters
    ----------
    metadata
        The table's current metadata.
    added
        The ids of the snapshots a commit adds; their files count as written.

    Returns
    -------
    StoredStats
        ``(None, 0, None)`` for a table without a snapshot; otherwise the numbers of
        `snapshot_stats`, a size the summary does not state as `None`; with both, the history and
        the added files.
    """
    history = history_bytes(metadata)
    written = sum(
        _stated_size(snapshot, "added-files-size") or 0
        for snapshot in metadata.snapshots
        if snapshot.snapshot_id in added
    )
    written = min(written, LARGEST_SIZE)
    if metadata.current_snapshot_id is None:
        return StoredStats(None, 0, None, history, written)
    found = snapshot_stats(metadata)
    return StoredStats(found.row_count, found.size_bytes, found.last_write_at, history, written)


@dataclass(frozen=True)
class LastMaintenance:
    """The last maintenance run that changed a table.

    Parameters
    ----------
    run_id
        The query run that did it.
    finished_at
        When it ended.
    status
        ``complete``, or ``stopped`` when it ran past its time limit and stopped at a safe point
        (running maintenance again continues).
    snapshots_expired
        How many snapshots it expired.
    files_deleted
        How many orphaned files it deleted.
    bytes_deleted
        Their total size.
    tags_removed
        How many tags of failed checks it removed.
    """

    run_id: uuid.UUID
    finished_at: datetime
    status: str
    snapshots_expired: int
    files_deleted: int
    bytes_deleted: int
    tags_removed: int


@dataclass(frozen=True)
class LastCompaction:
    """The last compaction of a table, also one that found nothing to do.

    Parameters
    ----------
    run_id
        The query run that did it.
    finished_at
        When it ended.
    status
        ``complete``; ``gave_way`` to a write, maintenance or an earlier compaction; ``stopped`` at
        its time limit; or ``failed``. Files it merged before that stay merged.
    files_before
        How many small files it replaced.
    files_after
        How many files took their place.
    bytes_before
        The size of the small files.
    bytes_after
        The size of the files that took their place.
    note
        Why it did nothing or left files as they were, if it says so.
    """

    run_id: uuid.UUID
    finished_at: datetime
    status: str
    files_before: int
    files_after: int
    bytes_before: int
    bytes_after: int
    note: str | None


def _count(report: Mapping[str, Any], key: str) -> int:
    """Read a count from a stored maintenance report.

    Parameters
    ----------
    report
        The report.
    key
        The entry; a list counts its items.

    Returns
    -------
    int
        The count; 0 when the entry is missing.
    """
    value = report.get(key, 0)
    return len(value) if isinstance(value, list) else int(value or 0)


def last_runs(
    session: Session, table_id: uuid.UUID
) -> tuple[LastMaintenance | None, LastCompaction | None]:
    """Find the newest maintenance of a table that changed something, and its newest compaction.

    One statement gives both, at most one run of each, however many the table has. A dry run
    counts as neither, nor does a run whose worker was lost: it has no report, and nothing tells
    what it did. Maintenance that ended on a conflict applied nothing, and a run that failed for
    any other cause is not maintenance either. One that stopped at its time limit did remove what
    its report says, so it counts, as ``stopped``.

    Parameters
    ----------
    session
        Database session.
    table_id
        The table.

    Returns
    -------
    tuple of (LastMaintenance or None, LastCompaction or None)
        The newest of each by end time; `None` if there is none.
    """
    # Only a request for something other than maintenance itself names an operation.
    operation = QueryRun.maintenance["request"]["operation"].as_string()
    report = QueryRun.maintenance["report"]
    succeeded = QueryRun.status == QueryRunStatus.SUCCEEDED
    maintained = and_(
        operation.is_(None),
        report["conflict"].as_boolean().is_not(true()),
        or_(succeeded, report["stopped"].as_boolean().is_(true())),
    )
    newest = [
        select(
            literal(compacts).label("compacts"),
            QueryRun.id.label("run_id"),
            succeeded.label("succeeded"),
            QueryRun.finished_at.label("finished_at"),
            QueryRun.maintenance.label("maintenance"),
        )
        .where(
            QueryRun.write_mode == WriteMode.MAINTAIN,
            QueryRun.target_table_id == table_id,
            QueryRun.finished_at.is_not(None),
            QueryRun.status.in_([QueryRunStatus.SUCCEEDED, QueryRunStatus.FAILED]),
            counts,
            report["dry_run"].as_boolean().is_(false()),
        )
        .order_by(QueryRun.finished_at.desc(), QueryRun.id)
        .limit(1)
        .subquery()
        for compacts, counts in ((False, maintained), (True, operation == COMPACT))
    ]
    maintenance: LastMaintenance | None = None
    compaction: LastCompaction | None = None
    for row in session.execute(union_all(*(select(each) for each in newest))):
        if row.compacts:
            compaction = _compaction(
                row.run_id, row.succeeded, row.finished_at, row.maintenance["report"]
            )
        else:
            maintenance = _maintenance(row.run_id, row.finished_at, row.maintenance["report"])
    return maintenance, compaction


def _maintenance(
    run_id: uuid.UUID, finished_at: datetime, report: Mapping[str, Any]
) -> LastMaintenance:
    """Say what a maintenance run did that changed something.

    Parameters
    ----------
    run_id
        The run.
    finished_at
        When it ended.
    report
        Its report.

    Returns
    -------
    LastMaintenance
        What it did and how it ended.
    """
    return LastMaintenance(
        run_id=run_id,
        finished_at=finished_at,
        status="stopped" if report.get("stopped") else "complete",
        snapshots_expired=_count(report, "snapshots_expired"),
        files_deleted=_count(report, "files_deleted"),
        bytes_deleted=_count(report, "bytes_deleted"),
        tags_removed=_count(report, "tags_removed"),
    )


def _compaction(
    run_id: uuid.UUID, succeeded: bool, finished_at: datetime, report: Mapping[str, Any]
) -> LastCompaction:
    """Say what a compaction did.

    Parameters
    ----------
    run_id
        The run.
    succeeded
        Whether it succeeded.
    finished_at
        When it ended.
    report
        Its report.

    Returns
    -------
    LastCompaction
        What it did and how it ended.
    """
    if succeeded:
        status = "gave_way" if report.get("conflict") else "complete"
    else:
        status = "stopped" if report.get("stopped") else "failed"
    return LastCompaction(
        run_id=run_id,
        finished_at=finished_at,
        status=status,
        files_before=_count(report, "files_before"),
        files_after=_count(report, "files_after"),
        bytes_before=_count(report, "bytes_before"),
        bytes_after=_count(report, "bytes_after"),
        note=report.get("note"),
    )


@dataclass(frozen=True)
class CheckHealth:
    """The newest result of one check of a table.

    Parameters
    ----------
    name
        ``<table>/<check>``.
    check
        The check's short name.
    run_id
        The run it belongs to.
    outcome
        ``passed``, ``failed``, ``warned`` or ``errored``.
    on_failure
        ``block``, ``keep`` or ``warn``.
    failing_rows
        The count of rows that are wrong, when the check ran.
    error
        Why the check could not run.
    rollback_outcome
        What the rollback after a failed blocking check did, if there was one.
    kept
        The check failed or errored and its `keep` setting left the data in the table.
    not_published
        The rollback left the table not published.
    finished_at
        When the check ended.
    generated
        Whether the check was generated from the asset's header (`key:`, `references:`)
        rather than written under `checks/`.
    """

    name: str
    check: str
    run_id: uuid.UUID
    outcome: str
    on_failure: str
    failing_rows: int | None
    error: str | None
    rollback_outcome: str | None
    kept: bool
    not_published: bool
    finished_at: datetime
    generated: bool


def latest_checks(session: Session, table_id: uuid.UUID) -> list[CheckHealth]:
    """List the newest result of each check of a table.

    Parameters
    ----------
    session
        Database session.
    table_id
        The table.

    Returns
    -------
    list of CheckHealth
        One per check, by check name. Of two results that ended together, the one with the
        greater id.
    """
    # Only the newest row of each check is read, not the table's whole check history.
    ranked = (
        select(
            CheckResult.id,
            func.row_number()
            .over(
                partition_by=CheckResult.check_name,
                order_by=(CheckResult.finished_at.desc(), CheckResult.id.desc()),
            )
            .label("position"),
        )
        .where(CheckResult.table_id == table_id)
        .subquery()
    )
    rows = session.scalars(
        select(CheckResult)
        .join(ranked, ranked.c.id == CheckResult.id)
        .where(ranked.c.position == 1)
        .execution_options(populate_existing=True)
    )
    newest = {row.check_name: row for row in rows}
    return [check_health(row) for _, row in sorted(newest.items())]


def check_health(row: CheckResult) -> CheckHealth:
    """Describe one stored check result.

    Parameters
    ----------
    row
        The result.

    Returns
    -------
    CheckHealth
        The result as the API shows it.
    """
    return CheckHealth(
        name=row.check_name,
        check=row.check_name.rpartition("/")[2],
        run_id=row.run_id,
        outcome=row.outcome.value,
        on_failure=row.on_failure,
        failing_rows=row.failing_rows,
        error=row.error,
        rollback_outcome=None if row.rollback_outcome is None else row.rollback_outcome.value,
        kept=row.on_failure == "keep"
        and row.outcome in {CheckOutcome.FAILED, CheckOutcome.ERRORED},
        not_published=row.rollback_outcome is RollbackOutcome.UNPUBLISHED,
        finished_at=row.finished_at,
        generated=row.generated,
    )


@dataclass(frozen=True)
class Reader:
    """A principal's use of a table over a window.

    Parameters
    ----------
    principal
        The principal's name.
    read_count
        How many of its succeeded queries named the table.
    last_read_at
        When the last of them completed.
    """

    principal: str
    read_count: int
    last_read_at: datetime


def readers(session: Session, table_id: uuid.UUID, *, days: int, now: datetime) -> list[Reader]:
    """List who read a table in the last `days` UTC days, today included.

    Parameters
    ----------
    session
        Database session.
    table_id
        The table.
    days
        The length of the window in days, at least 1.
    now
        The present time.

    Returns
    -------
    list of Reader
        Most reads first, then by name.
    """
    first_day = now.astimezone(UTC).date() - timedelta(days=days - 1)
    total = func.sum(TableRead.read_count)
    rows = session.execute(
        select(Principal.name, total, func.max(TableRead.last_read_at))
        .join(Principal, Principal.id == TableRead.principal_id)
        .where(TableRead.table_id == table_id, TableRead.day >= first_day)
        .group_by(Principal.id, Principal.name)
        .order_by(total.desc(), Principal.name)
    ).all()
    return [Reader(name, int(count), last) for name, count, last in rows]


@dataclass(frozen=True)
class TableHealth:
    """What `CatalogService.table_health` returns.

    Parameters
    ----------
    days
        The window the readers cover.
    last_maintenance
        The last maintenance that changed the table, or `None`.
    checks
        The newest result of each check the caller may see.
    readers
        Who read the table; `None` for a caller who may not see the table's grants.
    hidden_checks
        How many results were left out of `checks`: generated reference checks whose target the
        caller may not read.
    signals
        The current state of each health signal, values hidden as `health_read` says.
    last_compaction
        The last compaction of the table, or `None`.
    """

    days: int
    last_maintenance: LastMaintenance | None
    checks: list[CheckHealth]
    readers: list[Reader] | None
    hidden_checks: int = 0
    signals: list[SignalView] = field(default_factory=list)
    last_compaction: LastCompaction | None = None


def record_table_reads(
    session: Session,
    *,
    environment: str,
    principal_id: uuid.UUID,
    dotted_refs: list[str],
    now: datetime,
) -> None:
    """Add one read, for today, to each table a succeeded query named.

    The caller commits, in the transaction that completes the query. A table counts once per
    query however often the query names it. A name that is not ``namespace.table`` or matches
    no table of the environment counts nothing.

    The same call moves `Table.last_read_at` of each table forward (never back), keeping
    `updated_at`. Lock order on Postgres: every table row it read, in id order and before
    anything else (`lock_tables_in_id_order`), then per table its ``table_reads`` row; the
    completion holds its `query_runs` row before. That is the order of a delete of tables
    (their rows in id order, then the counts that cascade), and of a commit (the table row, then
    the write's `query_runs` fence, which a completion that reaches this call no longer contends
    for: it returns before it when another worker holds the run). Taking the counts first would
    deadlock with a delete of the table. The table lock is its own statement, taken whatever the
    update of `last_read_at` skips: an update whose ``WHERE`` a later read already fails locks
    no row, so the completion would hold that table's counts without its row, and a deletion
    that holds the row and cascades to the counts would meet it in a cycle (#558). A table
    deleted meanwhile is not locked and counts nothing. A concurrent commit holds its table row
    only for the swap's transaction, so the completion waits briefly.

    Parameters
    ----------
    session
        Database session; nothing is committed.
    environment
        The environment the query ran in.
    principal_id
        The principal that submitted the query.
    dotted_refs
        The dotted table names the query's text names (the ``tables_touched`` of its
        ``QUERY_COMPLETED`` event).
    now
        The present time.
    """
    table_ids: set[uuid.UUID] = set()
    for dotted in dotted_refs:
        *namespace, name = dotted.split(".")
        if not namespace:
            continue
        try:
            joined = NamespacePath.from_parts(namespace).joined()
        except ValidationError:
            continue
        table_id = resolve_table_id(session, environment, joined, name)
        if table_id is not None:
            table_ids.add(table_id)
    if not table_ids:
        return
    insert = postgresql_insert if session.get_bind().dialect.name == "postgresql" else sqlite_insert
    for table_id in lock_tables_in_id_order(session, Table.id.in_(table_ids), no_key=True):
        # A sort key only: `updated_at` is kept, it is retention's clock and retention reads
        # `table_reads`. The table rows come first, then the counts: the order in which a
        # delete of the tables takes them (their rows, then the counts that cascade).
        session.execute(
            update(Table)
            .where(
                Table.id == table_id, or_(Table.last_read_at.is_(None), Table.last_read_at < now)
            )
            .values(last_read_at=now, updated_at=Table.updated_at)
            .execution_options(synchronize_session=False)
        )
        statement = insert(TableRead).values(
            id=uuid.uuid4(),
            table_id=table_id,
            principal_id=principal_id,
            day=now.astimezone(UTC).date(),
            read_count=1,
            last_read_at=now,
        )
        session.execute(
            statement.on_conflict_do_update(
                index_elements=["table_id", "principal_id", "day"],
                set_={
                    "read_count": TableRead.read_count + 1,
                    "last_read_at": statement.excluded.last_read_at,
                },
            )
        )


def sweep_table_reads(session: Session, *, keep_days: int, now: datetime) -> int:
    """Delete the counts of days that are past the kept period.

    The `keep_days` UTC days up to and including today stay.

    Parameters
    ----------
    session
        Database session; commits.
    keep_days
        The kept period in days (``LAKANA_TABLE_READS__KEEP_DAYS``).
    now
        The present time.

    Returns
    -------
    int
        How many rows were deleted.
    """
    first_kept = now.astimezone(UTC).date() - timedelta(days=keep_days - 1)
    deleted = session.execute(
        delete(TableRead).where(TableRead.day < first_kept).returning(TableRead.id)
    ).all()
    session.commit()
    return len(deleted)
