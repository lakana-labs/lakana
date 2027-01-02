"""Profile the drift markers of a table after a write, and judge them (#341).

A commit of a table that opts into drift queues a due `DriftProfile` row
(`lakana_core.drift.queue.mark_table_due`). The worker that ran the writing task profiles its
own markers right after the task's outcome is recorded, outside the task's lease
(`profile_own_markers`); the housekeeping sweep takes what is left (`lakana_worker.drift_sweep`).

A profile covers the rows the snapshot added: the data files its manifests add, read by field
id in one aggregate query in a query child (`lakana_worker.profiles`), as the system and with
no policy: the profile is stored, and who sees what of it is decided when it is read. The
profile is judged against its reference and the ``drift`` rows and their messages are added
in one transaction (`lakana_core.drift.table_drift`). A profile that fails is tried again by
the sweep once its claim is old, and after `MAX_ATTEMPTS` it is ``failed`` with one table-level
``no_metrics`` row. Nothing here fails the task.
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Callable
from datetime import datetime
from typing import TYPE_CHECKING

from pyiceberg.io import FileIO
from pyiceberg.table.metadata import TableMetadata
from pyiceberg.table.snapshots import Snapshot
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from lakana_core.catalog.compaction import compare_deadline, rewrites_rows
from lakana_core.catalog.field_ids import ListingTimedOut, added_data_files, read_fields
from lakana_core.catalog.metadata import read_metadata
from lakana_core.db import db_now
from lakana_core.drift.profile import MAX_PROFILE_COLUMNS, Profile, kind_of
from lakana_core.drift.queue import (
    DONE,
    MAX_ATTEMPTS,
    TABLE,
    claim_due,
    finish_profile,
)
from lakana_core.drift.table_drift import (
    ERROR,
    UNREADABLE,
    dotted_name,
    failure_rows,
    judge_table_profile,
    keep_reference,
    record_drift,
    reference_snapshot,
)
from lakana_core.identifiers import shown
from lakana_core.models import DriftProfile, Environment, Namespace, Table, TaskRun
from lakana_core.projects.drift import PREVIOUS, DriftConfig, stored_drift
from lakana_core.query_rewrite import TableSource, rewrite_query
from lakana_core.storage.resolver import (
    ResolvedStorage,
    StorageResolver,
    is_id_suffixed_location,
    is_owned_by_location_given_nested,
    is_within_location,
    nested_locations_within,
    table_root_from_metadata_location,
)
from lakana_worker.executor import QueryTimeout, execute_query, signed_address_seconds
from lakana_worker.model_drift_phase import fail_model_marker, handle_model_marker
from lakana_worker.pipeline import snapshot_ancestors
from lakana_worker.profiles import ProfileRead, profile_sql, profiles_from_rows

if TYPE_CHECKING:
    from lakana_core.config import QueryLimitsConfig
    from lakana_worker.tasks import RunEngine

logger = logging.getLogger(__name__)

PROFILE_DEADLINE_SECONDS = 120
"""How long one profile may take: listing the added files and the query together."""
MAX_OWN_MARKERS = 10
"""The most markers a worker profiles after one task; the sweep takes the rest."""


def _limits_until(engine: RunEngine, deadline: float) -> QueryLimitsConfig:
    """Give the query limits, with a time limit of at most what is left of a profile.

    Parameters
    ----------
    engine
        The run engine, for the worker's limits.
    deadline
        When the profile's time is up, on `time.monotonic`.

    Returns
    -------
    QueryLimitsConfig
        The limits.
    """
    left = max(1, int(deadline - time.monotonic()))
    return engine.settings.limits.model_copy(
        update={"timeout_seconds": min(engine.settings.limits.timeout_seconds, left)}
    )


def _storage(session: Session, engine: RunEngine, environment_id: uuid.UUID) -> ResolvedStorage:
    """Resolve the storage of an environment.

    Parameters
    ----------
    session
        Database session.
    engine
        The run engine, for the key provider.
    environment_id
        The environment.

    Returns
    -------
    ResolvedStorage
        Its storage.
    """
    name = session.scalar(select(Environment.name).where(Environment.id == environment_id))
    return StorageResolver(session, engine.key_provider).for_environment(str(name))


def _nested(session: Session, table: Table, environment_id: uuid.UUID, location: str) -> list[str]:
    """List the locations of the environment's other tables nested in a table's own.

    Parameters
    ----------
    session
        Database session.
    table
        The table.
    environment_id
        Its environment.
    location
        The table's location.

    Returns
    -------
    list of str
        The nested locations, whose files are not the table's.
    """
    others = [
        other
        for (metadata_location,) in session.execute(
            select(Table.metadata_location)
            .join(Namespace, Table.namespace_id == Namespace.id)
            .where(
                Namespace.environment_id == environment_id,
                Table.metadata_location.is_not(None),
                Table.id != table.id,
            )
        ).all()
        if metadata_location is not None
        and (other := table_root_from_metadata_location(metadata_location)) is not None
    ]
    return nested_locations_within(location, others)


def _profile_snapshot(
    session: Session,
    engine: RunEngine,
    table: Table,
    environment_id: uuid.UUID,
    snapshot: Snapshot,
    config: DriftConfig,
    *,
    storage: ResolvedStorage,
    metadata: TableMetadata,
    deadline: float,
) -> Profile:
    """Profile the rows one snapshot added.

    Parameters
    ----------
    session
        Database session; read only.
    engine
        The run engine, for the query limits.
    table
        The table.
    environment_id
        Its environment.
    snapshot
        The snapshot.
    config
        The table's `drift:`.
    storage
        The environment's storage.
    metadata
        The table's current metadata.
    deadline
        When the profile's time is up, on `time.monotonic`.

    Returns
    -------
    Profile
        The profile of the named columns the table has now (the first `MAX_PROFILE_COLUMNS`
        with ``all``).

    Raises
    ------
    ValueError
        If the table's location or a file lies outside where it may.
    ValidationError
        If the files cannot be listed in time, or the query fails.
    """
    dotted = dotted_name(session, table)
    location = metadata.location
    root = storage.config.root.rstrip("/") + "/"
    if not is_id_suffixed_location(location, table.id) or not location.startswith(root):
        raise ValueError(f"{shown(dotted)} has a location a profile may not read")
    files = added_data_files([snapshot], metadata, storage.file_io, dotted, deadline)
    nested = _nested(session, table, environment_id, location)
    paths = [file.file_path for file in files]
    for path in paths:
        if not is_within_location(location, path) or not is_owned_by_location_given_nested(
            location, path, nested
        ):
            raise ValueError(f"{shown(dotted)} references data outside its location")
    fields = list(metadata.schema().fields)
    if config.columns != "all":
        named = {name: index for index, name in enumerate(config.columns)}
        fields = sorted(
            (field for field in fields if field.name in named), key=lambda f: named[f.name]
        )
    fields = fields[:MAX_PROFILE_COLUMNS]
    if not fields:
        return Profile(rows=0, sampled=None, columns=())
    address_seconds = signed_address_seconds(_limits_until(engine, deadline))
    source = TableSource(
        urls=[
            storage.storage.resolve_read_url(path.removeprefix(root), ttl_seconds=address_seconds)
            for path in paths
        ],
        file_format="parquet",
        columns={field.name: str(field.field_type) for field in fields},
        declared_columns_only=True,
        field_ids=read_fields(dotted, fields),
    )
    rewritten = rewrite_query(f"SELECT * FROM {dotted}", {dotted: source})  # nosec B608
    read = ProfileRead(
        sql=rewritten.sql,
        columns=[(field.name, kind_of(str(field.field_type))) for field in fields],
    )
    sql, _ = profile_sql(read)
    result = execute_query(
        sql,
        rewritten.parameters,
        read_prefixes=[storage.storage.read_url_prefix(location.removeprefix(root))],
        spill=root.startswith("file://"),
        limits=_limits_until(engine, deadline),
    )
    rows = [tuple(row.values()) for row in result.to_pylist()]
    return profiles_from_rows(read, rows)[()]


def run_profile(
    session: Session,
    engine: RunEngine,
    row: DriftProfile,
    *,
    deadline: float = PROFILE_DEADLINE_SECONDS,
) -> Profile | None:
    """Profile a marker's snapshot, and the reference snapshot once when a time names one.

    Parameters
    ----------
    session
        Database session; a reference profile is added, not committed.
    engine
        The run engine.
    row
        The claimed marker.
    deadline
        Seconds the profile may take.

    Returns
    -------
    Profile or None
        The profile; `None` when there is nothing to profile any more: the table is gone or no
        longer opts in, or the snapshot is no longer in the table's history (expired, or set
        back).

    Raises
    ------
    Exception
        Whatever reading the table's files or the query raised.
    """
    until = time.monotonic() + deadline
    table = session.get(Table, row.table_id)
    config = None if table is None else stored_drift(table.drift_config)
    if table is None or config is None or table.metadata_location is None:
        return None
    storage = _storage(session, engine, row.environment_id)
    metadata = read_metadata(storage.file_io, table.metadata_location)
    snapshot = metadata.snapshot_by_id(row.snapshot_id) if row.snapshot_id is not None else None
    if snapshot is None or snapshot.snapshot_id not in snapshot_ancestors(metadata):
        return None

    def profile_of(target: Snapshot) -> Profile:
        """Profile one snapshot of the table.

        Parameters
        ----------
        target
            The snapshot.

        Returns
        -------
        Profile
            Its profile.
        """
        return _profile_snapshot(
            session,
            engine,
            table,
            row.environment_id,
            target,
            config,
            storage=storage,
            metadata=metadata,
            deadline=until,
        )

    profile = profile_of(snapshot)
    if config.reference != PREVIOUS:
        _keep_reference_time(session, table, row, config, metadata, storage.file_io, profile_of)
    return profile


def _keep_reference_time(
    session: Session,
    table: Table,
    row: DriftProfile,
    config: DriftConfig,
    metadata: TableMetadata,
    file_io: FileIO,
    profile_of: Callable[[Snapshot], Profile],
) -> None:
    """Make sure the snapshot a reference time names has a kept profile, profiling it once.

    Parameters
    ----------
    session
        Database session; the caller commits.
    table
        The table.
    row
        The marker being profiled.
    config
        The table's `drift:`, with a reference time.
    metadata
        The table's current metadata.
    file_io
        Reads the table's storage.
    profile_of
        Profiles a snapshot.
    """
    flagged = session.scalar(
        select(DriftProfile.id).where(
            DriftProfile.table_id == table.id,
            DriftProfile.subject == TABLE,
            DriftProfile.reference.is_(True),
        )
    )
    if flagged is not None:
        return
    name = dotted_name(session, table)
    deadline = compare_deadline()  # one for the whole walk
    snapshot = reference_snapshot(
        metadata,
        datetime.fromisoformat(config.reference),
        lambda one, before: rewrites_rows(one, before, metadata, file_io, name, deadline),
    )
    if snapshot is None or keep_reference(session, table, snapshot.snapshot_id) is not None:
        return
    profile = profile_of(snapshot)
    now = db_now(session)
    session.add(
        DriftProfile(
            id=uuid.uuid4(),
            environment_id=row.environment_id,
            subject=TABLE,
            table_id=table.id,
            snapshot_id=snapshot.snapshot_id,
            sequence_number=snapshot.sequence_number or 0,
            state=DONE,
            attempts=1,
            reference=True,
            profile=profile.to_json(),
            created_at=now,
            done_at=now,
        )
    )
    session.flush()


def _fail(
    session: Session, row: DriftProfile, now: datetime, attempt: int, reason: str = ERROR
) -> None:
    """Fail a marker for good, with its ``no_metrics`` rows, if the claim is still held.

    Parameters
    ----------
    session
        Database session; the caller commits.
    row
        The marker.
    now
        The database's time.
    attempt
        The marker's attempts when it was claimed (`lakana_core.drift.queue.finish_profile`).
    reason
        Why: `UNREADABLE` when the last attempt ran out of time, else `ERROR`.
    """
    if row.subject != TABLE:
        fail_model_marker(session, row, now=now, attempt=attempt, reason=reason)
        return
    table = session.get(Table, row.table_id)
    if not finish_profile(session, row, None, failed=True, now=now, attempt=attempt):
        return
    if table is not None and stored_drift(table.drift_config) is not None:
        rows = failure_rows(table, row, now=now, reason=reason)
        record_drift(session, table, rows, now=now)


def _fail_for_good(session: Session, row: DriftProfile, attempt: int, reason: str = ERROR) -> None:
    """Fail a marker for good and commit; one whose failure cannot be recorded still finishes.

    When writing its ``no_metrics`` rows (or anything `_fail` does) raises, the marker is
    finished as failed without results, and the error is logged once with its traceback, so it
    is not claimed again every claim period (#1086). Every `Exception` is caught, a transient
    database error too: the attempts are spent, and a marker that fails with no results is
    better than one claimed again for ever. Should finishing it fail as well, that error leaves.

    Parameters
    ----------
    session
        Database session; committed here.
    row
        The marker.
    attempt
        The marker's attempts when it was claimed.
    reason
        As `_fail`.
    """
    marker = row.id
    try:
        _fail(session, row, db_now(session), attempt, reason)
        session.commit()
    except Exception as exc:
        session.rollback()
        again = session.get(DriftProfile, marker)
        finished = again is not None and finish_profile(
            session, again, None, failed=True, now=db_now(session), attempt=attempt
        )
        session.commit()
        outcome = (
            "finished it as failed without results"
            if finished
            else "left it as it was: it is gone, or another worker took its claim over"
        )
        logger.warning(
            "The drift profile %s could not record its failure (%s); the worker %s.",
            marker,
            type(exc).__name__,
            outcome,
            exc_info=exc,
        )


def handle_marker(session: Session, engine: RunEngine, row: DriftProfile) -> bool:
    """Profile one claimed marker and record what it says, committing the outcome.

    Nothing is written once another worker has taken the claim over (it was older than
    `lakana_core.drift.queue.CLAIM_SECONDS`): that worker records the marker.

    Parameters
    ----------
    session
        Database session; the claim is committed already.
    engine
        The run engine.
    row
        The claimed marker.

    Returns
    -------
    bool
        Whether this worker is done with the marker (done, failed, taken over or gone); `False`
        when the attempt failed and the marker waits for the next,
        `lakana_core.drift.queue.CLAIM_SECONDS` after its claim.
    """
    marker, attempt = row.id, row.attempts
    if attempt > MAX_ATTEMPTS:
        # The worker of the last attempt died during it.
        _fail_for_good(session, row, attempt)
        return True
    try:
        if row.subject != TABLE:
            handle_model_marker(session, engine, row, attempt)
            session.commit()
            return True
        profile = run_profile(session, engine, row)
        now = db_now(session)
        table = session.get(Table, row.table_id)
        config = None if table is None else stored_drift(table.drift_config)
        if profile is None or table is None or config is None:
            finish_profile(session, row, None, failed=True, now=now, attempt=attempt)
        elif finish_profile(session, row, profile, failed=False, now=now, attempt=attempt):
            rows = judge_table_profile(session, table, row, profile, config, now=now)
            record_drift(session, table, rows, now=now)
        session.commit()
        return True
    except Exception as exc:  # a profile never fails a task or the sweep
        session.rollback()
        reason = UNREADABLE if isinstance(exc, (QueryTimeout, ListingTimedOut)) else ERROR
        logger.warning(
            "The drift profile %s could not be computed (%s).",
            marker,
            type(exc).__name__,
            exc_info=True,
        )
    again = session.get(DriftProfile, marker)
    if again is None:
        return True
    if attempt >= MAX_ATTEMPTS:
        _fail_for_good(session, again, attempt, reason)
        return True
    # The claim stays: the sweep tries again once it is old.
    return False


def profile_own_markers(session: Session, engine: RunEngine, task_run_id: uuid.UUID) -> None:
    """Profile the markers a task run's commits queued, right after its outcome; never raises.

    Each marker is claimed when its profile starts, one at a time as the sweep does, so no claim
    ages while another marker is profiled. At most `MAX_OWN_MARKERS`; a drain stops before the
    next claim, and the sweep takes what is left. However the pass ends, it clears the task's
    `drift_worker`, so a reader of the run stops waiting for the markers (#1069).

    Parameters
    ----------
    session
        Database session; committed per marker.
    engine
        The run engine.
    task_run_id
        The task run that wrote.
    """
    try:
        for _ in range(MAX_OWN_MARKERS):
            if engine.drain.is_set():
                return
            session.rollback()
            rows = claim_due(session, limit=1, now=db_now(session), task_run_id=task_run_id)
            session.commit()
            if not rows:
                return
            handle_marker(session, engine, rows[0])
    except Exception as exc:  # never fails the task, whose outcome is recorded
        session.rollback()
        logger.warning(
            "The drift profiles of task run %s could not be computed (%s).",
            task_run_id,
            type(exc).__name__,
            exc_info=True,
        )
    finally:
        _hand_on(session, task_run_id, engine.settings.worker_id)


def _hand_on(session: Session, task_run_id: uuid.UUID, worker_id: str) -> None:
    """Clear a task's `drift_worker` if it names this worker, done with its markers; never raises.

    Only this worker's own name is cleared: the task may name a worker that took it over since.

    A failure only logs. The run's reader then counts the task's markers that are still due
    until the first of these: this worker's heartbeat stops (one lease); the sweep finishes
    them; the sweep takes over one this worker had claimed and clears the name, which it does
    only once every other due marker of the task holds a claim older than `CLAIM_SECONDS` too
    (`lakana_worker.drift_sweep.sweep_drift`, at the next sweep after that); the reader's own
    time limit ends.

    Parameters
    ----------
    session
        Database session; committed.
    task_run_id
        The task run.
    worker_id
        This worker's id.
    """
    try:
        session.rollback()
        session.execute(
            update(TaskRun)
            .where(TaskRun.id == task_run_id, TaskRun.drift_worker == worker_id)
            .values(drift_worker=None)
        )
        session.commit()
    except Exception as exc:
        session.rollback()
        logger.warning(
            "Task run %s could not be marked as done with its drift profiles (%s).",
            task_run_id,
            type(exc).__name__,
            exc_info=True,
        )
