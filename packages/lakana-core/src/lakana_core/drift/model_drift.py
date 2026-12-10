"""Judge a model version's scoring run against its training data and its earlier runs (#341).

The worker profiles a scoring set's read for each version it scored, and a scoring asset's
predictions per version and segment (`lakana_worker.model_drift_phase`), and hands the profiles
here. Each column gets one `MlDriftResult`, linking the version, the run and the snapshots the
data was read at: ``feature`` results compare with the version's training profile, frozen when
the version was stored (`mark_training_due`); ``prediction`` results with the version's first run
of the same segment, or with its previous run (``reference: previous``). A version without a
training profile, a read the task never made and a run with too many segments say so as
``no_metrics`` with a reason.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from lakana_core.drift.measures import PSI_THRESHOLD, judge_column, summary
from lakana_core.drift.profile import ColumnProfile, Profile, parse_profile
from lakana_core.drift.queue import DONE, TRAINING
from lakana_core.drift.table_drift import ERROR, UNREADABLE
from lakana_core.models import DriftProfile, MlDriftResult, MlModelVersion

FEATURE = "feature"
"""The kind of a result that compares a feature with the version's training data."""
PREDICTION = "prediction"
"""The kind of a result that compares a prediction column with the version's earlier runs."""
KINDS = (FEATURE, PREDICTION)
"""The kinds of a result."""
NOT_READ = "not_read"
"""The reason of a ``no_metrics`` feature result whose scoring set the task never read."""
NO_TRAINING_PROFILE = "no_training_profile"
"""The reason of a ``no_metrics`` feature result of a version without a training profile: one
trained before this release, or whose training profile failed."""
TOO_MANY_SEGMENTS = "too_many_segments"
"""The reason of a ``no_metrics`` prediction result of a run with more segments than a profile
holds (`lakana_worker.profiles.MAX_SEGMENTS`)."""
REASONS = (NOT_READ, NO_TRAINING_PROFILE, TOO_MANY_SEGMENTS, ERROR, UNREADABLE)
"""The reasons a model's read gives for ``no_metrics``, besides those of `judge_column`."""
TRAINING_REFERENCE = "training"
"""What a feature result's band says it was compared with."""
FIRST_RUN_REFERENCE = "first_run"
"""What a prediction result's band says when it was compared with the version's first run."""


def training_profile(session: Session, model_version_id: uuid.UUID) -> DriftProfile | None:
    """Find the training profile a version's features are judged against.

    Parameters
    ----------
    session
        Database session.
    model_version_id
        The version.

    Returns
    -------
    DriftProfile or None
        The done training profile with the most rows (a version trained from more than one
        training set is judged against its largest); `None` when it has none.
    """
    rows = session.scalars(
        select(DriftProfile)
        .where(
            DriftProfile.model_version_id == model_version_id,
            DriftProfile.subject == TRAINING,
            DriftProfile.state == DONE,
            DriftProfile.profile.is_not(None),
        )
        .order_by(DriftProfile.parameter, DriftProfile.id)
    ).all()
    if not rows:
        return None
    return max(rows, key=lambda row: int((row.profile or {}).get("rows") or 0))


def _counts(column: ColumnProfile) -> dict[str, object]:
    """Give what a result stores of a column that is not compared.

    Parameters
    ----------
    column
        The new column.

    Returns
    -------
    dict
        The rows, the nulls, the null rate and `summary` (no value of a counts-only column).
    """
    return {
        "measure": None,
        "psi": None,
        "null_rate": column.nulls / column.rows if column.rows else 0.0,
        "rows": column.rows,
        "nulls": column.nulls,
        "not_finite": column.not_finite,
    } | summary(column)


def new_result(
    row: DriftProfile,
    version: MlModelVersion,
    *,
    kind: str,
    column: str,
    state: str,
    now: datetime,
    observed: Mapping[str, object] | None = None,
    band: Mapping[str, object] | None = None,
    segment: Mapping[str, object] | None = None,
    reference: DriftProfile | None = None,
    profile_id: uuid.UUID | None = None,
) -> MlDriftResult:
    """Build one result of a profiled run.

    Parameters
    ----------
    row
        The marker of the run's read: its run, task run, snapshots and pointer.
    version
        The version judged.
    kind
        `FEATURE` or `PREDICTION`.
    column
        The column.
    state
        ``ok``, ``fired``, ``no_history`` or ``no_metrics``.
    now
        The time, by the database's clock.
    observed
        The new values.
    band
        The usual values.
    segment
        The segment's values, or `None`.
    reference
        The profile it was compared with.
    profile_id
        The profile judged; the marker's own when `None` and it holds a profile.

    Returns
    -------
    MlDriftResult
        The result, not added.
    """
    read = row.read or {}
    pins = read.get("pins")
    pointer = read.get("pointer")
    snapshots = read.get("snapshots") if kind == PREDICTION else pins
    return MlDriftResult(
        id=uuid.uuid4(),
        environment_id=row.environment_id,
        artifact_id=version.artifact_id,
        model_version_id=version.id,
        version=version.version,
        pointer=pointer if isinstance(pointer, str) else None,
        run_id=row.run_id,
        task_run_id=row.task_run_id,
        kind=kind,
        column_name=column,
        segment=None if segment is None else dict(segment),
        state=state,
        observed=None if observed is None else dict(observed),
        band=None if band is None else dict(band),
        snapshots=dict(snapshots) if isinstance(snapshots, Mapping) else {},
        profile_id=profile_id,
        reference_profile_id=None if reference is None else reference.id,
        observed_at=now,
    )


def unjudged(
    row: DriftProfile,
    version: MlModelVersion,
    columns: Sequence[str],
    *,
    kind: str,
    reason: str,
    now: datetime,
    segment: Mapping[str, object] | None = None,
) -> list[MlDriftResult]:
    """Say of each column of a read that it could not be judged.

    Parameters
    ----------
    row
        The marker of the read.
    version
        The version.
    columns
        The columns.
    kind
        `FEATURE` or `PREDICTION`.
    reason
        Why.
    now
        The time.
    segment
        The segment, or `None`.

    Returns
    -------
    list of MlDriftResult
        One ``no_metrics`` result per column, with the reason; not added.
    """
    return [
        new_result(
            row,
            version,
            kind=kind,
            column=column,
            state="no_metrics",
            now=now,
            observed={"reason": reason},
            segment=segment,
        )
        for column in columns
    ]


def _judged(
    row: DriftProfile,
    version: MlModelVersion,
    column: ColumnProfile,
    old: ColumnProfile | None,
    *,
    kind: str,
    reference: DriftProfile | None,
    reference_name: str,
    threshold: float,
    now: datetime,
    profile_id: uuid.UUID,
    segment: Mapping[str, object] | None = None,
) -> MlDriftResult:
    """Judge one column against its reference column.

    Parameters
    ----------
    row
        The marker of the read.
    version
        The version.
    column
        The new column.
    old
        The reference's column; `None` when it has none.
    kind
        `FEATURE` or `PREDICTION`.
    reference
        The reference profile; `None` for a version's first run.
    reference_name
        What the band says it was compared with.
    threshold
        The PSI from which the column fires.
    now
        The time.
    profile_id
        The profile judged.
    segment
        The segment, or `None`.

    Returns
    -------
    MlDriftResult
        ``no_history`` without a reference column, else the column's `judge_column` state.
    """
    if old is None or reference is None:
        return new_result(
            row,
            version,
            kind=kind,
            column=column.name,
            state="no_history",
            now=now,
            observed=_counts(column),
            segment=segment,
            profile_id=profile_id,
        )
    judgement = judge_column(old, column, threshold=threshold)
    return new_result(
        row,
        version,
        kind=kind,
        column=column.name,
        state=judgement.state,
        now=now,
        observed=judgement.observed(column),
        band=judgement.band(old, threshold) | {"reference": reference_name},
        segment=segment,
        reference=reference,
        profile_id=profile_id,
    )


def judge_features(
    session: Session, row: DriftProfile, profile: Profile, *, now: datetime
) -> list[MlDriftResult]:
    """Judge a scoring set's profile against the training profile of the version that scored it.

    Parameters
    ----------
    session
        Database session; read only.
    row
        The scoring marker, with its read still set.
    profile
        The scoring set's profile.
    now
        The time, by the database's clock.

    Returns
    -------
    list of MlDriftResult
        One ``feature`` result per profiled feature; ``no_metrics`` (`NO_TRAINING_PROFILE`) for
        every feature of a version without a training profile. Not added.
    """
    version = session.get(MlModelVersion, row.model_version_id)
    assert version is not None  # nosec B101 -- the marker goes with its version
    training = training_profile(session, version.id)
    if training is None:
        columns = [column.name for column in profile.columns]
        return unjudged(row, version, columns, kind=FEATURE, reason=NO_TRAINING_PROFILE, now=now)
    usual = parse_profile(training.profile)
    return [
        _judged(
            row,
            version,
            column,
            usual.column(column.name),
            kind=FEATURE,
            reference=training,
            reference_name=TRAINING_REFERENCE,
            threshold=PSI_THRESHOLD,
            now=now,
            profile_id=row.id,
        )
        for column in profile.columns
    ]
