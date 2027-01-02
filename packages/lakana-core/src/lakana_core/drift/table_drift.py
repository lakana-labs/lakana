"""Judge a table's new profile against its reference, as ``drift`` health signals (#341).

The worker profiles the rows a snapshot added (`lakana_worker.drift_phase`) and hands the
profile here. Each profiled column gets one ``drift`` row, effect ``warn``, carrying the
profiled snapshot. The reference is the newest earlier profile of the table (``previous``) or
the profile of the snapshot that was current at a reference time, kept with its ``reference``
flag (`keep_reference`). The rows are added with the messages of the fired ones in one
transaction (`record_drift`), under the table's row lock, as every write of the health word.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime

from pyiceberg.table.metadata import TableMetadata
from pyiceberg.table.snapshots import Snapshot
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from lakana_core.catalog.health_jobs import queue_health_notifications, rows_to_tell
from lakana_core.catalog.health_summary import refresh_health_key
from lakana_core.drift.measures import judge_column, summary
from lakana_core.drift.profile import ColumnProfile, Profile, parse_profile
from lakana_core.drift.queue import DONE, TABLE, adds_data
from lakana_core.identifiers import NamespacePath
from lakana_core.models import DriftProfile, Namespace, Table, TableHealthSignal
from lakana_core.projects.drift import PREVIOUS, DriftConfig

SIGNAL = "drift"
"""The health signal drift records."""
REFERENCE_GONE = "reference_gone"
"""The reason of a ``no_metrics`` row whose reference time names no snapshot the table has."""
ERROR = "error"
"""The reason of the table-level ``no_metrics`` row of a profile that failed for good."""
UNREADABLE = "unreadable"
"""The reason of that row when the profile's last attempt ran out of time."""


def dotted_name(session: Session, table: Table) -> str:
    """Give a table's dotted name.

    Parameters
    ----------
    session
        Database session.
    table
        The table's row.

    Returns
    -------
    str
        ``<namespace>.<table>``.
    """
    path = session.scalar(select(Namespace.path).where(Namespace.id == table.namespace_id))
    return f"{NamespacePath.parse(str(path))}.{table.name}"


def reference_snapshot(
    metadata: TableMetadata,
    at: datetime,
    rewrites: Callable[[Snapshot, Snapshot | None], bool],
) -> Snapshot | None:
    """Find the snapshot a reference time names: the last that added data by that time.

    Parameters
    ----------
    metadata
        The table's current metadata.
    at
        The reference time.
    rewrites
        Tells of a snapshot and its parent whether it only wrote the same rows into other files
        (`lakana_core.catalog.compaction.rewrites_rows`).

    Returns
    -------
    Snapshot or None
        The newest snapshot of the table's log at or before `at`, or the nearest of its
        ancestors that added data (a compaction or a delete adds no rows to profile); `None`
        when the log has no snapshot by then, or the snapshot is expired.
    """
    limit = at.astimezone(UTC).timestamp() * 1000
    current = None
    for entry in metadata.snapshot_log:
        if entry.timestamp_ms <= limit:
            current = entry.snapshot_id
    while current is not None:
        snapshot = metadata.snapshot_by_id(current)
        if snapshot is None:
            return None
        current = snapshot.parent_snapshot_id
        parent = None if current is None else metadata.snapshot_by_id(current)
        if adds_data(snapshot) and not rewrites(snapshot, parent):
            return snapshot
    return None


def keep_reference(session: Session, table: Table, snapshot_id: int) -> DriftProfile | None:
    """Flag the done profile of a snapshot as the table's reference, when there is one.

    Parameters
    ----------
    session
        Database session; the caller commits.
    table
        The table's row.
    snapshot_id
        The reference snapshot.

    Returns
    -------
    DriftProfile or None
        The flagged profile; `None` when the snapshot has no done profile, for the worker to
        profile it once.
    """
    found = session.scalar(
        select(DriftProfile)
        .where(
            DriftProfile.table_id == table.id,
            DriftProfile.subject == TABLE,
            DriftProfile.snapshot_id == snapshot_id,
            DriftProfile.state == DONE,
            DriftProfile.profile.is_not(None),
        )
        .order_by(DriftProfile.created_at.desc(), DriftProfile.id.desc())
        .limit(1)
    )
    if found is not None:
        found.reference = True
    return found


def reference_for(
    session: Session, table: Table, config: DriftConfig, row: DriftProfile
) -> DriftProfile | None:
    """Find the profile a new profile is compared with.

    Parameters
    ----------
    session
        Database session.
    table
        The table's row.
    config
        The table's `drift:`.
    row
        The new profile's row.

    Returns
    -------
    DriftProfile or None
        For ``previous``, the done profile of the table's newest earlier snapshot (by sequence
        number, then by when it was queued: a format v1 table numbers every snapshot 0); for a
        reference time, the profile flagged as the reference (`keep_reference`). `None` when
        there is none.
    """
    query = select(DriftProfile).where(
        DriftProfile.table_id == table.id,
        DriftProfile.subject == TABLE,
        DriftProfile.state == DONE,
        DriftProfile.profile.is_not(None),
        DriftProfile.id != row.id,
    )
    if config.reference != PREVIOUS:
        query = query.where(DriftProfile.reference.is_(True))
    elif row.sequence_number is not None:
        # By sequence number first: a reference profile of an old snapshot is queued late.
        query = query.where(
            or_(
                DriftProfile.sequence_number < row.sequence_number,
                and_(
                    DriftProfile.sequence_number == row.sequence_number,
                    DriftProfile.created_at <= row.created_at,
                ),
            )
        )
    else:
        query = query.where(DriftProfile.created_at <= row.created_at)
    return session.scalar(
        query.order_by(
            DriftProfile.sequence_number.desc(),
            DriftProfile.created_at.desc(),
            DriftProfile.id.desc(),
        ).limit(1)
    )


def _counts(column: ColumnProfile) -> dict[str, object]:
    """Give what a column's row stores when it is not compared.

    Parameters
    ----------
    column
        The new column.

    Returns
    -------
    dict
        The measure and PSI (`None`), the null rate, the counts and `summary`.
    """
    rate = column.nulls / column.rows if column.rows else 0.0
    return {
        "measure": None,
        "psi": None,
        "null_rate": rate,
        "rows": column.rows,
        "nulls": column.nulls,
        "not_finite": column.not_finite,
    } | summary(column)


def judge_table_profile(
    session: Session,
    table: Table,
    row: DriftProfile,
    profile: Profile,
    config: DriftConfig,
    *,
    now: datetime,
) -> list[TableHealthSignal]:
    """Judge a table's new profile, one ``drift`` row per profiled column.

    Parameters
    ----------
    session
        Database session; read only.
    table
        The table's row.
    row
        The new profile's row, with its snapshot.
    profile
        The new profile.
    config
        The table's `drift:`.
    now
        The judgement's time, by the database's clock.

    Returns
    -------
    list of TableHealthSignal
        The rows, not added: ``no_history`` without a reference (a first profile, or a column
        the reference lacks), ``no_metrics`` (`REFERENCE_GONE`) when a reference time names no
        profile, else the column's `judge_column` state.
    """
    reference = reference_for(session, table, config, row)
    usual = None if reference is None else parse_profile(reference.profile)
    gone = reference is None and config.reference != PREVIOUS
    rows = []
    for column in profile.columns:
        old = None if usual is None else usual.column(column.name)
        observed: dict[str, object]
        band: dict[str, object] | None = None
        if old is None or reference is None:
            observed = _counts(column)
            state = "no_history"
            if gone:
                observed["reason"] = REFERENCE_GONE
                state = "no_metrics"
        else:
            judgement = judge_column(old, column, threshold=config.threshold)
            state = judgement.state
            observed = judgement.observed(column)
            band = judgement.band(old, config.threshold) | {
                "reference": config.reference,
                "reference_snapshot_id": reference.snapshot_id,
            }
        rows.append(
            _signal_row(
                table,
                row,
                column=column.name,
                state=state,
                observed=observed | {"profile_id": str(row.id)},
                band=band,
                now=now,
            )
        )
    return rows


def failure_rows(
    table: Table, row: DriftProfile, *, now: datetime, reason: str = ERROR
) -> list[TableHealthSignal]:
    """Give the row that says a profile failed for good.

    Parameters
    ----------
    table
        The table's row.
    row
        The failed profile's row.
    now
        The time, by the database's clock.
    reason
        `ERROR`, or `UNREADABLE` for a profile that ran out of time.

    Returns
    -------
    list of TableHealthSignal
        One table-level ``no_metrics`` row with the reason, not added.
    """
    return [
        _signal_row(
            table,
            row,
            column=None,
            state="no_metrics",
            observed={"reason": reason, "profile_id": str(row.id)},
            band=None,
            now=now,
        )
    ]


def _signal_row(
    table: Table,
    row: DriftProfile,
    *,
    column: str | None,
    state: str,
    observed: dict[str, object],
    band: dict[str, object] | None,
    now: datetime,
) -> TableHealthSignal:
    """Build one ``drift`` row of a profiled snapshot.

    Parameters
    ----------
    table
        The table's row.
    row
        The profile's row.
    column
        The column, or `None` for the whole table.
    state
        The state.
    observed
        What was observed.
    band
        What it was compared with.
    now
        The time.

    Returns
    -------
    TableHealthSignal
        The row, effect ``warn``.
    """
    return TableHealthSignal(
        id=uuid.uuid4(),
        environment_id=row.environment_id,
        table_id=table.id,
        signal=SIGNAL,
        column_name=column,
        snapshot_id=row.snapshot_id,
        sequence_number=row.sequence_number,
        observed=observed,
        band=band,
        state=state,
        effect="warn",
        observed_at=now,
    )


def record_drift(
    session: Session, table: Table, rows: Sequence[TableHealthSignal], *, now: datetime
) -> None:
    """Add a profile's rows, the table's health word and the messages of the fired rows.

    Parameters
    ----------
    session
        Database session; the caller commits.
    table
        The table's row.
    rows
        The rows.
    now
        When the messages are due.
    """
    if not rows:
        return
    # The table's row first, as every write that changes its stored word takes it.
    session.execute(select(Table.id).where(Table.id == table.id).with_for_update())
    session.add_all(rows)
    session.flush()
    refresh_health_key(session, table.id)
    session.add_all(
        queue_health_notifications(
            session,
            environment_id=rows[0].environment_id,
            table=dotted_name(session, table),
            rows=rows_to_tell(rows),
            now=now,
        )
    )
    session.flush()
