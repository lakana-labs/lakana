"""A model version's scoring run judged against its training data (#341)."""

from __future__ import annotations

from pathlib import Path

import pytest
from core_test_helpers import python_task_run
from health_test_helpers import health_catalog
from model_drift_test_helpers import NOW, amounts, profile_row, scoring_marker, versions
from sqlalchemy.orm import Session

from lakana_core.auth import PrincipalRef
from lakana_core.catalog.service import CatalogService
from lakana_core.drift.alerts import DriftSubject, stored_drift_alert
from lakana_core.drift.model_drift import (
    FEATURE,
    NO_TRAINING_PROFILE,
    judge_features,
    training_profile,
)


@pytest.fixture
def catalog(session: Session, tmp_path: Path, principal: PrincipalRef) -> CatalogService:
    """Provide an allow-all catalog with the environment `dev`.

    Parameters
    ----------
    session
        Database session.
    tmp_path
        Storage root.
    principal
        The creator.

    Returns
    -------
    CatalogService
        The catalog.
    """
    return health_catalog(session, tmp_path, principal)


def test_each_version_is_judged_against_its_own_training(
    catalog: CatalogService, session: Session, principal: PrincipalRef
) -> None:
    """The champion and the challenger are each compared with the data they were trained on."""
    first, second = versions(session, 1, 2)
    profile_row(session, first, amounts())
    profile_row(session, second, amounts(10.0))
    task = python_task_run(session, principal.id)
    judged = [
        judge_features(session, scoring_marker(session, version, task), amounts(), now=NOW)
        for version in (first, second)
    ]
    assert [[(r.version, r.kind, r.column_name, r.state) for r in rows] for rows in judged] == [
        [(1, FEATURE, "amount", "ok")],
        [(2, FEATURE, "amount", "fired")],
    ]
    for version, (result,) in zip((first, second), judged, strict=True):
        reference = training_profile(session, version.id)
        assert reference is not None and result.reference_profile_id == reference.id
        assert result.band is not None and result.band["reference"] == "training"


def test_a_shifted_feature_fires_with_the_alert(
    catalog: CatalogService, session: Session, principal: PrincipalRef
) -> None:
    """A feature ten times its training values fires; its alert says both."""
    (version,) = versions(session, 1)
    profile_row(session, version, amounts())
    task = python_task_run(session, principal.id)
    (result,) = judge_features(
        session, scoring_marker(session, version, task), amounts(10.0), now=NOW
    )
    assert result.state == "fired"
    subject = DriftSubject(
        environment="dev",
        observed_at=result.observed_at,
        reference="training",
        model="gold.m",
        version=1,
        pointer="champion",
        kind=FEATURE,
        run_id=str(task.run_id),
    )
    assert result.observed is not None and result.band is not None
    assert stored_drift_alert(subject, "amount", result.observed, result.band) == (
        "gold.m version 1 (champion): feature amount drifted from its training data: median "
        "600, at training 60; middle 80 % 200\N{EN DASH}1,000, at training 20\N{EN DASH}100 "
        f"(PSI 8.28, alerts from 0.20; run {task.run_id}, 10 Dec 12:00 UTC); check what fills "
        "amount upstream, or train a new version on recent data and move the pointer to it"
    )


def test_a_version_without_a_training_profile_says_so(
    catalog: CatalogService, session: Session, principal: PrincipalRef
) -> None:
    """A version trained before drift, or whose training profile failed, is not judged."""
    (version,) = versions(session, 1)
    profile_row(session, version, None, state="failed")
    task = python_task_run(session, principal.id)
    (result,) = judge_features(session, scoring_marker(session, version, task), amounts(), now=NOW)
    assert (result.state, result.observed, result.band) == (
        "no_metrics",
        {"reason": NO_TRAINING_PROFILE},
        None,
    )


def test_the_result_links_version_run_and_snapshots(
    catalog: CatalogService, session: Session, principal: PrincipalRef
) -> None:
    """A result names the version, the pointer, the run, the task run and what was read."""
    (version,) = versions(session, 1)
    profile_row(session, version, amounts(), created_at=NOW)
    larger = profile_row(session, version, amounts(rows=5_000))
    task = python_task_run(session, principal.id)
    marker = scoring_marker(session, version, task, pins={"gold.s": 21, "gold.f": 22})
    (result,) = judge_features(session, marker, amounts(), now=NOW)
    assert (result.model_version_id, result.artifact_id, result.version, result.pointer) == (
        version.id,
        version.artifact_id,
        1,
        "champion",
    )
    assert (result.run_id, result.task_run_id, result.environment_id) == (
        task.run_id,
        task.id,
        marker.environment_id,
    )
    assert (result.snapshots, result.profile_id, result.segment, result.observed_at) == (
        {"gold.s": 21, "gold.f": 22},
        marker.id,
        None,
        NOW,
    )
    # A version trained from two training sets is judged against the larger.
    assert result.reference_profile_id == larger.id
