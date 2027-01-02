"""The stamp that names the task attempt which made a snapshot (#49).

A Python task writes its table through the REST API, so the worker cannot see the commit; it used
to count an attempt as succeeded when the table had changed. A change shows that somebody wrote,
not that this attempt did. Every snapshot committed under a bound task token's run context (the
claim form of `RunContext`) therefore carries the task run and the claim in its summary, and the
worker accepts a write only when it finds that stamp on the table's current branch, newer than
where the attempt started.

The stamp is written by the catalog only: `stamp_snapshots` removes every `lakana.*` property
from each snapshot a commit adds before it sets its own, so a client of the Iceberg REST catalog
cannot claim an attempt's write as its own.

A SQL task's write run (the query-run form of `RunContext`, which only the worker builds, from
`QueryRun.task_run_id`) marks its snapshots with the task run alone, without a claim: a history
write reads that mark to refuse a second write of one run (`history.written_by_run`, #253), and a
mark without a claim never proves a Python attempt's write (`written_by_attempt` wants both).

A table created without rows has no snapshot to stamp. For it the evidence is the claim of its
location (`created_by_task_run`): the create records the task run that claimed it, and only the
current attempt of a task run can still commit (the write guard re-checks the claim under lock).
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence

from pyiceberg.table.metadata import TableMetadata
from pyiceberg.table.snapshots import Snapshot, Summary
from pyiceberg.table.update import AddSnapshotUpdate, TableUpdate
from sqlalchemy import select
from sqlalchemy.orm import Session

from lakana_core.auth import RunContext
from lakana_core.models.table_location import TableLocation
from lakana_core.stored_names import (
    ENGINE_VERSION,
    LAKANA_PREFIX,
    LAKANA_VERSION,
    TASK_CLAIM,
    TASK_RUN_ID,
    check_listed,
)
from lakana_core.versions import lakana_version

TASK_RUN_PROPERTY = TASK_RUN_ID.name
"""Snapshot summary property: the task run whose attempt committed the snapshot."""
CLAIM_PROPERTY = TASK_CLAIM.name
"""Snapshot summary property: that attempt's claim (`task_runs.claim_count` when it was minted)."""
ENGINE_VERSION_PROPERTY = ENGINE_VERSION.name
"""Snapshot summary property: the DuckDB version that computed the rows, if DuckDB did."""
LAKANA_VERSION_PROPERTY = LAKANA_VERSION.name
"""Snapshot summary property: the Lakana version that wrote the snapshot."""
MAX_ANCESTORS = 100
"""The most snapshots `written_by_attempt` walks back from the current one."""


def _stamped(snapshot: Snapshot, stamp: dict[str, str]) -> Snapshot:
    """Return a copy of a snapshot whose summary carries exactly `stamp` of the `lakana.*` keys.

    Parameters
    ----------
    snapshot
        The staged snapshot.
    stamp
        Lakana's properties to set; empty to only remove those a client sent.

    Returns
    -------
    Snapshot
        `snapshot` itself when nothing changes, else a copy.
    """
    summary = snapshot.summary
    if summary is None:
        return snapshot
    check_listed(stamp, "snapshot summary")
    kept = {
        k: v for k, v in summary.additional_properties.items() if not k.startswith(LAKANA_PREFIX)
    }
    wanted = {**kept, **stamp}
    if wanted == summary.additional_properties:
        return snapshot
    return snapshot.model_copy(update={"summary": Summary(summary.operation, **wanted)})


def stamp_snapshots(
    updates: Sequence[TableUpdate],
    context: RunContext | None,
    *,
    own_write: bool = False,
    engine_version: str | None = None,
    compaction: Mapping[str, str] | None = None,
) -> list[TableUpdate]:
    """Stamp the snapshots a commit adds with the attempt that commits them and what wrote them.

    Parameters
    ----------
    updates
        The commit's updates.
    context
        The acting principal's run context. The claim form (a bound task token) stamps the task
        run and the claim; the query-run form (a SQL task's write run) stamps the task run
        only; a context with both forms or neither, and none, names no task.
    own_write
        Whether Lakana wrote the data files itself, so its version is stamped too. `False` for a
        commit of another Iceberg client, whose files Lakana did not write.
    engine_version
        The version of the query engine that computed the rows; only stamped with `own_write`.
    compaction
        The mark of a compaction (`lakana_core.catalog.compaction.compaction_stamp`), which only
        `CatalogService.commit_table` passes. It names no task: the rows are those of the
        snapshots before it.

    Returns
    -------
    list of TableUpdate
        `updates`, each `AddSnapshotUpdate` replaced by one whose summary holds the stamp or
        no reserved property; the other updates are the same objects.
    """
    stamp: dict[str, str] = {}
    if compaction is not None:
        stamp = dict(compaction)
    elif context is not None and context.claim is not None and context.query_run_id is None:
        stamp = {TASK_RUN_PROPERTY: str(context.task_run_id), CLAIM_PROPERTY: str(context.claim)}
    elif context is not None and context.query_run_id is not None and context.claim is None:
        stamp = {TASK_RUN_PROPERTY: str(context.task_run_id)}
    if own_write:
        versions = {
            ENGINE_VERSION_PROPERTY: engine_version,
            LAKANA_VERSION_PROPERTY: lakana_version(),
        }
        stamp |= {name: value for name, value in versions.items() if value is not None}
    stamped: list[TableUpdate] = []
    for update in updates:
        if isinstance(update, AddSnapshotUpdate):
            snapshot = _stamped(update.snapshot, stamp)
            if snapshot is not update.snapshot:
                update = AddSnapshotUpdate(snapshot=snapshot)
        stamped.append(update)
    return stamped


def written_by_attempt(
    metadata: TableMetadata, *, since: int | None, task_run_id: uuid.UUID, claim: int
) -> bool:
    """Tell whether an attempt's write is part of the table now.

    Walks from the current snapshot to its parents, at most `MAX_ANCESTORS`, and stops at
    `since`: a later writer may have committed on top of the attempt's snapshot, and a snapshot
    at or before `since` was there before the attempt started.

    Maintenance spares a running task's baseline, not the snapshot its attempt wrote: expired
    under a later writer's snapshot (`keep_days=0` while somebody else commits), the walk ends
    at the missing parent and the write reads as unproven. Rare, and the attempt then fails
    rather than counting somebody else's data as its own.

    Parameters
    ----------
    metadata
        The table's metadata, as read after the attempt.
    since
        The current snapshot when the attempt started; `None` when the table had none (or did
        not exist).
    task_run_id
        The attempt's task run.
    claim
        The attempt's claim.

    Returns
    -------
    bool
        Whether a snapshot on the current branch, newer than `since`, carries the attempt's stamp.
    """
    wanted = {TASK_RUN_PROPERTY: str(task_run_id), CLAIM_PROPERTY: str(claim)}
    snapshot_id = metadata.current_snapshot_id
    for _ in range(MAX_ANCESTORS):
        if snapshot_id is None or snapshot_id == since:
            return False
        snapshot = metadata.snapshot_by_id(snapshot_id)
        if snapshot is None:
            return False
        summary = snapshot.summary
        if summary is not None and all(summary.get(k) == v for k, v in wanted.items()):
            return True
        snapshot_id = snapshot.parent_snapshot_id
    return False


def last_attempts_snapshots(metadata: TableMetadata, chain: Sequence[int]) -> list[int]:
    """Keep the snapshots of a task run's chain that the attempt which wrote its tip committed.

    Every attempt's chain starts from the task run's baseline, so it holds what an earlier
    attempt committed before it failed: a partial write the last attempt replaced. A blocking
    health check judges only the last attempt's own snapshots, told by the stamp of the tip
    (`TASK_RUN_PROPERTY` and `CLAIM_PROPERTY`), which no client can set.

    Parameters
    ----------
    metadata
        The table's metadata, holding the chain.
    chain
        The task run's snapshots, the tip first.

    Returns
    -------
    list of int
        The snapshots of `chain` that carry the tip's stamp, in its order; `chain` itself when
        the tip carries no attempt's stamp (a SQL task's write, or a tip the metadata no longer
        holds).
    """
    if not chain:
        return []

    def stamp(snapshot_id: int) -> tuple[str | None, str | None]:
        """Read the attempt's stamp of one snapshot.

        Parameters
        ----------
        snapshot_id
            The snapshot.

        Returns
        -------
        tuple
            Its task run and claim properties; `None` for each it lacks.
        """
        snapshot = metadata.snapshot_by_id(snapshot_id)
        summary = None if snapshot is None else snapshot.summary
        if summary is None:
            return None, None
        return summary.get(TASK_RUN_PROPERTY), summary.get(CLAIM_PROPERTY)

    tip = stamp(chain[0])
    if None in tip:
        return list(chain)
    return [snapshot_id for snapshot_id in chain if stamp(snapshot_id) == tip]


def created_by_task_run(session: Session, table_id: uuid.UUID, task_run_id: uuid.UUID) -> bool:
    """Tell whether a task run's write created a table, by the claim of the table's location.

    Parameters
    ----------
    session
        Database session; only reads.
    table_id
        The table.
    task_run_id
        The task run.

    Returns
    -------
    bool
        Whether the table's location record names `task_run_id` as the run that claimed it.
    """
    found = session.execute(
        select(TableLocation.id)
        .where(TableLocation.table_id == table_id, TableLocation.holder_run_id == task_run_id)
        .limit(1)
    ).scalar_one_or_none()
    return found is not None
