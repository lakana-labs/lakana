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

import hashlib
import json
import logging
import uuid
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from lakana_core.drift.measures import PSI_THRESHOLD, judge_column, summary
from lakana_core.drift.profile import ColumnProfile, Profile, parse_profile
from lakana_core.drift.queue import DONE, PREDICTIONS, TRAINING, model_version
from lakana_core.drift.table_drift import ERROR, UNREADABLE
from lakana_core.identifiers import shown
from lakana_core.models import DriftProfile, MlDriftResult, MlModelVersion
from lakana_core.projects.drift import FIRST_RUN

logger = logging.getLogger(__name__)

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


def filed_under(row: DriftProfile) -> tuple[uuid.UUID | None, str | None]:
    """Name the scoring asset's table and the scoring set a marker's results are filed under.

    Parameters
    ----------
    row
        The marker: a prediction table's (subject `PREDICTIONS`), or a scoring set's.

    Returns
    -------
    tuple
        The scoring asset's catalog row (a prediction marker's own table; the scoring marker's
        ``asset``, its table or artifact) and the scoring set (`None` for predictions).
    """
    if row.subject == PREDICTIONS:
        return row.table_id, None
    asset = (row.read or {}).get("asset")
    return (uuid.UUID(asset) if isinstance(asset, str) else None), row.parameter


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
        The marker of the run's read: its run, task run, snapshots (``pins``) and pointer (a
        scoring marker's ``pointer``, a prediction marker's ``pointers`` by version).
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
    pointers = read.get("pointers")
    table_id, scoring_set = filed_under(row)
    pointer = (
        pointers.get(str(version.version)) if isinstance(pointers, Mapping) else read.get("pointer")
    )
    return MlDriftResult(
        id=uuid.uuid4(),
        environment_id=row.environment_id,
        artifact_id=version.artifact_id,
        model_version_id=version.id,
        version=version.version,
        pointer=pointer if isinstance(pointer, str) else None,
        run_id=row.run_id,
        task_run_id=row.task_run_id,
        table_id=table_id,
        scoring_set=scoring_set,
        kind=kind,
        column_name=column,
        segment=None if segment is None else dict(segment),
        state=state,
        observed=None if observed is None else dict(observed),
        band=None if band is None else dict(band),
        snapshots=dict(pins) if isinstance(pins, Mapping) else {},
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


def segment_key(segment: Mapping[str, object] | None) -> str:
    """Name a segment for the lookup of its earlier profiles.

    Parameters
    ----------
    segment
        The segment's columns and values; `None` without ``by:``.

    Returns
    -------
    str
        A digest of its canonical JSON, stored as the profile's ``parameter``.
    """
    text = json.dumps(segment, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


def prediction_reference(
    session: Session,
    table_id: uuid.UUID,
    version_id: uuid.UUID,
    key: str,
    *,
    reference: str,
    run_id: uuid.UUID | None,
) -> DriftProfile | None:
    """Find what a version's predictions in one segment of one table are compared with.

    Parameters
    ----------
    session
        Database session.
    table_id
        The prediction table: each scoring asset is compared with its own earlier runs.
    version_id
        The version.
    key
        The segment's `segment_key`.
    reference
        `FIRST_RUN` (the version's first run) or ``previous`` (its newest earlier run).
    run_id
        The run judged, whose own profiles are left out.

    Returns
    -------
    DriftProfile or None
        The done profile; `None` for the version's first run of the segment.
    """
    order = (
        (DriftProfile.created_at, DriftProfile.id)
        if reference == FIRST_RUN
        else (DriftProfile.created_at.desc(), DriftProfile.id.desc())
    )
    return session.scalars(
        select(DriftProfile)
        .where(
            DriftProfile.table_id == table_id,
            DriftProfile.model_version_id == version_id,
            DriftProfile.subject == PREDICTIONS,
            DriftProfile.parameter == key,
            DriftProfile.state == DONE,
            DriftProfile.profile.is_not(None),
            or_(DriftProfile.run_id.is_(None), DriftProfile.run_id != run_id),
        )
        .order_by(*order)
        .limit(1)
    ).first()


def _version_number(value: object) -> int | None:
    """Read a version number from a prediction row's ``version`` column.

    Parameters
    ----------
    value
        The column's value.

    Returns
    -------
    int or None
        The number; `None` for a value that is none.
    """
    if isinstance(value, bool):
        return None
    try:
        number = int(str(value))
    except ValueError:
        return None
    return number if number > 0 else None


def judge_predictions(
    session: Session,
    row: DriftProfile,
    profiles: Mapping[tuple[Any, ...], Profile],
    *,
    environment: str,
    now: datetime,
) -> tuple[list[DriftProfile], list[MlDriftResult]]:
    """Judge a run's predictions per version and segment against each one's reference.

    Parameters
    ----------
    session
        Database session; read only.
    row
        The predictions marker, with its read still set.
    profiles
        The profile per segment, keyed by (version, *by values).
    environment
        The environment's name.
    now
        The time, by the database's clock.

    Returns
    -------
    tuple
        A done prediction profile per version and segment, and a ``prediction`` result per
        column of each; not added. A version number without a live model record is skipped
        and logged.
    """
    read = row.read or {}
    by = [str(name) for name in read.get("by") or ()]
    reference = str(read.get("reference") or FIRST_RUN)
    threshold = float(read.get("threshold") or PSI_THRESHOLD)
    model = str(read.get("model"))
    versions: dict[int, MlModelVersion | None] = {}
    stored: list[DriftProfile] = []
    results: list[MlDriftResult] = []
    for values, profile in sorted(profiles.items(), key=lambda item: repr(item[0])):
        number = _version_number(values[0])
        if number is not None and number not in versions:
            versions[number] = model_version(session, environment, model, number)
        version = None if number is None else versions[number]
        if version is None:
            logger.warning(
                "Predictions of %s name a version %s without a model record; not judged.",
                shown(model),
                shown(str(values[0])),
            )
            continue
        segment = dict(zip(by, values[1:], strict=True)) or None
        key = segment_key(segment)
        usual = prediction_reference(
            session, row.table_id, version.id, key, reference=reference, run_id=row.run_id
        )
        own = DriftProfile(
            id=uuid.uuid4(),
            environment_id=row.environment_id,
            subject=PREDICTIONS,
            table_id=row.table_id,
            snapshot_id=row.snapshot_id,
            model_version_id=version.id,
            run_id=row.run_id,
            task_run_id=row.task_run_id,
            parameter=key,
            segment=segment,
            state=DONE,
            attempts=1,
            reference=False,
            profile=profile.to_json(),
            created_at=now,
            done_at=now,
        )
        stored.append(own)
        old = None if usual is None else parse_profile(usual.profile)
        results += [
            _judged(
                row,
                version,
                column,
                None if old is None else old.column(column.name),
                kind=PREDICTION,
                reference=usual,
                reference_name=reference,
                threshold=threshold,
                now=now,
                profile_id=own.id,
                segment=segment,
            )
            for column in profile.columns
        ]
    return stored, results
