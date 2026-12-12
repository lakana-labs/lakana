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
from typing import TYPE_CHECKING

from sqlalchemy import update
from sqlalchemy.orm import Session

from lakana_core.db import db_now
from lakana_core.drift.queue import claim_due
from lakana_core.models import TaskRun
from lakana_worker.drift_phase import handle_marker

if TYPE_CHECKING:
    from lakana_worker.tasks import RunEngine

MAX_DRIFT_PROFILES = 50
"""The most markers one sweep claims."""
DRIFT_SWEEP_MAX_SECONDS = 300.0
"""How long one sweep may run; a profile it started is finished."""


def sweep_drift(session: Session, engine: RunEngine, *, should_stop: Callable[[], bool]) -> int:
    """Profile the markers no worker profiled, one at a time.

    Taking over a marker that was claimed before also clears its task's `drift_worker` (#1069):
    the worker that ran the task is done with it, whether or not it could clear its name.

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
        rows = claim_due(session, limit=1, now=db_now(session))
        if rows and rows[0].task_run_id is not None and rows[0].attempts > 1:
            # A marker claimed before is one its task's worker gave up on: that worker is done
            # with the task, and a name it could not clear stops holding the run's readers.
            session.execute(
                update(TaskRun).where(TaskRun.id == rows[0].task_run_id).values(drift_worker=None)
            )
        session.commit()
        if not rows:
            break
        finished += handle_marker(session, engine, rows[0])
    return finished
