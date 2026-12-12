"""The housekeeping sweep of drift markers that no worker profiled (#341).

The worker that ran a writing task profiles its own markers after the task
(`lakana_worker.drift_phase.profile_own_markers`). A marker it left (the worker died, was
drained, or the profile failed and was given back) is claimed here once it is unclaimed, or its
claim is `lakana_core.drift.queue.CLAIM_SECONDS` old: at most `MAX_DRIFT_PROFILES` per sweep,
for at most `DRIFT_SWEEP_MAX_SECONDS`, oldest first.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from lakana_core.db import db_now
from lakana_core.drift.queue import CLAIM_SECONDS, DUE, claim_due
from lakana_core.models import DriftProfile, TaskRun
from lakana_worker.drift_phase import handle_marker

if TYPE_CHECKING:
    from lakana_worker.tasks import RunEngine

MAX_DRIFT_PROFILES = 50
"""The most markers one sweep claims."""
DRIFT_SWEEP_MAX_SECONDS = 300.0
"""How long one sweep may run; a profile it started is finished."""


def sweep_drift(session: Session, engine: RunEngine, *, should_stop: Callable[[], bool]) -> int:
    """Profile the markers no worker profiled, one at a time.

    Taking over a marker that was claimed before also clears its task's `drift_worker` (#1069),
    but only when every other due marker of that task holds a claim older than `CLAIM_SECONDS`
    too: then the worker that ran the task is working on none of them, and a name it could not
    clear stops holding the run's readers. While another marker is unclaimed or claimed less
    than `CLAIM_SECONDS` ago, the worker may still be on the task (a failed attempt keeps its
    claim while the worker goes on with the next marker), and the name stays.

    Parameters
    ----------
    session
        Database session; committed per marker.
    engine
        The run engine.
    should_stop
        Set at shutdown; asked before each marker.

    Returns
    -------
    int
        How many markers were finished (done or failed).
    """
    deadline = time.monotonic() + DRIFT_SWEEP_MAX_SECONDS
    finished = 0
    for _ in range(MAX_DRIFT_PROFILES):
        if should_stop() or time.monotonic() > deadline:
            break
        # One claim at a time, so a sweep that stops leaves no claim behind.
        now = db_now(session)
        rows = claim_due(session, limit=1, now=now)
        if rows and _worker_done(session, rows[0], now):
            session.execute(
                update(TaskRun).where(TaskRun.id == rows[0].task_run_id).values(drift_worker=None)
            )
        session.commit()
        if not rows:
            break
        finished += handle_marker(session, engine, rows[0])
    return finished


def _worker_done(session: Session, row: DriftProfile, now: datetime) -> bool:
    """Say whether the worker that ran a taken-over marker's task is done with all its markers.

    Parameters
    ----------
    session
        Database session.
    row
        The marker the sweep just claimed.
    now
        The database's time of the claim.

    Returns
    -------
    bool
        `True` when the marker was claimed before (its worker gave it up) and no other due
        marker of its task is unclaimed or holds a claim younger than `CLAIM_SECONDS`.
    """
    if row.task_run_id is None or row.attempts <= 1:
        return False
    worked = session.scalar(
        select(DriftProfile.id)
        .where(
            DriftProfile.task_run_id == row.task_run_id,
            DriftProfile.id != row.id,
            DriftProfile.state == DUE,
            or_(
                DriftProfile.claimed_at.is_(None),
                DriftProfile.claimed_at >= now - timedelta(seconds=CLAIM_SECONDS),
            ),
        )
        .limit(1)
    )
    return worked is None
