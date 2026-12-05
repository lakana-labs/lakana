"""Remove the parts of a task's read once its attempt is over.

A Python asset's task may read its input in parts (`QueryService.submit_query` with
``batch_rows``): the worker stores them under the run's `result_location` and only the token bound
to that attempt can read them. Once the attempt is over, nobody can, so storage need not keep
them: `sweep_task_result_parts` deletes them and clears `result_location`, and the result route
then answers that the parts were removed. It runs in the worker's housekeeping.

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

from lakana_core.batches import result_part_location
from lakana_core.errors import NotFoundError
from lakana_core.models import Environment, QueryRun, TaskRun, TaskStatus, TaskToken
from lakana_core.storage.resolver import StorageResolver

logger = logging.getLogger(__name__)


def sweep_task_result_parts(
    session: Session,
    storage: StorageResolver,
    *,
    limit: int = 100,
    should_stop: Callable[[], bool] = lambda: False,
) -> int:
    """Remove the parts of every task read whose attempt is over, up to `limit` runs.

    Parameters
    ----------
    session
        Database session; each run's change is committed on its own.
    storage
        Resolves each environment's storage.
    limit
        The most runs one call looks at; the next call takes the rest.
    should_stop
        Called before each run; the sweep ends when it returns `True` (shutdown).

    Returns
    -------
    int
        The runs whose parts were removed. A run whose storage cannot be reached, or whose part
        cannot be deleted, is logged and kept for the next sweep; a part already gone counts as
        removed.
    """
    over = or_(
        QueryRun.task_run_id.is_(None),
        TaskRun.id.is_(None),
        TaskRun.status != TaskStatus.RUNNING,
        TaskToken.id.is_(None),
        TaskToken.claim.is_(None),
        TaskToken.claim != TaskRun.claim_count,
    )
    rows = session.execute(
        select(QueryRun.id, QueryRun.result_location, QueryRun.result_parts, Environment.name)
        .join(Environment, Environment.id == QueryRun.environment_id)
        .outerjoin(TaskRun, TaskRun.id == QueryRun.task_run_id)
        .outerjoin(TaskToken, TaskToken.id == QueryRun.task_token_id)
        .where(QueryRun.result_parts.is_not(None), QueryRun.result_location.is_not(None), over)
        .order_by(QueryRun.id)
        .limit(limit)
    ).all()
    session.rollback()
    removed = 0
    for run_id, location, parts, environment in rows:
        if should_stop():
            break
        assert location is not None and parts is not None  # nosec B101 -- the query's own filter
        if _remove(session, storage, run_id, location, parts, environment):
            removed += 1
    return removed


def _remove(
    session: Session,
    storage: StorageResolver,
    run_id: uuid.UUID,
    location: str,
    parts: int,
    environment: str,
) -> bool:
    """Delete one run's parts, then clear its `result_location`.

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
    parts
        Its `result_parts`.
    environment
        Its environment's name.

    Returns
    -------
    bool
        Whether the parts are gone and the run says so; `False` when a deletion failed, which
        leaves the run as it was.
    """
    try:
        store = storage.for_environment(environment).storage
        for number in range(parts):
            # A part may be gone already: an earlier sweep stopped halfway.
            with contextlib.suppress(NotFoundError):
                store.delete(result_part_location(location, number))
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
