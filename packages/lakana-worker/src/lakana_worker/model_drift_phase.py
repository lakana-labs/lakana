"""Profile a model's training sets, scoring sets and predictions for drift (#341).

A model version's training profiles, one per training set, are queued with the version
(`lakana_core.ml.service.MlModelService.commit_model`). A Python task that scored a model queues
its profiles with its recorded success (`ModelMarks`): one per scoring set and version it scored,
and one per run of a scoring asset whose `drift:` watches its predictions. The worker
that ran the task profiles them right after (`lakana_worker.drift_phase.profile_own_markers`),
and the housekeeping sweep takes what is left, as for a table's markers.

Each read is the worker's own SQL, never the task's: the training or scoring set's
point-in-time read, or the prediction table, read again as the run's principal with its grants,
row filters and column masks, at the snapshots the task's own reads recorded or its write made
(`lakana_worker.pipeline.prepare_pinned_read`). Task code cannot supply a profile, so it can
neither hide nor forge drift. A feature of a table a policy restricted, for the training reads or
for this read, or of a view over such a table, is profiled as counts and nulls only, so no value
of it is stored. Nothing here
fails a task.
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from lakana_core.auth import PrincipalRef
from lakana_core.catalog.identity import resolve_table_id
from lakana_core.config import QueryLimitsConfig
from lakana_core.db import db_now
from lakana_core.drift.model_drift import (
    FEATURE,
    NOT_READ,
    PREDICTION,
    TOO_MANY_SEGMENTS,
    filed_under,
    judge_features,
    judge_predictions,
    unjudged,
)
from lakana_core.drift.notify import queue_drift_notifications
from lakana_core.drift.profile import MAX_PROFILE_COLUMNS, Profile, kind_of
from lakana_core.drift.queue import (
    PREDICTIONS,
    SCORING,
    TRAINING,
    ScoringRead,
    feature_sources,
    features_of,
    finish_profile,
    mark_predictions_due,
    mark_scoring_due,
    model_version,
    tables_behind_each,
)
from lakana_core.identifiers import TableRef, shown
from lakana_core.models import (
    Environment,
    MlDriftResult,
    MlModelVersion,
    Principal,
    Table,
    TaskRun,
)
from lakana_core.projects.sql_names import quote_identifier
from lakana_worker.executor import describe_query, execute_query
from lakana_worker.pipeline import prepare_pinned_read
from lakana_worker.profiles import ProfileRead, TooManySegments, profile_sql, profiles_from_rows

if TYPE_CHECKING:
    from lakana_core.models import DriftProfile
    from lakana_worker.tasks import RunEngine

logger = logging.getLogger(__name__)

PROFILE_DEADLINE_SECONDS = 120
"""How long one model profile may take: describing the read and the query together."""
NO_PRINCIPAL = "the run's principal is gone or deactivated; its reads cannot be repeated"


def _principal(session: Session, principal_id: object) -> PrincipalRef:
    """Read the principal a model's profile reads as.

    Parameters
    ----------
    session
        Database session.
    principal_id
        The id the marker stores.

    Returns
    -------
    PrincipalRef
        The principal, with no run context: its own grants and policies apply.

    Raises
    ------
    ValueError
        When the principal is gone or deactivated (`NO_PRINCIPAL`).
    """
    row = session.get(Principal, uuid.UUID(str(principal_id)))
    if row is None or not row.is_active:
        raise ValueError(NO_PRINCIPAL)
    return PrincipalRef(id=row.id, name=row.name, type=row.type)


@dataclass(frozen=True, kw_only=True)
class ModelRead:
    """What one model profile reads, from its marker.

    Parameters
    ----------
    sql
        The worker's own SQL.
    pins
        Each base table to the snapshot to read it at.
    principal_id
        The run's principal.
    columns
        The columns to profile, in order; `None` for every column the read gives but
        `excluded`.
    restricted
        Tables a policy restricted for an earlier read of the same data (the training reads,
        the task's own scoring read): they count as restricted for this read too.
    restricted_columns
        Given the session, the environment, the tables a policy restricted for this read or in
        `restricted`, and the columns profiled, the columns to count only.
    excluded
        Columns never profiled (a prediction table's own and segment columns).
    segment_by
        Columns whose values split the read into segments.
    where
        A condition on the read's rows, reading the variables in `variables`.
    variables
        Values the condition reads as DuckDB variables.
    """

    sql: str
    pins: Mapping[str, int | None]
    principal_id: object
    columns: Sequence[str] | None
    restricted: Collection[str] = ()
    restricted_columns: Callable[[Session, str, frozenset[str], Sequence[str]], Collection[str]] = (
        lambda _session, _environment, _tables, _columns: ()
    )
    excluded: Collection[str] = ()
    segment_by: Sequence[str] = ()
    where: str | None = None
    variables: Mapping[str, object] = field(default_factory=dict)


def read_profiles(
    session: Session, engine: RunEngine, row: DriftProfile, read: ModelRead
) -> tuple[ProfileRead, dict[tuple[Any, ...], Profile] | None]:
    """Profile a model read, as its principal, at its pinned snapshots.

    Parameters
    ----------
    session
        Database session; read only.
    engine
        The run engine, for authorization, keys and the query limits.
    row
        The marker.
    read
        What to read.

    Returns
    -------
    tuple
        The profile's read (its columns as profiled) and the profile per segment (``()``
        without segments); `None` for a read with more than
        `lakana_worker.profiles.MAX_SEGMENTS` segments.

    Raises
    ------
    Exception
        Whatever the principal, the read's resolution or its query raised.
    """
    until = time.monotonic() + PROFILE_DEADLINE_SECONDS
    environment = session.execute(
        select(Environment.name).where(Environment.id == row.environment_id)
    ).scalar_one()
    principal = _principal(session, read.principal_id)

    def limits() -> QueryLimitsConfig:
        """Give the query limits, with the time left of the profile.

        Returns
        -------
        QueryLimitsConfig
            The worker's limits, with a timeout of at most what is left.
        """
        left = max(1, int(until - time.monotonic()))
        return engine.settings.limits.model_copy(
            update={"timeout_seconds": min(engine.settings.limits.timeout_seconds, left)}
        )

    pinned = prepare_pinned_read(
        session,
        environment,
        principal,
        read.sql,
        engine.authz_factory(session),
        engine.key_provider,
        snapshots=read.pins,
        limits=limits(),
    )
    schema = describe_query(
        pinned.sql,
        pinned.parameters,
        read_prefixes=pinned.read_prefixes,
        spill=pinned.spill,
        limits=limits(),
    )
    fields = {f.name.casefold(): f for f in schema}
    skipped = {name.casefold() for name in (*read.excluded, *read.segment_by)}
    wanted = (
        [f.name for f in schema if f.name.casefold() not in skipped]
        if read.columns is None
        else [name for name in read.columns if name.casefold() in fields]
    )
    columns = [
        (fields[name.casefold()].name, kind_of(str(fields[name.casefold()].type)))
        for name in wanted
    ][:MAX_PROFILE_COLUMNS]
    names = [name for name, _ in columns]
    hidden = read.restricted_columns(
        session, environment, pinned.restricted | frozenset(read.restricted), names
    )
    profiled = ProfileRead(
        sql=pinned.sql,
        columns=columns,
        counts_only=frozenset(hidden),
        segment_by=tuple(read.segment_by),
        where=read.where,
    )
    sql, _ = profile_sql(profiled)
    result = execute_query(
        sql,
        {**pinned.parameters, **read.variables},
        read_prefixes=pinned.read_prefixes,
        spill=pinned.spill,
        limits=limits(),
    )
    rows = [tuple(item.values()) for item in result.to_pylist()]
    try:
        return profiled, profiles_from_rows(profiled, rows)
    except TooManySegments:
        return profiled, None


def _whole(read: tuple[ProfileRead, dict[tuple[Any, ...], Profile] | None]) -> Profile:
    """Take the one profile of a read without segments.

    Parameters
    ----------
    read
        What `read_profiles` returned.

    Returns
    -------
    Profile
        The profile.
    """
    _, profiles = read
    assert profiles is not None  # nosec B101 -- a read without segments has one
    return profiles[()]


def _features_read(version: MlModelVersion, read: Mapping[str, Any]) -> ModelRead:
    """Build the read of a training or scoring profile from its marker.

    A feature counts only when a table behind its source, a view resolved to every table it
    reads (`tables_behind_each`), was restricted by a policy for the training reads, the task's
    scoring read or this read; or when its source cannot be resolved (D11, failing closed).

    Parameters
    ----------
    version
        The version.
    read
        The marker's read.

    Returns
    -------
    ModelRead
        The version's features.
    """
    pins = read.get("pins")
    scored = [str(name) for name in read.get("tables") or ()]

    def restricted_columns(
        session: Session, environment: str, tables: frozenset[str], _columns: Sequence[str]
    ) -> list[str]:
        """Name the features that come from a restricted table, or from one not resolved.

        Parameters
        ----------
        session
            Database session.
        environment
            The environment's name.
        tables
            The restricted tables.
        _columns
            The columns profiled: the version's features.

        Returns
        -------
        list of str
            The features to count only.
        """
        if not tables:
            return []
        sources = {*feature_sources(version), *scored}
        behind = tables_behind_each(session, environment, sorted(sources))
        return features_of(version, tables, behind, spines=scored or None)

    return ModelRead(
        sql=str(read["sql"]),
        pins=dict(pins) if isinstance(pins, Mapping) else {},
        principal_id=read["principal_id"],
        columns=[str(name) for name in read.get("columns") or ()],
        restricted=[str(name) for name in read.get("restricted") or ()],
        restricted_columns=restricted_columns,
    )


def handle_training(session: Session, engine: RunEngine, row: DriftProfile, attempt: int) -> None:
    """Profile a version's training set and store it, frozen with the version.

    Parameters
    ----------
    session
        Database session; the caller commits.
    engine
        The run engine.
    row
        The claimed training marker.
    attempt
        The marker's attempts when it was claimed.
    """
    version = session.get(MlModelVersion, row.model_version_id)
    assert version is not None  # nosec B101 -- the marker goes with its version
    profile = _whole(read_profiles(session, engine, row, _features_read(version, row.read or {})))
    finish_profile(session, row, profile, failed=False, now=db_now(session), attempt=attempt)


def _record(
    session: Session, results: Sequence[MlDriftResult], *, environment_id: uuid.UUID
) -> None:
    """Add a profile's results and the messages of those that fired; the caller commits.

    Parameters
    ----------
    session
        Database session; the marker is finished.
    results
        The results.
    environment_id
        The environment.
    """
    session.add_all(results)
    session.flush()
    session.add_all(
        queue_drift_notifications(
            session, environment_id=environment_id, results=results, now=db_now(session)
        )
    )


def _columns(row: DriftProfile) -> list[str]:
    """Name the columns a model marker profiles.

    Parameters
    ----------
    row
        The marker, with its read.

    Returns
    -------
    list of str
        The read's columns.
    """
    return [str(name) for name in (row.read or {}).get("columns") or ()]


def handle_scoring(session: Session, engine: RunEngine, row: DriftProfile, attempt: int) -> None:
    """Profile a scoring set for one version and judge its features against the training data.

    Parameters
    ----------
    session
        Database session; the caller commits.
    engine
        The run engine.
    row
        The claimed scoring marker.
    attempt
        The marker's attempts when it was claimed.
    """
    version = session.get(MlModelVersion, row.model_version_id)
    assert version is not None  # nosec B101 -- the marker goes with its version
    read = row.read or {}
    if read.get("pins") is None:
        # The task never ran this scoring set's read: there is nothing to read again.
        now = db_now(session)
        results = unjudged(row, version, _columns(row), kind=FEATURE, reason=NOT_READ, now=now)
        if finish_profile(session, row, None, failed=True, now=now, attempt=attempt):
            _record(session, results, environment_id=row.environment_id)
        return
    profile = _whole(read_profiles(session, engine, row, _features_read(version, read)))
    now = db_now(session)
    results = judge_features(session, row, profile, now=now)
    if finish_profile(session, row, profile, failed=False, now=now, attempt=attempt):
        _record(session, results, environment_id=row.environment_id)


SCORED_AT_VARIABLE = "lakana_drift_scored_at"
"""The variable a prediction profile's read compares the scoring time column with."""


def _predictions_read(read: Mapping[str, Any]) -> ModelRead:
    """Build the read of a run's predictions from its marker.

    The prediction table at the run's own snapshot, its rows of the run's scoring time only
    (an append table holds earlier runs too; a resumed run shares its source's time), split by
    version and the ``by:`` columns. Lakana's columns and the segment columns are never profiled;
    every column counts only when a policy restricts the table for the run's principal.

    Parameters
    ----------
    read
        The marker's read.

    Returns
    -------
    ModelRead
        The read.
    """
    columns = read.get("columns")
    version = str(read["version_column"])
    return ModelRead(
        sql=str(read["sql"]),
        pins=dict(read["pins"]),
        principal_id=read["principal_id"],
        columns=None if columns is None else [str(name) for name in columns],
        restricted_columns=lambda _session, _environment, tables, names: names if tables else (),
        excluded=[str(name) for name in read.get("lakanas") or ()],
        segment_by=[version, *(str(name) for name in read.get("by") or ())],
        where=f"{quote_identifier(str(read['scored_at_column']))} = "
        f"getvariable('{SCORED_AT_VARIABLE}')",
        variables={SCORED_AT_VARIABLE: datetime.fromisoformat(str(read["scored_at"]))},
    )


def _scored_versions(
    session: Session, environment: str, read: Mapping[str, Any]
) -> list[MlModelVersion]:
    """Find the records of the versions a run scored.

    Parameters
    ----------
    session
        Database session.
    environment
        The environment's name.
    read
        The predictions marker's read.

    Returns
    -------
    list of MlModelVersion
        The versions with a record, by number.
    """
    found = []
    for number in sorted(int(key) for key in read.get("pointers") or {}):
        version = model_version(session, environment, str(read["model"]), number)
        if version is not None:
            found.append(version)
    return found


def handle_predictions(
    session: Session, engine: RunEngine, row: DriftProfile, attempt: int
) -> None:
    """Profile a run's predictions per version and segment and judge each against its reference.

    Parameters
    ----------
    session
        Database session; the caller commits.
    engine
        The run engine.
    row
        The claimed predictions marker.
    attempt
        The marker's attempts when it was claimed.
    """
    read = row.read or {}
    environment = session.execute(
        select(Environment.name).where(Environment.id == row.environment_id)
    ).scalar_one()
    profiled, profiles = read_profiles(session, engine, row, _predictions_read(read))
    now = db_now(session)
    stored: list[DriftProfile] = []
    if profiles is None:
        names = [name for name, _ in profiled.columns]
        results = [
            result
            for version in _scored_versions(session, environment, read)
            for result in unjudged(
                row, version, names, kind=PREDICTION, reason=TOO_MANY_SEGMENTS, now=now
            )
        ]
    else:
        stored, results = judge_predictions(
            session, row, profiles, environment=environment, now=now
        )
    if finish_profile(session, row, None, failed=False, now=now, attempt=attempt):
        session.add_all(stored)
        session.flush()
        _record(session, results, environment_id=row.environment_id)


def _asset_gone(session: Session, row: DriftProfile) -> bool:
    """Say whether a scoring marker's asset was dropped since the marker was queued (#1057).

    Its results would be filed under the dropped row, which their foreign key refuses, so the
    marker could never finish; it is finished with no result instead, and the log says so. A
    row still there is locked against deletion (``FOR KEY SHARE``) until the caller commits.

    Parameters
    ----------
    session
        Database session.
    row
        The marker.

    Returns
    -------
    bool
        `True` for a scoring marker whose asset's catalog row no longer exists (logged).
    """
    if row.subject != SCORING:
        return False
    asset, _ = filed_under(row)
    # A key-share lock (on Postgres) holds the row until the caller commits, so a drop cannot
    # land between this check and the insert of the results that name it.
    if (
        asset is not None
        and session.get(Table, asset, with_for_update={"key_share": True}, populate_existing=True)
        is not None
    ):
        return False
    logger.warning(
        "The scoring asset of drift profile %s no longer exists; it is not judged.", row.id
    )
    return True


def handle_model_marker(
    session: Session, engine: RunEngine, row: DriftProfile, attempt: int
) -> None:
    """Profile one claimed model marker and record what it says; the caller commits.

    Parameters
    ----------
    session
        Database session.
    engine
        The run engine.
    row
        The claimed marker: a training, scoring or predictions one.
    attempt
        The marker's attempts when it was claimed.

    Raises
    ------
    Exception
        Whatever the read raised; the caller tries again or fails the marker.
    """
    if _asset_gone(session, row):
        finish_profile(session, row, None, failed=True, now=db_now(session), attempt=attempt)
    elif row.subject == TRAINING:
        handle_training(session, engine, row, attempt)
    elif row.subject == PREDICTIONS:
        handle_predictions(session, engine, row, attempt)
    else:
        handle_scoring(session, engine, row, attempt)


def fail_model_marker(
    session: Session, row: DriftProfile, *, now: datetime, attempt: int, reason: str
) -> None:
    """Fail a model marker for good, if the claim is still held; the caller commits.

    A failed training profile leaves the version usable: its scoring runs say
    ``no_training_profile``. A failed scoring profile says ``no_metrics`` with the reason for
    each feature (none when its asset was dropped since); a failed prediction profile for each
    named column of each version the run
    scored (with ``columns: all`` the columns are not known, and only the marker says it).

    Parameters
    ----------
    session
        Database session.
    row
        The marker.
    now
        The database's time.
    attempt
        The marker's attempts when it was claimed.
    reason
        Why it failed: ``error``, or ``unreadable`` when the last attempt ran out of time.
    """
    results = []
    if row.subject == PREDICTIONS:
        environment = session.execute(
            select(Environment.name).where(Environment.id == row.environment_id)
        ).scalar_one()
        read = row.read or {}
        results = [
            result
            for version in _scored_versions(session, environment, read)
            for result in unjudged(
                row, version, _columns(row), kind=PREDICTION, reason=reason, now=now
            )
        ]
    elif row.subject == SCORING and not _asset_gone(session, row):
        version = session.get(MlModelVersion, row.model_version_id)
        assert version is not None  # nosec B101 -- the marker goes with its version
        results = unjudged(row, version, _columns(row), kind=FEATURE, reason=reason, now=now)
    if finish_profile(session, row, None, failed=True, now=now, attempt=attempt):
        _record(session, results, environment_id=row.environment_id)


@dataclass(frozen=True, kw_only=True)
class PredictionMarks:
    """What a scoring run's prediction profile reads.

    Parameters
    ----------
    table
        The prediction table's dotted name.
    snapshot_id
        The snapshot the run's write made.
    entry_drift
        The asset's stored `drift:`.
    columns
        Lakana's columns of the rows, by role (`lakana_worker.runners.Predictions.columns`).
    scored_at
        The run's scoring time.
    model
        The model's dotted name.
    pointers
        Each version the run scored to the pointer that named it, or `None`.
    """

    table: str
    snapshot_id: int
    entry_drift: object
    columns: Mapping[str, str]
    scored_at: datetime
    model: str
    pointers: Mapping[int, str | None]


@dataclass(frozen=True, kw_only=True)
class ModelMarks:
    """The drift profiles a successful scoring attempt queues, with its recorded success.

    A model version's training profiles are queued with the version itself
    (`lakana_core.ml.service.MlModelService.commit_model`).

    Parameters
    ----------
    task_run_id
        The attempt's task run.
    principal_id
        The run's principal.
    environment
        The environment's name.
    asset
        The scoring asset's dotted name: the table or artifact its results are filed under.
        When neither exists any more as the attempt is recorded, its scoring sets are not
        judged.
    scoring
        The reads of the scoring sets, one per scoring set and version scored.
    predictions
        The run's prediction profile, for a scoring asset whose `drift:` watches it.
    """

    task_run_id: uuid.UUID
    principal_id: uuid.UUID
    environment: str
    asset: str
    scoring: Sequence[ScoringRead] = ()
    predictions: PredictionMarks | None = None

    def _predictions(
        self, session: Session, task_run: TaskRun, marks: PredictionMarks, now: datetime
    ) -> list[DriftProfile]:
        """Queue the run's prediction profile.

        Parameters
        ----------
        session
            Database session.
        task_run
            The task run.
        marks
            What it reads.
        now
            The database's time.

        Returns
        -------
        list of DriftProfile
            The due row; none when the table is gone or the entry's `drift:` does not read.
        """
        ref = TableRef.from_dotted(self.environment, marks.table)
        table_id = resolve_table_id(session, self.environment, ref.namespace.joined(), ref.name)
        table = None if table_id is None else session.get(Table, table_id)
        if table is None:
            logger.warning(
                "The prediction table %s of task run %s no longer exists; its predictions' "
                "drift is not judged.",
                shown(marks.table),
                self.task_run_id,
            )
        row = (
            None
            if table is None
            else mark_predictions_due(
                session,
                task_run=task_run,
                table=table,
                dotted=marks.table,
                snapshot_id=marks.snapshot_id,
                entry_drift=marks.entry_drift,
                predictions=marks.columns,
                scored_at=marks.scored_at,
                model=marks.model,
                pointers=marks.pointers,
                principal_id=self.principal_id,
                now=now,
            )
        )
        return [] if row is None else [row]

    def __call__(self, session: Session) -> None:
        """Queue the profiles in the transaction that records the success; never raises.

        Called by `lakana_worker.tasks._finish` inside `record_attempt`'s transaction, once the
        claim is known to be held: the profiles are queued exactly when the success is, so no
        stop, lost lease or crash between two commits loses them. Their own savepoint rolls back
        a failure, which is logged and leaves the success recorded.

        Parameters
        ----------
        session
            The recording's session; not committed here.
        """
        try:
            with session.begin_nested():
                task_run = session.get(TaskRun, self.task_run_id)
                assert task_run is not None  # nosec B101 -- the task run is being recorded
                now = db_now(session)
                ref = TableRef.from_dotted(self.environment, self.asset)
                asset = resolve_table_id(
                    session, self.environment, ref.namespace.joined(), ref.name
                )
                rows = []
                if asset is not None:
                    rows = mark_scoring_due(
                        session,
                        task_run=task_run,
                        reads=self.scoring,
                        principal_id=self.principal_id,
                        now=now,
                        asset=asset,
                    )
                elif self.scoring:
                    # Results filed under no asset would share their key with those of any
                    # other asset gone the same way (#1057).
                    logger.warning(
                        "The scoring asset %s of task run %s no longer exists; its scoring "
                        "sets' drift is not judged.",
                        shown(self.asset),
                        self.task_run_id,
                    )
                if self.predictions is not None:
                    rows += self._predictions(session, task_run, self.predictions, now)
                session.add_all(rows)
                session.flush()
        except Exception as exc:  # drift never fails a task
            logger.warning(
                "The drift profiles of task run %s could not be queued (%s).",
                self.task_run_id,
                type(exc).__name__,
                exc_info=True,
            )
