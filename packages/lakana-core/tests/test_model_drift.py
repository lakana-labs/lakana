"""A model version's scoring run judged against its training data (#341)."""

from __future__ import annotations

import uuid
from datetime import timedelta
from pathlib import Path

import pytest
from core_test_helpers import python_task_run
from health_test_helpers import _table_id, health_catalog
from model_drift_test_helpers import (
    NOW,
    amounts,
    forecast,
    predictions_marker,
    profile_row,
    scoring_marker,
    versions,
)
from sqlalchemy.orm import Session

from lakana_core.auth import PrincipalRef
from lakana_core.catalog.service import CatalogService
from lakana_core.drift.alerts import DriftSubject, stored_drift_alert
from lakana_core.drift.model_drift import (
    FEATURE,
    NO_TRAINING_PROFILE,
    PREDICTION,
    judge_features,
    judge_predictions,
    training_profile,
)
from lakana_core.drift.profile import Profile
from lakana_core.models import DriftProfile, MlDriftResult, Table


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
    asset = _table_id(session)
    marker = scoring_marker(
        session, version, task, pins={"gold.s": 21, "gold.f": 22}, asset=asset, parameter="rows"
    )
    (result,) = judge_features(session, marker, amounts(), now=NOW)
    assert (result.table_id, result.scoring_set) == (asset, "rows")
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


def _predicted(
    session: Session,
    principal: PrincipalRef,
    profiles: dict[tuple[object, ...], Profile],
    *,
    minutes: int,
    reference: str = "first_run",
    by: tuple[str, ...] = (),
    pointers: dict[str, str | None] | None = None,
    table_id: uuid.UUID | None = None,
) -> list[MlDriftResult]:
    """Judge one scoring run's predictions and store its profiles and results.

    Parameters
    ----------
    session
        Database session; commits.
    principal
        The run principal.
    profiles
        The profile per (version, *by values).
    minutes
        How long after `NOW` the run was judged.
    reference
        ``first_run`` or ``previous``.
    by
        The segment columns.
    pointers
        Each version scored to its pointer.
    table_id
        The prediction table; `silver.orders` when `None`.

    Returns
    -------
    list of MlDriftResult
        The results.
    """
    task = python_task_run(session, principal.id, asset="gold.scores")
    table = _table_id(session) if table_id is None else table_id
    marker = predictions_marker(session, table, task, reference=reference, by=by, pointers=pointers)
    stored, results = judge_predictions(
        session, marker, profiles, environment="dev", now=NOW + timedelta(minutes=minutes)
    )
    session.add_all([*stored, *results])
    session.commit()
    return results


def _states(results: list[MlDriftResult]) -> list[tuple[object, ...]]:
    """List what each result says, in a stable order.

    Parameters
    ----------
    results
        The results.

    Returns
    -------
    list of tuple
        (version, pointer, column, segment, state), sorted.
    """
    return sorted(
        ((r.version, r.pointer, r.column_name, repr(r.segment), r.state) for r in results),
        key=repr,
    )


def test_a_versions_first_run_is_its_reference(
    catalog: CatalogService, session: Session, principal: PrincipalRef
) -> None:
    """The first run has no history; every later run is compared with that first one."""
    versions(session, 1)
    (first,) = _predicted(session, principal, {(1,): forecast()}, minutes=0)
    assert (first.kind, first.state, first.band, first.reference_profile_id) == (
        PREDICTION,
        "no_history",
        None,
        None,
    )
    reference = session.get(DriftProfile, first.profile_id)
    assert reference is not None
    assert (reference.subject, reference.state, reference.segment, reference.snapshot_id) == (
        "predictions",
        "done",
        None,
        31,
    )
    (moved,) = _predicted(session, principal, {(1,): forecast(10.0)}, minutes=1)
    (back,) = _predicted(session, principal, {(1,): forecast()}, minutes=2)
    assert (moved.state, back.state) == ("fired", "ok")
    assert moved.reference_profile_id == back.reference_profile_id == reference.id
    assert moved.band is not None and moved.band["reference"] == "first_run"
    assert (moved.snapshots, moved.pointer) == ({"gold.scores": 31}, "champion")
    assert (moved.table_id, moved.scoring_set) == (_table_id(session), None)


def _another_table(session: Session) -> uuid.UUID:
    """Add a second prediction table, `silver.forecasts`, beside `silver.orders`.

    Parameters
    ----------
    session
        Database session; committed.

    Returns
    -------
    uuid.UUID
        Its id.
    """
    orders = session.get(Table, _table_id(session))
    assert orders is not None
    table = Table(
        id=uuid.uuid4(),
        namespace_id=orders.namespace_id,
        name="forecasts",
        table_type=orders.table_type,
    )
    session.add(table)
    session.commit()
    return table.id


def test_each_scoring_asset_is_compared_with_its_own_first_run(
    catalog: CatalogService, session: Session, principal: PrincipalRef
) -> None:
    """Two assets scoring one version: neither is judged against the other's predictions."""
    versions(session, 1)
    other = _another_table(session)
    (first,) = _predicted(session, principal, {(1,): forecast()}, minutes=0)
    (own,) = _predicted(session, principal, {(1,): forecast(10.0)}, minutes=1, table_id=other)
    (same,) = _predicted(session, principal, {(1,): forecast(10.0)}, minutes=2, table_id=other)
    (back,) = _predicted(session, principal, {(1,): forecast()}, minutes=3)
    assert [r.state for r in (first, own, same, back)] == ["no_history", "no_history", "ok", "ok"]
    assert same.reference_profile_id == own.profile_id
    assert back.reference_profile_id == first.profile_id


def test_reference_previous_compares_with_the_last_run(
    catalog: CatalogService, session: Session, principal: PrincipalRef
) -> None:
    """With ``reference: previous`` a run is compared with the version's run before it."""
    versions(session, 1)
    _predicted(session, principal, {(1,): forecast()}, minutes=0, reference="previous")
    (moved,) = _predicted(
        session, principal, {(1,): forecast(10.0)}, minutes=1, reference="previous"
    )
    (again,) = _predicted(
        session, principal, {(1,): forecast(10.0)}, minutes=2, reference="previous"
    )
    assert (moved.state, again.state) == ("fired", "ok")
    assert again.reference_profile_id == moved.profile_id


def test_forecast_predictions_are_judged_per_segment_and_column(
    catalog: CatalogService, session: Session, principal: PrincipalRef
) -> None:
    """Each horizon and column of each version is compared with the same horizon's first run."""
    versions(session, 1, 2)
    quantiles = ("q10", "q50", "q90")
    pointers: dict[str, str | None] = {"1": "champion", "2": "challenger"}

    def run(shifted: int, minutes: int) -> list[MlDriftResult]:
        """Judge a run whose horizon `shifted` moved, for both versions.

        Parameters
        ----------
        shifted
            The horizon that moved; 0 for none.
        minutes
            When the run was judged.

        Returns
        -------
        list of MlDriftResult
            The results.
        """
        profiles: dict[tuple[object, ...], Profile] = {
            (version, horizon): forecast(10.0 if horizon == shifted else 1.0, columns=quantiles)
            for version in (1, 2)
            for horizon in (1, 2, 3)
        }
        return _predicted(
            session, principal, profiles, minutes=minutes, by=("horizon",), pointers=pointers
        )

    assert {r.state for r in run(0, 0)} == {"no_history"}
    results = run(3, 1)
    assert len(results) == 18
    fired = [r for r in _states(results) if r[-1] == "fired"]
    assert fired == sorted(
        [
            (version, pointers[str(version)], column, repr({"horizon": 3}), "fired")
            for version in (1, 2)
            for column in quantiles
        ],
        key=repr,
    )
    assert {r.state for r in results if r.segment != {"horizon": 3}} == {"ok"}


def test_a_shadow_versions_rows_are_judged_too(
    catalog: CatalogService,
    session: Session,
    principal: PrincipalRef,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The challenger's rows are judged against its own first run; unknown versions are skipped."""
    versions(session, 1, 2)
    pointers: dict[str, str | None] = {"1": "champion", "2": "challenger"}
    _predicted(
        session, principal, {(1,): forecast(), (2,): forecast()}, minutes=0, pointers=pointers
    )
    results = _predicted(
        session,
        principal,
        {
            (1,): forecast(),
            (2,): forecast(10.0),
            (9,): forecast(),
            ("x",): forecast(),
            (0,): forecast(),
            (False, "b"): forecast(),
        },
        minutes=1,
        pointers=pointers,
    )
    assert _states(results) == [
        (1, "champion", "q50", "None", "ok"),
        (2, "challenger", "q50", "None", "fired"),
    ]
    assert sorted(r.getMessage() for r in caplog.records) == [
        f"Predictions of gold.m name a version {value} without a model record; not judged."
        for value in ("0", "9", "False", "x")
    ]
