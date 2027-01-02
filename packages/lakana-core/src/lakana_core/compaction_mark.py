"""The mark of a compaction in a snapshot's summary, and how it is read.

A module of its own, outside `lakana_core.catalog`, because the drift profiles' queue reads the mark
and the catalog itself imports that queue. What a compaction is stands in
`lakana_core.catalog.compaction`.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from pyiceberg.table.snapshots import Operation, Snapshot

from lakana_core.stored_names import (
    COMPACTION,
    COMPACTION_ROW_BYTES,
    DATA_COMMITTED_AT,
    DATA_SNAPSHOT_ID,
)


@dataclass(frozen=True)
class Compaction:
    """What the mark of a compaction says.

    Parameters
    ----------
    run_id
        The maintenance run that made it.
    data_snapshot_id
        The last snapshot that changed rows.
    data_committed_at
        When that snapshot was committed.
    """

    run_id: uuid.UUID
    data_snapshot_id: int
    data_committed_at: datetime


def compaction_of(snapshot: Snapshot) -> Compaction | None:
    """Read the mark of a compaction that Lakana made.

    Parameters
    ----------
    snapshot
        The snapshot.

    Returns
    -------
    Compaction or None
        The mark; `None` for every other snapshot, also a ``replace`` without a whole mark.
    """
    summary = snapshot.summary
    if summary is None or summary.operation != Operation.REPLACE:
        return None
    try:
        return Compaction(
            run_id=uuid.UUID(summary[COMPACTION.name] or ""),
            data_snapshot_id=int(summary[DATA_SNAPSHOT_ID.name] or ""),
            data_committed_at=datetime.fromtimestamp(
                int(summary[DATA_COMMITTED_AT.name] or "") / 1000, tz=UTC
            ),
        )
    except (ValueError, OverflowError, OSError):
        return None


def row_bytes_of(snapshot: Snapshot) -> int | None:
    """Read what a row took in memory when a compaction wrote it.

    Parameters
    ----------
    snapshot
        The snapshot of a compaction, committed or staged.

    Returns
    -------
    int or None
        The bytes; `None` when it does not state a positive number.
    """
    stated = None if snapshot.summary is None else snapshot.summary[COMPACTION_ROW_BYTES.name]
    if stated is None or not stated.isdecimal() or len(stated) > 12:
        return None
    return int(stated) or None
