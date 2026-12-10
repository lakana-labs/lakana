"""The housekeeping sweep of the drift markers no worker profiled (#341)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from drift_test_helpers import _load, _older, _opt_in, _profiles, _signals
from sqlalchemy import update
from task_run_helpers import World, _engine

import lakana_worker.drift_sweep as drift_sweep
import lakana_worker.tasks as tasks_module
from lakana_core.drift.queue import CLAIM_SECONDS, MAX_ATTEMPTS
from lakana_core.models import DriftProfile
from lakana_core.projects.drift import DriftConfig


def _left(world: World, monkeypatch: pytest.MonkeyPatch, loads: int = 1) -> None:
    """Load an opted-in `silver.clean`, its worker leaving every marker, claimed long ago.

    Parameters
    ----------
    world
        The world.
    monkeypatch
        Turns the worker's own profiling off.
    loads
        How many loads after the first, each queuing a marker.
    """
    _load(world)
    _opt_in(world, DriftConfig(columns=("amount",)))
    with monkeypatch.context() as patch:
        patch.setattr(tasks_module, "profile_own_markers", lambda *_a, **_k: None)
        for _ in range(loads):
            _older(world)
            _load(world)
    with world.session() as session:
        session.execute(
            update(DriftProfile).values(
                attempts=1, claimed_at=datetime.now(UTC) - timedelta(seconds=CLAIM_SECONDS + 5)
            )
        )
        session.commit()


def test_a_marker_left_by_a_dead_worker_is_swept(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    _left(world, monkeypatch)
    with world.session() as session:
        assert drift_sweep.sweep_drift(session, _engine(world), should_stop=lambda: False) == 1
        (marker,) = _profiles(session)
        assert (marker.state, marker.attempts) == ("done", 2)
    assert _signals(world) == [("amount", "no_history")]


def test_a_marker_whose_last_attempt_died_fails(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    _left(world, monkeypatch)
    with world.session() as session:
        session.execute(update(DriftProfile).values(attempts=MAX_ATTEMPTS))
        session.commit()
        assert drift_sweep.sweep_drift(session, _engine(world), should_stop=lambda: False) == 1
        (marker,) = _profiles(session)
        assert marker.state == "failed"
    assert _signals(world) == [(None, "no_metrics")]


def test_the_sweep_stops_at_its_budget(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    _left(world, monkeypatch, loads=3)
    engine = _engine(world)
    asked: list[int] = []

    def stop() -> bool:
        """Stop once one marker is done.

        Returns
        -------
        bool
            Whether the sweep must stop.
        """
        asked.append(1)
        return len(asked) > 1

    with world.session() as session:
        assert drift_sweep.sweep_drift(session, engine, should_stop=stop) == 1
    monkeypatch.setattr(drift_sweep, "MAX_DRIFT_PROFILES", 1)
    with world.session() as session:
        assert drift_sweep.sweep_drift(session, engine, should_stop=lambda: False) == 1
    monkeypatch.setattr(drift_sweep, "DRIFT_SWEEP_MAX_SECONDS", -1.0)
    with world.session() as session:
        assert drift_sweep.sweep_drift(session, engine, should_stop=lambda: False) == 0
        assert [row.state for row in _profiles(session)] == ["done", "done", "due"]
    monkeypatch.undo()
    with world.session() as session:
        assert drift_sweep.sweep_drift(session, engine, should_stop=lambda: False) == 1
        assert drift_sweep.sweep_drift(session, engine, should_stop=lambda: False) == 0
