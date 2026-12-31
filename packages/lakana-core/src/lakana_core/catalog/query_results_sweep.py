"""Delete the stored results of queries people ran, once their kept period is over.

The rows of a read are stored as one file under ``_artifacts/queries/`` in the environment's
storage. `sweep_query_results` deletes that file ``LAKANA_QUERY_RESULTS__KEEP_DAYS`` after the
query ended and clears `result_location`. The run itself stays in the history, and the result
route answers that its result has expired. It runs in the worker's housekeeping.

Only reads outside a pipeline are taken: a query a person or program submitted, a table preview
and the rows of a check result. A read of a task, the count query of a check and everything that
wrote to a table are left alone, as are tables, artifacts and task logs, which no query run's
`result_location` names.
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from lakana_core.catalog.result_parts_sweep import first_id_of_pass
from lakana_core.errors import NotFoundError
from lakana_core.models import LIVE_ENVIRONMENT, Environment, QueryOrigin, QueryRun, QueryRunStatus
from lakana_core.storage.base import Storage
from lakana_core.storage.fsspec_storage import FsspecStorage
from lakana_core.storage.resolver import StorageResolver

logger = logging.getLogger(__name__)

QUERY_RESULTS_SWEEP_MAX_SECONDS = 300.0
"""How long one pass goes on; the next pass takes the rest."""

_PER_ENVIRONMENT = 50_000
"""The most results one pass takes from one environment, more than it can delete in its time."""

_FAILURES = 3
"""After so many failures in a row the pass asks whether the environment's storage answers."""

_ORIGINS = (QueryOrigin.WRITTEN, QueryOrigin.PREVIEW, QueryOrigin.CHECK)
_STORED_RESULTS = "_artifacts/queries/"


def sweep_query_results(
    session: Session,
    storage: StorageResolver,
    *,
    now: datetime,
    keep_days: int | None,
    rotation: int = 0,
    should_stop: Callable[[], bool] = lambda: False,
    max_seconds: float = QUERY_RESULTS_SWEEP_MAX_SECONDS,
    monotonic: Callable[[], float] = time.monotonic,
) -> int:
    """Delete the stored results of reads that ended more than `keep_days` ago.

    Parameters
    ----------
    session
        Database session; each run's change is committed on its own.
    storage
        Resolves each environment's storage.
    now
        The present time.
    keep_days
        The kept period in days (``LAKANA_QUERY_RESULTS__KEEP_DAYS``), or `None` to keep every
        result.
    rotation
        A number that grows by one with each pass of the same process; each pass starts at the
        next environment and elsewhere among its results, so that neither an environment with
        many old results nor results that cannot be deleted hold the others back.
    should_stop
        Called before each result; the sweep ends when it returns `True` (shutdown).
    max_seconds
        How long the pass goes on.
    monotonic
        The clock `max_seconds` is read from.

    Returns
    -------
    int
        The results deleted. One that cannot be deleted stays for a later pass, which is
        logged once for each environment.
    """
    if keep_days is None:
        return 0
    deadline = monotonic() + max_seconds
    # A deleted environment that is restored has its results still; the next pass takes them.
    live = select(Environment.id, Environment.name).where(LIVE_ENVIRONMENT)
    names = list(session.execute(live.order_by(Environment.id)))
    start = rotation % len(names) if names else 0
    deleted = 0
    for environment_id, name in names[start:] + names[:start]:
        candidates = (
            select(QueryRun.id, QueryRun.result_location)
            .where(
                QueryRun.environment_id == environment_id,
                QueryRun.finished_at < now - timedelta(days=keep_days),
                QueryRun.status == QueryRunStatus.SUCCEEDED,
                QueryRun.result_location.startswith(_STORED_RESULTS, autoescape=True),
                QueryRun.origin.in_(_ORIGINS),
                # Runs from before `origin` existed are recorded as written by a person.
                QueryRun.write_mode.is_(None),
                QueryRun.task_run_id.is_(None),
                QueryRun.task_token_id.is_(None),
                QueryRun.batch_rows.is_(None),
            )
            .order_by(QueryRun.id)
        )
        first = first_id_of_pass(rotation)
        expired = list(
            session.execute(candidates.where(QueryRun.id >= first).limit(_PER_ENVIRONMENT))
        )
        if len(expired) < _PER_ENVIRONMENT:
            rest = candidates.where(QueryRun.id < first).limit(_PER_ENVIRONMENT - len(expired))
            expired.extend(session.execute(rest))
        session.rollback()
        kept: list[tuple[uuid.UUID, Exception]] = []
        in_a_row = 0
        over = False
        for run_id, location in expired:
            if should_stop() or monotonic() >= deadline:
                over = True
                break
            assert location is not None  # nosec B101 -- the query's own filter
            failure = _delete(session, storage, run_id, location, name)
            if failure is None:
                deleted += 1
                in_a_row = 0
                continue
            kept.append((run_id, failure))
            in_a_row += 1
            if in_a_row == _FAILURES and not _answers(storage, name):
                break
        if kept:
            logger.warning(
                "%d expired query results could not be deleted, the first of query run %s (%s); a "
                "later sweep tries again.",
                len(kept),
                kept[0][0],
                type(kept[0][1]).__name__,
            )
        if over:
            break
    return deleted


def result_can_expire(run: QueryRun) -> bool:
    """Say whether a succeeded run is a read whose stored result `sweep_query_results` takes.

    Parameters
    ----------
    run
        The run.

    Returns
    -------
    bool
        `False` for a write, a read of a task and the count query of a check, whose result, if
        they stored one, has no expiry.
    """
    return run.origin in _ORIGINS and not any(
        value is not None
        for value in (run.write_mode, run.task_run_id, run.task_token_id, run.batch_rows)
    )


def _delete(
    session: Session, storage: StorageResolver, run_id: uuid.UUID, location: str, environment: str
) -> Exception | None:
    """Delete one run's stored result, then clear its `result_location`.

    Parameters
    ----------
    session
        Database session; commits.
    storage
        Resolves the environment's storage.
    run_id
        The run.
    location
        Its `result_location`.
    environment
        Its environment's name.

    Returns
    -------
    Exception or None
        `None` once the result is gone and the run says so; else why not, and the run is as it
        was.
    """
    try:
        store = storage.for_environment(environment).storage
        store.delete(location)
    except NotFoundError as exc:
        # Gone already, as after a pass that ended between the two steps; or the storage is not
        # there (not mounted, moved), and then the result may well be.
        if not _answers(storage, environment):
            session.rollback()
            return exc
    except Exception as exc:  # one result, or one environment's storage, must not stop the others
        session.rollback()
        return exc
    # Each run has a directory of its own, which local storage would keep.
    if isinstance(store, FsspecStorage):
        store.remove_empty_directory(f"{_STORED_RESULTS}{run_id}")
    session.execute(
        update(QueryRun)
        .where(QueryRun.id == run_id, QueryRun.result_location == location)
        .values(result_location=None)
    )
    session.commit()
    return None


def stored_results_are_there(storage: Storage) -> bool:
    """Say whether a storage still holds what Lakana keeps beside the tables.

    Tells one missing result from a storage that is not mounted or was moved, where every result
    looks missing. An object storage with nothing at all left under ``_artifacts`` looks the same
    until the next pass.

    Parameters
    ----------
    storage
        An environment's storage.

    Returns
    -------
    bool
        Whether anything is under ``_artifacts``.
    """
    return any(True for _ in storage.list_children("_artifacts"))


def _answers(storage: StorageResolver, environment: str) -> bool:
    """Say whether an environment's storage is there and holds stored results.

    Parameters
    ----------
    storage
        Resolves the environment's storage.
    environment
        The environment's name.

    Returns
    -------
    bool
        `False` also when it cannot be asked.
    """
    try:
        return stored_results_are_there(storage.for_environment(environment).storage)
    except Exception:  # whatever the reason: it does not answer
        return False
