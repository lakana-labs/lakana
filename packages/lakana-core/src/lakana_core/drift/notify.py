"""Queue the ``drift`` messages of a model's fired drift results (#341).

A fired `MlDriftResult` goes to the jobs whose selection holds the scoring asset and that
declare `notify:`, once per firing: a result whose previous result of the same version, kind,
column and segment fired too is not told again, until one that did not. The message names no
value when the version was trained on a table a policy restricted, or when the column was
profiled as counts only (`values_withheld`); such a message names no segment either, so the
segments of one column collapse into one message (D10).
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from lakana_core.catalog.health_jobs import building_jobs, deployed_manifests
from lakana_core.drift.profile import parse_profile
from lakana_core.models import (
    DriftProfile,
    MlDriftResult,
    MlModelVersion,
    NotificationDelivery,
    TaskRun,
)
from lakana_core.notifications.events import DRIFT, new_delivery

_EARLIER = 200
"""How many earlier results of a column are searched for a segment's previous one: more than
the segments one run holds (`lakana_worker.profiles.MAX_SEGMENTS`)."""


def values_withheld(session: Session, result: MlDriftResult) -> bool:
    """Say whether a result's message must name no value.

    Parameters
    ----------
    session
        Database session; the result's profile is flushed.
    result
        The result.

    Returns
    -------
    bool
        `True` when the version was trained on a table a policy restricted, when its column was
        profiled as counts only, and when its profile is gone or unreadable (failing closed).
    """
    version = session.get(MlModelVersion, result.model_version_id)
    if version is None or version.restricted_json:
        return True
    profile = None if result.profile_id is None else session.get(DriftProfile, result.profile_id)
    if profile is None or profile.profile is None:
        return True
    try:
        column = parse_profile(profile.profile).column(result.column_name)
    except (KeyError, TypeError, ValueError):
        return True
    return column is None or column.counts_only


def _key(result: MlDriftResult) -> tuple[object, ...]:
    """Name what a result is a firing of.

    Parameters
    ----------
    result
        The result.

    Returns
    -------
    tuple
        Version, scoring asset's table, scoring set, kind, column and segment (as sorted pairs).
    """
    segment = tuple(sorted((result.segment or {}).items(), key=repr))
    return (*_column(result), repr(segment))


def _column(result: MlDriftResult) -> tuple[object, ...]:
    """Name the column a result judges, in its version, scoring asset and scoring set.

    Parameters
    ----------
    result
        The result.

    Returns
    -------
    tuple
        Version, scoring asset's table, scoring set, kind and column.
    """
    return (
        result.model_version_id,
        result.table_id,
        result.scoring_set,
        result.kind,
        result.column_name,
    )


def _still_fired(session: Session, fired: Sequence[MlDriftResult]) -> set[tuple[object, ...]]:
    """Find the firings whose previous result fired too.

    Parameters
    ----------
    session
        Database session.
    fired
        The fired results of one run.

    Returns
    -------
    set of tuple
        The `_key` of each result whose previous result of the same key fired.
    """
    own = [result.id for result in fired]
    still = set()
    for version_id, table_id, scoring_set, kind, column in sorted(
        {_column(r) for r in fired}, key=repr
    ):
        earlier = session.scalars(
            select(MlDriftResult)
            .where(
                MlDriftResult.model_version_id == version_id,
                MlDriftResult.kind == kind,
                MlDriftResult.column_name == column,
                MlDriftResult.table_id.is_(None)
                if table_id is None
                else MlDriftResult.table_id == table_id,
                MlDriftResult.scoring_set.is_(None)
                if scoring_set is None
                else MlDriftResult.scoring_set == scoring_set,
                MlDriftResult.id.not_in(own),
            )
            .order_by(MlDriftResult.observed_at.desc(), MlDriftResult.id.desc())
            .limit(_EARLIER)
        ).all()
        seen: set[tuple[object, ...]] = set()
        for result in earlier:
            key = _key(result)
            if key in seen:
                continue
            seen.add(key)
            if result.state == "fired":
                still.add(key)
    return still


def queue_drift_notifications(
    session: Session,
    *,
    environment_id: uuid.UUID,
    results: Sequence[MlDriftResult],
    now: datetime,
    manifests: Sequence[tuple[uuid.UUID, object]] | None = None,
) -> list[NotificationDelivery]:
    """Build a message per fired result and job that builds the scoring asset and notifies.

    Parameters
    ----------
    session
        Database session; the results and their profiles are flushed. Nothing is added.
    environment_id
        The environment.
    results
        The results of one scoring run's profile; only fired ones are told.
    now
        When the first attempt is due.
    manifests
        The environment's current manifests, when the caller has read them.

    Returns
    -------
    list of NotificationDelivery
        The new deliveries, not added. None for an asset no job with `notify:` builds, and
        none for a pair already queued.
    """
    fired = [result for result in results if result.state == "fired"]
    if not fired:
        return []
    with session.no_autoflush:
        current = deployed_manifests(session, environment_id) if manifests is None else manifests
        assets = {
            task_run_id: asset
            for task_run_id, asset in session.execute(
                select(TaskRun.id, TaskRun.asset).where(
                    TaskRun.id.in_({result.task_run_id for result in fired})
                )
            )
        }
        still = _still_fired(session, fired)
        queued = {
            (result_id, job)
            for result_id, job in session.execute(
                select(NotificationDelivery.ml_drift_result_id, NotificationDelivery.job).where(
                    NotificationDelivery.ml_drift_result_id.in_([r.id for r in fired])
                )
            )
        }
        told: set[tuple[object, ...]] = set()
        added = []
        for result in sorted(fired, key=_key):
            key = _key(result)
            if key in still:
                continue
            if values_withheld(session, result):
                # Without values the segments of a column read the same: tell the column once.
                column = _column(result)
                if column in told:
                    continue
                told.add(column)
            asset = assets.get(result.task_run_id)
            jobs = [] if asset is None else building_jobs(current, asset)
            for job in jobs:
                if job.notify is None or (result.id, job.job) in queued:
                    continue
                delivery = new_delivery(
                    job.notify,
                    DRIFT,
                    now,
                    run_id=None,
                    environment_id=environment_id,
                    repository_id=job.repository_id,
                    job=job.job,
                )
                delivery.ml_drift_result_id = result.id
                added.append(delivery)
    return added
