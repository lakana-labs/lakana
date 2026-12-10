"""The queue of profiles to compute: one `DriftProfile` row in state ``due`` each (#341).

A commit of a table that opts into drift adds a due row in its own transaction
(`mark_table_due`, called by `CatalogService.commit_table` and `_publish_table`), so the
profile cannot be lost between the write and the worker. A worker claims due rows
(`claim_due`): the worker that ran the writing task claims its own right after the task, and
the housekeeping sweep claims whatever is left. A claim stamps the row (``claimed_at``) and
counts an attempt; another worker takes a claimed row only once the claim is
`CLAIM_SECONDS` old, which is how the marker of a worker that died is taken over. An attempt
that fails keeps its claim, so the next one comes `CLAIM_SECONDS` later. After `MAX_ATTEMPTS`
the row is ``failed`` (`finish_profile`). A worker writes a row only while it still holds the
claim: `finish_profile` checks the attempts the claim counted.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime, timedelta

from pyiceberg.table.snapshots import Operation, Snapshot
from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from lakana_core.db import rowcount
from lakana_core.drift.profile import Profile
from lakana_core.models import DriftProfile, Table
from lakana_core.projects.drift import DriftConfig

MAX_ATTEMPTS = 3
"""The claims a due row gets before it is ``failed``."""
CLAIM_SECONDS = 600
"""How old a claim must be before another worker may take the row over: longer than a profile
may take (`lakana_worker.drift_phase.PROFILE_DEADLINE_SECONDS`) and its write."""
TABLE = "table"
"""The subject of a table's profile."""
DUE, DONE, FAILED = "due", "done", "failed"


def _adds_data(snapshot: Snapshot) -> bool:
    """Say whether a snapshot added rows that a profile could describe.

    Parameters
    ----------
    snapshot
        The snapshot.

    Returns
    -------
    bool
        `False` for a compaction (a ``replace`` rewrites rows without changing them) and for a
        snapshot whose summary says it added no data file; `True` when it says nothing.
    """
    summary = snapshot.summary
    if summary is None:
        return True
    if summary.operation == Operation.REPLACE:
        return False
    return summary.get("added-data-files") not in (None, "0")


def mark_table_due(
    session: Session,
    table: Table,
    snapshot: Snapshot,
    *,
    config: DriftConfig,
    now: datetime,
    environment_id: uuid.UUID,
    sequence_number: int | None,
    task_run_id: uuid.UUID | None = None,
) -> DriftProfile | None:
    """Queue the profile of a snapshot a commit makes current, unless it is not needed.

    Read without flushing, so a commit can call it before its pointer swap.

    Parameters
    ----------
    session
        Database session; the row is returned, not added.
    table
        The table's row.
    snapshot
        The snapshot the commit makes current.
    config
        The table's `drift:`.
    now
        The commit's time, by the database's clock.
    environment_id
        The table's environment.
    sequence_number
        The snapshot's sequence number (0 for a format v1 table).
    task_run_id
        The task run that writes, when a run's task commits; its worker profiles the row
        right after the task.

    Returns
    -------
    DriftProfile or None
        The due row to add; `None` for a compaction, a snapshot that added no data, and a
        table with a due or done profile newer than ``every``.
    """
    if not _adds_data(snapshot):
        return None
    with session.no_autoflush:
        recent = session.scalar(
            select(DriftProfile.id)
            .where(
                DriftProfile.table_id == table.id,
                DriftProfile.subject == TABLE,
                DriftProfile.state.in_((DUE, DONE)),
                DriftProfile.created_at > now - timedelta(seconds=config.every),
            )
            .limit(1)
        )
    if recent is not None:
        return None
    return DriftProfile(
        id=uuid.uuid4(),
        environment_id=environment_id,
        subject=TABLE,
        table_id=table.id,
        snapshot_id=snapshot.snapshot_id,
        sequence_number=sequence_number,
        task_run_id=task_run_id,
        state=DUE,
        attempts=0,
        reference=False,
        created_at=now,
    )


def claim_due(
    session: Session,
    *,
    limit: int,
    now: datetime,
    task_run_id: uuid.UUID | None = None,
    subjects: Sequence[str] = (TABLE,),
) -> list[DriftProfile]:
    """Claim due rows, oldest first, skipping those another worker holds.

    Parameters
    ----------
    session
        Database session; the claim is flushed, and the caller commits it.
    limit
        The most rows.
    now
        The database's time.
    task_run_id
        Only the rows of this task run, never claimed before: a worker's own markers.
        `None` claims any due row that is not claimed, or whose claim is `CLAIM_SECONDS` old.
    subjects
        The subjects claimed.

    Returns
    -------
    list of DriftProfile
        The claimed rows, each with one more attempt and ``claimed_at`` set; a row whose
        attempts are now above `MAX_ATTEMPTS` is the marker of a worker that died during its
        last attempt, for the caller to fail.
    """
    query = select(DriftProfile).where(
        DriftProfile.state == DUE, DriftProfile.subject.in_(tuple(subjects))
    )
    if task_run_id is not None:
        query = query.where(
            DriftProfile.task_run_id == task_run_id, DriftProfile.claimed_at.is_(None)
        )
    else:
        query = query.where(
            or_(
                DriftProfile.claimed_at.is_(None),
                DriftProfile.claimed_at < now - timedelta(seconds=CLAIM_SECONDS),
            )
        )
    rows = list(
        session.scalars(
            query.order_by(DriftProfile.created_at, DriftProfile.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
    )
    for row in rows:
        row.attempts += 1
        row.claimed_at = now
    session.flush()
    return rows


def finish_profile(
    session: Session,
    row: DriftProfile,
    profile: Profile | None,
    *,
    failed: bool,
    now: datetime,
    attempt: int,
) -> bool:
    """Store a profile, or mark the row failed, if the row is still this claim's.

    A claim older than `CLAIM_SECONDS` may have been taken over by another worker, which counted
    an attempt: a row no longer due, or with other attempts than the claim's, is left to its
    holder, and nothing is written.

    Parameters
    ----------
    session
        Database session; the caller commits. ``row`` is expired, to be read again.
    row
        The claimed row.
    profile
        The profile; `None` for a failed row.
    failed
        Whether the row failed for good.
    now
        The database's time.
    attempt
        The row's attempts when it was claimed (`claim_due`): the claim's mark.

    Returns
    -------
    bool
        Whether the row was written; `False` when the claim was taken over or the row is gone.
    """
    written = rowcount(
        session.execute(
            update(DriftProfile)
            .where(
                DriftProfile.id == row.id,
                DriftProfile.state == DUE,
                DriftProfile.attempts == attempt,
            )
            .values(
                state=FAILED if failed else DONE,
                profile=None if profile is None else profile.to_json(),
                read=None,
                claimed_at=None,
                done_at=now,
            )
            .execution_options(synchronize_session=False)
        )
    )
    session.expire(row)
    return written == 1


def forget_references(session: Session, table_id: uuid.UUID) -> None:
    """Drop the reference flag of a table's profiles, when no setting names one any more.

    The profiles are then kept no longer than any other (`lakana_core.catalog.health_sweep`).

    Parameters
    ----------
    session
        Database session; the caller commits.
    table_id
        The table.
    """
    session.execute(
        update(DriftProfile)
        .where(
            DriftProfile.table_id == table_id,
            DriftProfile.subject == TABLE,
            DriftProfile.reference.is_(True),
        )
        .values(reference=False)
        .execution_options(synchronize_session=False)
    )
