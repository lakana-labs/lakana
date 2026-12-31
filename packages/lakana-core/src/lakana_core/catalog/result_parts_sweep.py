"""Remove the parts of a task's read once its attempt is over.

A Python asset's task may read its input in parts (`QueryService.submit_query` with
``batch_rows``): the worker stores them under the run's `result_location` and only the token bound
to that attempt can read them. Once the attempt is over, nobody can, so storage need not keep
them: `sweep_task_result_parts` deletes them and clears `result_location`, and the result route
then answers that the parts were removed. It runs in the worker's housekeeping.

The worker commits the directory before it stores the first part, so the parts of a read that
failed, or whose worker died mid-read, are found too: the sweep lists the directory rather than
counting on `result_parts`. A run is taken only once it has ended, so its worker has normally
stopped writing there. One exception remains: a worker that stalled past its lease but is still
alive may store a part after the sweep listed the directory, and that part stays without a
record. The sweep runs every `LAKANA_RUN__SWEEP_INTERVAL`, so parts outlive their attempt by up to
that.

An attempt is over when its task run is no longer `RUNNING` (it ended, or was set back to wait for
a retry), when the task was claimed again since (the token's `claim` is not the task run's
`claim_count`), or when the task run or the token is gone.
"""

from __future__ import annotations

import contextlib
import logging
import uuid
from collections.abc import Callable

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from lakana_core.errors import NotFoundError
from lakana_core.models import (
    Environment,
    QueryRun,
    QueryRunStatus,
    TaskRun,
    TaskStatus,
    TaskToken,
)
from lakana_core.storage.resolver import StorageResolver

logger = logging.getLogger(__name__)


_GOLDEN = 0x9E3779B97F4A7C15F39CC0605CEDC835
"""An odd step through the id space: pass n starts at n times it, so no run stays first."""

_IDS = 2**128


def first_id_of_pass(rotation: int) -> uuid.UUID:
    """Return where in the id order a pass starts, so that no run stays first.

    Parameters
    ----------
    rotation
        A number that grows by one with each pass of the same process.

    Returns
    -------
    uuid.UUID
        The id to start at; the pass goes on from the lowest id once it reached the highest.
    """
    return uuid.UUID(int=rotation * _GOLDEN % _IDS)


def sweep_task_result_parts(
    session: Session,
    storage: StorageResolver,
    *,
    limit: int = 100,
    rotation: int = 0,
    should_stop: Callable[[], bool] = lambda: False,
) -> int:
    """Remove the parts of every task read whose attempt is over, up to `limit` runs.

    A run is taken when it asked for parts (`batch_rows`), still names their directory
    (`result_location`, committed by the worker before its first part), has ended (not `QUEUED`
    or `RUNNING`, so its worker has normally stopped writing there) and its attempt is over. That
    includes a read that failed, or whose worker died, before `result_parts` was recorded. Its
    directory is listed afresh (`list_objects`) and every object in it deleted, whatever
    `result_parts` says.

    Parameters
    ----------
    session
        Database session; each run's change is committed on its own.
    storage
        Resolves each environment's storage.
    limit
        The most runs one call looks at; the next call takes the rest.
    rotation
        A number that grows by one with each pass of the same process; it moves the point in the
        id order where the pass starts, so runs whose storage keeps failing cannot hold the
        others back for good.
    should_stop
        Called before each run; the sweep ends when it returns `True` (shutdown).

    Returns
    -------
    int
        The runs whose parts were removed. A run whose storage cannot be reached, or whose part
        cannot be deleted, is logged and kept for the next sweep.
    """
    over = or_(
        QueryRun.task_run_id.is_(None),
        TaskRun.id.is_(None),
        TaskRun.status != TaskStatus.RUNNING,
        TaskToken.id.is_(None),
        TaskToken.claim.is_(None),
        TaskToken.claim != TaskRun.claim_count,
    )
    candidates = (
        select(QueryRun.id, QueryRun.result_location, Environment.name)
        .join(Environment, Environment.id == QueryRun.environment_id)
        .outerjoin(TaskRun, TaskRun.id == QueryRun.task_run_id)
        .outerjoin(TaskToken, TaskToken.id == QueryRun.task_token_id)
        .where(
            QueryRun.batch_rows.is_not(None),
            QueryRun.result_location.is_not(None),
            QueryRun.status.not_in((QueryRunStatus.QUEUED, QueryRunStatus.RUNNING)),
            over,
        )
        .order_by(QueryRun.id)
    )
    start = first_id_of_pass(rotation)
    rows = list(session.execute(candidates.where(QueryRun.id >= start).limit(limit)).all())
    if len(rows) < limit:
        wrapped = candidates.where(QueryRun.id < start).limit(limit - len(rows))
        rows.extend(session.execute(wrapped).all())
    session.rollback()
    removed = 0
    for run_id, location, environment in rows:
        if should_stop():
            break
        assert location is not None  # nosec B101 -- the query's own filter
        if _remove(session, storage, run_id, location, environment):
            removed += 1
    return removed


def _remove(
    session: Session,
    storage: StorageResolver,
    run_id: uuid.UUID,
    location: str,
    environment: str,
) -> bool:
    """Delete every object in one run's parts directory, then clear its `result_location`.

    Parameters
    ----------
    session
        Database session; commits.
    storage
        Resolves the environment's storage.
    run_id
        The run.
    location
        Its `result_location`, the directory of its parts.
    environment
        Its environment's name.

    Returns
    -------
    bool
        Whether the directory is empty and the run says so; `False` when the listing or a
        deletion failed, which leaves the run as it was.
    """
    inside = f"{location}/"
    try:
        store = storage.for_environment(environment).storage
        # `list_objects`, not `list`: it drops a cached listing first, and a sweep that decides
        # what to delete from an old listing would clear the location over parts it never saw.
        found = [o.path for o in store.list_objects(location) if o.path.startswith(inside)]
        for path in found:
            # Gone already: another sweep, or the worker's own clean-up, got there first.
            with contextlib.suppress(NotFoundError):
                store.delete(path)
    except Exception as exc:  # one environment's storage must not stop the others
        session.rollback()
        logger.warning(
            "The parts of query run %s could not be removed (%s); the next sweep tries again.",
            run_id,
            type(exc).__name__,
        )
        return False
    session.execute(
        update(QueryRun)
        .where(QueryRun.id == run_id, QueryRun.result_location == location)
        .values(result_location=None)
    )
    session.commit()
    return True
