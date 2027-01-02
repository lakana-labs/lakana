"""Drift profiles after a write: the worker profiles its own markers and records drift (#341)."""

from __future__ import annotations

import dataclasses
import logging
import math
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest
from drift_test_helpers import (
    TRAINING_SQL,
    TrainingMarks,
    _clean_snapshot,
    _load,
    _older,
    _opt_in,
    _profiles,
    _signals,
    _trained,
)
from policy_read_helpers import note_validities
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session
from task_run_helpers import World, _claim, _engine, _entry, _start, _task

import lakana_core.catalog.field_ids as field_ids
import lakana_worker.drift_phase as drift_phase
import lakana_worker.model_drift_phase as model_drift_phase
import lakana_worker.tasks as tasks_module
from lakana_core.auth import AllowAllAuthorization
from lakana_core.catalog.json_schema import ColumnSpec
from lakana_core.catalog.metadata import read_metadata
from lakana_core.catalog.service import CatalogService
from lakana_core.drift.profile import Profile, parse_profile
from lakana_core.drift.queue import (
    CLAIM_SECONDS,
    MAX_ATTEMPTS,
    SCORING,
    TRAINING,
    ScoringRead,
    claim_due,
    model_version,
)
from lakana_core.errors import ValidationError
from lakana_core.identifiers import TableRef
from lakana_core.models import (
    DriftProfile,
    MlDriftResult,
    Run,
    RunStatus,
    Table,
    TableHealthSignal,
    TableType,
    TaskRun,
    TaskStatus,
)
from lakana_core.policy.column_masks import ColumnMaskService
from lakana_core.policy.row_filters import RowFilterService
from lakana_core.projects.drift import DriftConfig, entry_drift
from lakana_core.runs.selection import Selection
from lakana_core.runs.store import scheduler_tick
from lakana_core.storage.resolver import StorageResolver
from lakana_worker.activity import ACTIVITY, Activity, TaskClaim
from lakana_worker.drift_phase import profile_own_markers
from lakana_worker.drift_sweep import sweep_drift
from lakana_worker.memory import Limit, record_memory_failure
from lakana_worker.pipeline import _pinned_snapshot
from lakana_worker.tasks import run_claimed


def test_a_shifted_load_fires_drift_after_the_task(world: World) -> None:
    _load(world)
    _opt_in(world, DriftConfig(columns=("amount",)))
    _load(world)
    assert _signals(world) == [("amount", "no_history")]
    _older(world)
    _load(world, scale=100.0)
    assert _signals(world) == [("amount", "no_history"), ("amount", "fired")]
    with world.session() as session:
        first, second = _profiles(session)
        assert (first.state, second.state) == ("done", "done")
        assert second.profile is not None and second.profile["rows"] == 1_000
        fired = session.scalars(
            select(TableHealthSignal).where(TableHealthSignal.state == "fired")
        ).one()
        assert fired.band is not None and fired.band["reference_snapshot_id"] == first.snapshot_id
        assert fired.snapshot_id == second.snapshot_id


def test_a_reference_time_profiles_that_snapshot_once_and_keeps_it(world: World) -> None:
    _load(world)
    with world.session() as session:
        table = session.scalars(select(Table).where(Table.name == "clean")).one()
        storage = StorageResolver(session).for_environment("dev")
        assert table.metadata_location is not None
        snapshot = read_metadata(storage.file_io, table.metadata_location).current_snapshot()
        assert snapshot is not None
    at = datetime.fromtimestamp(math.ceil(snapshot.timestamp_ms / 1000), UTC)
    while datetime.now(UTC) <= at:
        time.sleep(0.05)
    _opt_in(world, DriftConfig(columns=("amount",), reference=f"{at:%Y-%m-%dT%H:%M:%SZ}"))
    _load(world)
    _older(world)
    _load(world, scale=100.0)
    assert _signals(world) == [("amount", "ok"), ("amount", "fired")]
    with world.session() as session:
        kept = session.scalars(select(DriftProfile).where(DriftProfile.reference)).all()
        assert [row.snapshot_id for row in kept] == [snapshot.snapshot_id]
        assert len(_profiles(session)) == 3


def test_the_walk_to_a_reference_time_has_one_deadline(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    _load(world)
    _load(world)
    now = [100.0]
    monkeypatch.setattr(field_ids, "_clock", lambda: now[0])
    deadlines: list[float] = []

    def rewritten(*args: object) -> bool:
        """Note the deadline, take three seconds and go on to the parent.

        Parameters
        ----------
        *args
            As `rewrites_rows` takes them; the deadline comes last.

        Returns
        -------
        bool
            Always `True`.
        """
        assert isinstance(args[-1], float)
        deadlines.append(args[-1])
        now[0] += 3
        return True

    monkeypatch.setattr(drift_phase, "rewrites_rows", rewritten)
    config = DriftConfig(columns=("amount",), reference="2100-01-01T00:00:00+00:00")
    with world.session() as session:
        table = session.scalars(select(Table).where(Table.name == "clean")).one()
        storage = StorageResolver(session).for_environment("dev")
        assert table.metadata_location is not None
        metadata = read_metadata(storage.file_io, table.metadata_location)
        drift_phase._keep_reference_time(
            session,
            table,
            DriftProfile(),
            config,
            metadata,
            storage.file_io,
            lambda _: pytest.fail("nothing is left to profile"),
        )
    assert deadlines == [105.0, 105.0]


@pytest.mark.parametrize(("deadline", "seconds"), [(120, 300), (50_000, 970)])
def test_a_profile_signs_its_files_for_the_time_it_may_take(
    world: World, monkeypatch: pytest.MonkeyPatch, deadline: float, seconds: int
) -> None:
    """The shorter of the profile's time and the query's time limit counts, and 300 s at least."""
    _load(world)
    _opt_in(world, DriftConfig(columns=("amount",)))
    _load(world)
    asked = note_validities(monkeypatch)
    with world.session() as session:
        (marker,) = _profiles(session)
        profile = drift_phase.run_profile(session, _engine(world), marker, deadline=deadline)

    assert profile is not None and profile.rows == 1_000
    assert set(asked) == {seconds}


def test_a_failing_profile_never_fails_the_task(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: object, **_kwargs: object) -> None:
        """Fail as a profile whose storage is down.

        Parameters
        ----------
        *_args
            Ignored.
        **_kwargs
            Ignored.

        Raises
        ------
        OSError
            Always.
        """
        raise OSError("storage down")

    _load(world)
    _opt_in(world, DriftConfig(columns=("amount",)))
    monkeypatch.setattr(drift_phase, "_profile_snapshot", broken)
    _load(world)
    assert _signals(world) == []
    with world.session() as session:
        (marker,) = _profiles(session)
        assert (marker.state, marker.attempts) == ("due", 1)
        assert marker.claimed_at is not None


def test_a_marker_fails_after_three_attempts(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    _load(world)
    _opt_in(world, DriftConfig(columns=("amount",)))
    monkeypatch.setattr(drift_phase, "_profile_snapshot", _raise)
    _load(world)
    engine = _engine(world)
    for _ in range(MAX_ATTEMPTS - 1):
        with world.session() as session:
            session.execute(
                update(DriftProfile).values(
                    claimed_at=datetime.now(UTC) - timedelta(seconds=CLAIM_SECONDS + 5)
                )
            )
            session.commit()
            assert sweep_drift(session, engine, should_stop=lambda: False) in (0, 1)
    with world.session() as session:
        (marker,) = _profiles(session)
        assert (marker.state, marker.attempts) == ("failed", MAX_ATTEMPTS)
    (row,) = _signals(world)
    assert row == (None, "no_metrics")


def test_a_marker_without_drift_any_more_is_dropped(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    _load(world)
    _opt_in(world, DriftConfig(columns=("amount",)))
    monkeypatch.setattr(tasks_module, "profile_own_markers", lambda *_a, **_k: None)
    task_run = _load(world)
    with world.session() as session:
        session.execute(update(Table).values(drift_config=None))
        session.commit()
        drift_phase.profile_own_markers(session, _engine(world), task_run)
        (marker,) = _profiles(session)
        assert marker.state == "failed"
    assert _signals(world) == []


def test_the_run_ends_while_its_worker_judges_and_says_so(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The run can end before the worker profiled what its task queued (#1069).

    The task's success is recorded with its worker as `drift_worker`, so the run's reader can
    see that drift is still to come; the worker clears it when its own profiles are done.
    """
    _load(world)
    _opt_in(world, DriftConfig(columns=("amount",)))
    monkeypatch.setattr(tasks_module, "profile_own_markers", lambda *_a, **_k: None)
    task_run = _load(world)
    with world.session() as session:
        task = session.get(TaskRun, task_run)
        assert task is not None and task.drift_worker == "w1"
        run = session.get(Run, task.run_id)
        assert run is not None and run.status is RunStatus.SUCCEEDED
        (marker,) = _profiles(session)
        assert marker.state == "due"
        drift_phase.profile_own_markers(session, _engine(world), task_run)
    with world.session() as session:
        task = session.get(TaskRun, task_run)
        assert task is not None and task.drift_worker is None
        (marker,) = _profiles(session)
        assert marker.state == "done"


def test_the_pass_clears_only_its_own_name(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """A task that names another worker since keeps that name; the readers still wait for it."""
    _load(world)
    _opt_in(world, DriftConfig(columns=("amount",)))
    monkeypatch.setattr(tasks_module, "profile_own_markers", lambda *_a, **_k: None)
    task_run = _load(world)
    with world.session() as session:
        session.execute(update(TaskRun).values(drift_worker="w2"))
        session.commit()
        drift_phase.profile_own_markers(session, _engine(world), task_run)
    with world.session() as session:
        task = session.get(TaskRun, task_run)
        assert task is not None and task.drift_worker == "w2"


def test_a_refused_recording_runs_no_pass(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """A worker whose claim was lost at the recording profiles nothing and names nobody."""
    _load(world)
    _opt_in(world, DriftConfig(columns=("amount",)))
    passes: list[uuid.UUID] = []
    monkeypatch.setattr(
        tasks_module, "profile_own_markers", lambda _s, _e, task_run_id: passes.append(task_run_id)
    )
    monkeypatch.setattr(tasks_module, "record_attempt", lambda *_a, **_k: False)
    with world.session() as session:
        stored = session.scalar(select(Table.drift_config).where(Table.name == "clean"))
    world.set_manifest(
        _entry("silver.clean", "SELECT 1::BIGINT AS id, 1.0 AS amount", drift=stored)
    )
    _start(world, Selection(patterns=("silver.clean",)))
    run_claimed(_engine(world), _claim(world))
    assert passes == []
    task = _task(world, "silver.clean")
    assert task.drift_worker is None


def test_a_task_that_queued_no_drift_names_no_worker(world: World) -> None:
    """A table without `drift:` queues nothing, so its task names no judging worker."""
    task_run = _load(world)
    with world.session() as session:
        task = session.get(TaskRun, task_run)
        assert task is not None and task.drift_worker is None


def test_a_pass_that_fails_still_hands_its_markers_on(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Whatever stops the worker's own pass, the run no longer waits for it; the sweep goes on."""
    _load(world)
    _opt_in(world, DriftConfig(columns=("amount",)))
    monkeypatch.setattr(tasks_module, "profile_own_markers", lambda *_a, **_k: None)
    task_run = _load(world)
    monkeypatch.setattr(drift_phase, "claim_due", _raise)
    with world.session() as session:
        drift_phase.profile_own_markers(session, _engine(world), task_run)
    with world.session() as session:
        task = session.get(TaskRun, task_run)
        assert task is not None and task.drift_worker is None
        (marker,) = _profiles(session)
        assert marker.state == "due"


def test_a_name_that_cannot_be_cleared_only_logs(caplog: pytest.LogCaptureFixture) -> None:
    """Clearing `drift_worker` never raises: the run's reader stops waiting with the heartbeat."""

    class _Gone:
        """A session whose database went away."""

        def rollback(self) -> None:
            """Roll back nothing."""

        def execute(self, *_args: object) -> None:
            """Fail as a database that went away.

            Parameters
            ----------
            *_args
                Ignored.

            Raises
            ------
            RuntimeError
                Always.
            """
            raise RuntimeError("gone")

    drift_phase._hand_on(_Gone(), uuid.uuid4(), "w1")  # ty: ignore[invalid-argument-type]
    assert "could not be marked as done with its drift profiles (RuntimeError)" in caplog.text


def test_profiling_own_markers_never_raises(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(*_args: object, **_kwargs: object) -> list[DriftProfile]:
        """Fail as a database that went away.

        Parameters
        ----------
        *_args
            Ignored.
        **_kwargs
            Ignored.

        Raises
        ------
        RuntimeError
            Always.
        """
        raise RuntimeError("gone")

    monkeypatch.setattr(drift_phase, "claim_due", broken)
    with world.session() as session:
        drift_phase.profile_own_markers(session, _engine(world), uuid.uuid4())
    assert "could not be computed (RuntimeError)" in caplog.text


def _raise(*_args: object, **_kwargs: object) -> None:
    """Fail as a profile whose query failed.

    Parameters
    ----------
    *_args
        Ignored.
    **_kwargs
        Ignored.

    Raises
    ------
    OSError
        Always.
    """
    raise OSError("query failed")


def test_a_snapshot_no_longer_in_the_history_is_not_profiled(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    _load(world)
    _opt_in(world, DriftConfig(columns=("amount",)))
    monkeypatch.setattr(tasks_module, "profile_own_markers", lambda *_a, **_k: None)
    task_run = _load(world)
    with world.session() as session:
        session.execute(update(DriftProfile).values(snapshot_id=404))
        session.commit()
        drift_phase.profile_own_markers(session, _engine(world), task_run)
        (marker,) = _profiles(session)
        assert marker.state == "failed"
    assert _signals(world) == []


def test_columns_the_table_does_not_have_profile_nothing(world: World) -> None:
    _load(world)
    _opt_in(world, DriftConfig(columns=("gone",)))
    _load(world)
    with world.session() as session:
        (marker,) = _profiles(session)
        assert marker.state == "done"
        assert marker.profile is not None and marker.profile["columns"] == []
    assert _signals(world) == []


def test_a_table_outside_its_location_is_not_read(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    _load(world)
    _opt_in(world, DriftConfig(columns=("amount",)))
    monkeypatch.setattr(drift_phase, "is_owned_by_location_given_nested", lambda *_a: False)
    _load(world)
    monkeypatch.setattr(drift_phase, "is_id_suffixed_location", lambda *_a: False)
    _older(world)
    _load(world)
    with world.session() as session:
        assert [(m.state, m.attempts) for m in _profiles(session)] == [("due", 1), ("due", 1)]


def test_all_columns_profiles_each_column_in_schema_order(world: World) -> None:
    _load(world)
    _opt_in(world, DriftConfig(columns="all"))
    _load(world)
    with world.session() as session:
        (marker,) = _profiles(session)
        assert marker.profile is not None
        assert [column["name"] for column in marker.profile["columns"]] == ["id", "amount"]


def test_a_reference_time_before_the_table_keeps_nothing(world: World) -> None:
    _load(world)
    _opt_in(world, DriftConfig(columns=("amount",), reference="2000-01-01T00:00:00Z"))
    _load(world)
    with world.session() as session:
        (marker,) = _profiles(session)
        assert marker.state == "done"
        assert session.scalars(select(DriftProfile).where(DriftProfile.reference)).all() == []


def _held(world: World, monkeypatch: pytest.MonkeyPatch) -> uuid.UUID:
    """Build `silver.clean` with drift, its marker left for a later call.

    Parameters
    ----------
    world
        The world.
    monkeypatch
        Pytest's monkeypatch.

    Returns
    -------
    uuid.UUID
        The task run that queued the marker.
    """
    _load(world)
    _opt_in(world, DriftConfig(columns=("amount",)))
    monkeypatch.setattr(tasks_module, "profile_own_markers", lambda *_a, **_k: None)
    return _load(world)


def test_a_draining_worker_leaves_its_markers_to_the_sweep(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    task_run = _held(world, monkeypatch)
    engine = _engine(world)
    engine.drain.set()
    with world.session() as session:
        drift_phase.profile_own_markers(session, engine, task_run)
        (marker,) = _profiles(session)
        # Unclaimed: the next sweep takes it at once.
        assert (marker.state, marker.attempts, marker.claimed_at) == ("due", 0, None)


def test_own_markers_are_claimed_one_at_a_time(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A marker is claimed only when its profile starts, so no claim ages while another runs."""
    task_run = _held(world, monkeypatch)
    with world.session() as session:
        (first,) = _profiles(session)
        session.add(
            DriftProfile(
                id=uuid.uuid4(),
                environment_id=first.environment_id,
                subject="table",
                table_id=first.table_id,
                snapshot_id=first.snapshot_id,
                sequence_number=first.sequence_number,
                task_run_id=task_run,
                state="due",
                attempts=0,
                reference=False,
                created_at=first.created_at + timedelta(seconds=1),
            )
        )
        session.commit()
    claimed_while: list[int] = []
    real = drift_phase.handle_marker

    def counting(session: Session, engine: object, row: DriftProfile) -> bool:
        """Count the claimed markers, then handle the row.

        Parameters
        ----------
        session
            Database session.
        engine
            The run engine.
        row
            The claimed marker.

        Returns
        -------
        bool
            What `handle_marker` returns.
        """
        with world.session() as other:
            claimed_while.append(
                len(
                    other.scalars(
                        select(DriftProfile).where(DriftProfile.claimed_at.is_not(None))
                    ).all()
                )
            )
        return real(session, engine, row)  # ty: ignore[invalid-argument-type]

    monkeypatch.setattr(drift_phase, "handle_marker", counting)
    with world.session() as session:
        drift_phase.profile_own_markers(session, _engine(world), task_run)
        assert [m.state for m in _profiles(session)] == ["done", "done"]
    assert claimed_while == [1, 1]


def test_at_most_its_cap_of_own_markers_is_profiled(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    task_run = _held(world, monkeypatch)
    with world.session() as session:
        (first,) = _profiles(session)
        session.add(
            DriftProfile(
                id=uuid.uuid4(),
                environment_id=first.environment_id,
                subject="table",
                table_id=first.table_id,
                snapshot_id=first.snapshot_id,
                sequence_number=first.sequence_number,
                task_run_id=task_run,
                state="due",
                attempts=0,
                reference=False,
                created_at=first.created_at + timedelta(seconds=1),
            )
        )
        session.commit()
    monkeypatch.setattr(drift_phase, "MAX_OWN_MARKERS", 1)
    with world.session() as session:
        drift_phase.profile_own_markers(session, _engine(world), task_run)
        assert [(m.state, m.attempts) for m in _profiles(session)] == [("done", 1), ("due", 0)]


def _taken_over(world: World, *, fail: bool) -> Callable[..., Profile]:
    """Build a profile that outlives its claim: a sweep takes the marker meanwhile.

    Parameters
    ----------
    world
        The world.
    fail
        Whether the profile then fails instead of returning.

    Returns
    -------
    Callable
        A stand-in for `drift_phase._profile_snapshot`.
    """

    def outlived(*_args: object, **_kwargs: object) -> Profile:
        """Let the claim age and a sweep take the marker, then end.

        Parameters
        ----------
        *_args
            Ignored.
        **_kwargs
            Ignored.

        Returns
        -------
        Profile
            An empty profile.

        Raises
        ------
        OSError
            When the profile fails.
        """
        with world.session() as other:
            old = datetime.now(UTC) - timedelta(seconds=CLAIM_SECONDS + 5)
            other.execute(update(DriftProfile).values(claimed_at=old))
            claim_due(other, limit=1, now=datetime.now(UTC))
            other.commit()
        if fail:
            raise OSError("query failed")
        return Profile(rows=0, sampled=None, columns=())

    return outlived


def test_a_last_attempt_whose_claim_was_taken_over_fails_nothing(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    task_run = _held(world, monkeypatch)
    monkeypatch.setattr(drift_phase, "_profile_snapshot", _taken_over(world, fail=True))
    with world.session() as session:
        session.execute(update(DriftProfile).values(attempts=MAX_ATTEMPTS - 1))
        session.commit()
        drift_phase.profile_own_markers(session, _engine(world), task_run)
        (marker,) = _profiles(session)
        assert (marker.state, marker.attempts) == ("due", MAX_ATTEMPTS + 1)
    assert _signals(world) == []


def test_a_claim_the_sweep_took_over_records_nothing(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A profile that outlived its claim leaves the marker to the sweep that took it."""
    task_run = _held(world, monkeypatch)
    monkeypatch.setattr(drift_phase, "_profile_snapshot", _taken_over(world, fail=False))
    with world.session() as session:
        drift_phase.profile_own_markers(session, _engine(world), task_run)
        (marker,) = _profiles(session)
        assert (marker.state, marker.attempts, marker.profile) == ("due", 2, None)
    assert _signals(world) == []


def test_a_marker_gone_during_its_profile_is_finished(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    task_run = _held(world, monkeypatch)

    def dropped(*_args: object, **_kwargs: object) -> None:
        """Delete the marker, as a retention sweep would, then fail.

        Parameters
        ----------
        *_args
            Ignored.
        **_kwargs
            Ignored.

        Raises
        ------
        OSError
            Always.
        """
        with world.session() as other:
            other.execute(delete(DriftProfile))
            other.commit()
        raise OSError("query failed")

    monkeypatch.setattr(drift_phase, "_profile_snapshot", dropped)
    with world.session() as session:
        (row,) = claim_due(session, limit=1, now=datetime.now(UTC), task_run_id=task_run)
        session.commit()
        assert drift_phase.handle_marker(session, _engine(world), row) is True
        assert _profiles(session) == []


def test_a_last_attempt_of_a_table_without_drift_records_nothing(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    _held(world, monkeypatch)
    with world.session() as session:
        session.execute(update(Table).values(drift_config=None))
        session.execute(update(DriftProfile).values(attempts=MAX_ATTEMPTS + 1))
        session.commit()
        (row,) = _profiles(session)
        assert drift_phase.handle_marker(session, _engine(world), row) is True
        (marker,) = _profiles(session)
        assert marker.state == "failed"
    assert _signals(world) == []


def test_a_table_marker_whose_failure_cannot_be_recorded_still_finishes(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A table's failure rows that cannot be written end the marker failed, logged (#1086)."""
    _held(world, monkeypatch)

    def unwritable(*_args: object, **_kwargs: object) -> None:
        raise OSError("the signals could not be written")

    monkeypatch.setattr(drift_phase, "record_drift", unwritable)
    caplog.set_level(logging.WARNING, logger=drift_phase.__name__)
    with world.session() as session:
        session.execute(update(DriftProfile).values(attempts=MAX_ATTEMPTS + 1))
        session.commit()
        (row,) = _profiles(session)
        assert drift_phase.handle_marker(session, _engine(world), row) is True
        (marker,) = _profiles(session)
        assert marker.state == "failed"
    assert _signals(world) == []
    (logged,) = [r for r in caplog.records if "could not record its failure" in r.getMessage()]
    assert "finished it as failed without results" in logged.getMessage()
    assert logged.exc_info is not None


def test_the_first_build_of_a_drift_table_profiles_its_first_snapshot(world: World) -> None:
    drift = entry_drift(DriftConfig(columns=("amount",)))
    world.set_manifest(
        _entry("silver.clean", "SELECT range AS amount FROM range(1000)", drift=drift)
    )
    _start(world, Selection(patterns=("silver.clean",)))
    run_claimed(_engine(world), _claim(world))
    assert _task(world, "silver.clean").status is TaskStatus.SUCCEEDED
    with world.session() as session:
        (marker,) = _profiles(session)
        assert marker.state == "done"
    assert _signals(world) == [("amount", "no_history")]


def test_a_listing_out_of_time_is_unreadable(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The deadline covers the listing of the snapshot's files as well as the query."""
    task_run = _held(world, monkeypatch)
    monkeypatch.setattr(field_ids, "_clock", lambda: math.inf)
    with world.session() as session:
        session.execute(update(DriftProfile).values(attempts=MAX_ATTEMPTS - 1))
        session.commit()
        drift_phase.profile_own_markers(session, _engine(world), task_run)
        (marker,) = _profiles(session)
        assert marker.state == "failed"
        (row,) = session.scalars(
            select(TableHealthSignal).where(TableHealthSignal.signal == "drift")
        ).all()
        assert row.observed is not None and row.observed["reason"] == "unreadable"


def _training(world: World) -> DriftProfile:
    """Read `silver.m`'s one training profile.

    Parameters
    ----------
    world
        The world.

    Returns
    -------
    DriftProfile
        The row.
    """
    with world.session() as session:
        return session.scalars(select(DriftProfile).where(DriftProfile.subject == TRAINING)).one()


def _queue_and_profile(world: World, marks: TrainingMarks) -> None:
    """Queue a stored version's training profile and profile it, as the attempt's worker does.

    Parameters
    ----------
    world
        The world.
    marks
        What the attempt queues.
    """
    with world.session() as session:
        marks(session)
        profile_own_markers(session, _engine(world), marks.task_run_id)


def test_a_trained_version_gets_its_training_profile(world: World) -> None:
    """The worker reads the training set again, as the run's principal, and stores its profile."""
    _queue_and_profile(world, _trained(world, _load(world)))
    row = _training(world)
    assert (row.state, row.parameter, row.attempts, row.read) == ("done", "train", 1, None)
    profile = parse_profile(row.profile)
    assert profile.rows == 1000
    (amount,) = profile.columns
    assert (amount.name, amount.kind, amount.counts_only) == ("amount", "number", False)
    assert amount.quantiles is not None and amount.quantiles[-1] == pytest.approx(96.0)


def test_a_training_profile_signs_its_files_for_the_time_a_profile_may_take(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two minutes for the whole profile, so the shortest validity and not the query limit's."""
    marks = _trained(world, _load(world))
    asked = note_validities(monkeypatch)
    _queue_and_profile(world, marks)
    assert _training(world).state == "done"
    assert set(asked) == {300}


def test_the_profile_is_read_at_the_recorded_snapshots(world: World) -> None:
    """A write after training changes nothing: the read is pinned at the training's snapshots."""
    marks = _trained(world, _load(world))
    _load(world, scale=10.0)
    _queue_and_profile(world, marks)
    (amount,) = parse_profile(_training(world).profile).columns
    assert amount.quantiles is not None and amount.quantiles[-1] == pytest.approx(96.0)


def test_features_of_a_table_restricted_for_the_training_reads_are_counts_only(
    world: World,
) -> None:
    """A table a policy restricted for the training reads keeps no values in the profile."""
    _queue_and_profile(world, _trained(world, _load(world), restricted=("silver.clean",)))
    (amount,) = parse_profile(_training(world).profile).columns
    assert (amount.counts_only, amount.quantiles, amount.rows, amount.nulls) == (
        True,
        None,
        1000,
        0,
    )


@pytest.mark.parametrize("policy", ["mask", "filter"])
@pytest.mark.parametrize("spine", ["silver.clean", "silver.clean_view"])
def test_a_policy_on_the_table_or_behind_a_view_counts_its_features_only(
    world: World, policy: str, spine: str
) -> None:
    """A real mask or row filter on the table, read directly or through a view: no values (D11)."""
    task = _load(world)
    with world.session() as session:
        admin, ref = world.admin, TableRef.from_dotted("dev", "silver.clean")
        catalog = CatalogService(session, StorageResolver(session), AllowAllAuthorization())
        if spine == "silver.clean_view":
            catalog.create_or_replace_view(
                admin,
                TableRef.from_dotted("dev", spine),
                sql="SELECT id, amount FROM silver.clean",
                references=catalog.resolve_lineage_sources(admin, "dev", ["silver.clean"]),
                columns=[
                    ColumnSpec(name="id", type="long", nullable=True),
                    ColumnSpec(name="amount", type="double", nullable=True),
                ],
            )
        if policy == "mask":
            ColumnMaskService(session, AllowAllAuthorization(), catalog).create(
                admin,
                principal=admin.name,
                environment="dev",
                namespace="silver",
                table=ref.name,
                column="amount",
                expression="0.0",
            )
        else:
            RowFilterService(session, AllowAllAuthorization(), catalog).create(
                admin,
                principal=admin.name,
                environment="dev",
                namespace="silver",
                table=ref.name,
                expression="id < 500",
            )
        session.commit()
    _queue_and_profile(world, _trained(world, task, spine=spine))
    profile = parse_profile(_training(world).profile)
    (amount,) = profile.columns
    assert (amount.counts_only, amount.quantiles) == (True, None)
    assert profile.rows == (1000 if policy == "mask" else 500)


def test_a_failed_training_profile_leaves_the_version_usable(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A profile that fails three times is failed; the version stays as it was."""
    monkeypatch.setattr(model_drift_phase, "execute_query", _raise)
    _queue_and_profile(world, _trained(world, _load(world)))
    engine = _engine(world)
    for _ in range(MAX_ATTEMPTS - 1):
        with world.session() as session:
            session.execute(
                update(DriftProfile).values(
                    claimed_at=datetime.now(UTC) - timedelta(seconds=CLAIM_SECONDS + 5)
                )
            )
            session.commit()
            assert sweep_drift(session, engine, should_stop=lambda: False) in (0, 1)
    row = _training(world)
    assert (row.state, row.attempts, row.profile, row.read) == ("failed", MAX_ATTEMPTS, None, None)
    with world.session() as session:
        version = model_version(session, "dev", "silver.m", 1)
        assert version is not None and version.features_json == [{"name": "amount", "type": None}]


def test_queueing_a_models_profiles_never_raises(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A failure to queue rolls back its own savepoint only; the recording goes on."""
    task = _load(world)
    marks = model_drift_phase.ModelMarks(
        task_run_id=task, principal_id=world.admin.id, environment="dev", asset="silver.clean"
    )
    monkeypatch.setattr(model_drift_phase, "mark_scoring_due", _raise)
    with world.session() as session:
        session.execute(update(TaskRun).where(TaskRun.id == task).values(error_message="kept"))
        marks(session)
        session.commit()
        assert _profiles(session) == []
        kept = session.get(TaskRun, task)
        assert kept is not None and kept.error_message == "kept"
    assert [r.getMessage() for r in caplog.records if r.name == model_drift_phase.__name__] == [
        f"The drift profiles of task run {task} could not be queued (OSError)."
    ]


def test_a_pinned_read_reads_only_a_recorded_snapshot_still_in_the_history(world: World) -> None:
    """An earlier snapshot is read; a table not recorded, or a snapshot gone, is refused."""
    _load(world)
    with world.session() as session:
        first = _clean_snapshot(session)
    _load(world)
    with world.session() as session:
        table = session.scalars(select(Table).where(Table.name == "clean")).one()
        assert table.metadata_location is not None
        storage = StorageResolver(session).for_environment("dev")
        metadata = read_metadata(storage.file_io, table.metadata_location)
    assert _pinned_snapshot("silver.clean", metadata, {"silver.clean": first}) == first
    assert _pinned_snapshot("silver.clean", metadata, {"silver.clean": None}) is None
    with pytest.raises(ValidationError) as caught:
        _pinned_snapshot("silver.clean", metadata, {})
    assert str(caught.value) == (
        "silver.clean was not read at a recorded snapshot; a pinned read cannot read it"
    )
    with pytest.raises(ValidationError) as caught:
        _pinned_snapshot("silver.clean", metadata, {"silver.clean": 404})
    assert str(caught.value) == (
        "snapshot 404 of silver.clean is no longer in the table's history; it cannot be read again"
    )


def _scoring(
    world: World,
    task_run_id: uuid.UUID,
    pins: dict[str, int] | None,
    *,
    asset: str = "silver.clean",
) -> list[MlDriftResult]:
    """Queue and profile a scoring run of `silver.m` version 1, with the pins its read recorded.

    Parameters
    ----------
    world
        The world.
    task_run_id
        The scoring task run.
    pins
        The snapshots the task's read recorded; `None` for a read the task never made.
    asset
        The scoring asset.

    Returns
    -------
    list of MlDriftResult
        The results of the run.
    """
    read = ScoringRead(
        parameter="scores", model="silver.m", version=1, pointer="champion", sql=TRAINING_SQL
    )
    marks = model_drift_phase.ModelMarks(
        task_run_id=task_run_id,
        principal_id=world.admin.id,
        environment="dev",
        asset=asset,
        scoring=(read,),
    )
    with world.session() as session:
        marks(session)
        session.commit()
        if pins is not None:
            marker = session.scalars(
                select(DriftProfile).where(
                    DriftProfile.subject == SCORING, DriftProfile.state == "due"
                )
            ).one()
            marker.read = {**(marker.read or {}), "pins": pins}
            session.commit()
        profile_own_markers(session, _engine(world), task_run_id)
        return list(
            session.scalars(select(MlDriftResult).where(MlDriftResult.task_run_id == task_run_id))
        )


def test_a_shifted_scoring_set_fires_against_the_training_data(world: World) -> None:
    """The worker reads the scoring set again at the read's snapshots and judges each feature."""
    task = _load(world)
    _queue_and_profile(world, _trained(world, task))
    with world.session() as session:
        trained_at = _clean_snapshot(session)
    (same,) = _scoring(world, task, {"silver.clean": trained_at})
    assert (same.kind, same.column_name, same.state, same.pointer) == (
        "feature",
        "amount",
        "ok",
        "champion",
    )
    shifted = _load(world, scale=10.0)
    with world.session() as session:
        now = _clean_snapshot(session)
    (moved,) = _scoring(world, shifted, {"silver.clean": now})
    assert (moved.state, moved.snapshots, moved.run_id != same.run_id) == (
        "fired",
        {"silver.clean": now},
        True,
    )
    with world.session() as session:
        clean = session.scalars(select(Table.id).where(Table.name == "clean")).one()
    assert (moved.table_id, moved.scoring_set) == (clean, "scores")


def test_an_artifact_scoring_asset_files_its_results_under_its_artifact(world: World) -> None:
    """An asset that writes an artifact, not a table, has its own key all the same (#1057).

    Its artifact is a catalog row, so two artifact assets that score one version under one
    scoring set's name never share a key.
    """
    task = _load(world)
    _queue_and_profile(world, _trained(world, task))
    with world.session() as session:
        clean = session.scalars(select(Table).where(Table.name == "clean")).one()
        artifacts = {}
        for name in ("art_a", "art_b"):
            row = Table(
                id=uuid.uuid4(),
                namespace_id=clean.namespace_id,
                name=name,
                table_type=TableType.ARTIFACT,
            )
            session.add(row)
            artifacts[name] = row.id
        session.commit()
        pins = {"silver.clean": _clean_snapshot(session)}
    (first,) = _scoring(world, task, pins, asset="silver.art_a")
    both = _scoring(world, task, pins, asset="silver.art_b")
    assert (first.table_id, first.scoring_set) == (artifacts["art_a"], "scores")
    assert sorted((r.table_id, r.scoring_set) for r in both) == sorted(
        (artifacts[name], "scores") for name in ("art_a", "art_b")
    )


def test_a_scoring_asset_that_is_gone_is_not_judged(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    """Results filed under no asset would share their key with any other such asset (#1057)."""
    task = _load(world)
    _queue_and_profile(world, _trained(world, task))
    assert _scoring(world, task, None, asset="silver.gone") == []
    with world.session() as session:
        assert (
            session.scalars(select(DriftProfile).where(DriftProfile.subject == SCORING)).all() == []
        )
    assert [r.getMessage() for r in caplog.records if r.name == model_drift_phase.__name__] == [
        f"The scoring asset silver.gone of task run {task} no longer exists; its scoring sets' "
        "drift is not judged."
    ]


@pytest.mark.parametrize("last", [False, True], ids=["worker", "sweep"])
def test_a_scoring_asset_dropped_before_its_profile_is_not_judged(
    world: World, caplog: pytest.LogCaptureFixture, last: bool
) -> None:
    """Dropped after its marker was queued: the marker finishes, with no result (#1057).

    On the worker's path and on the last attempt's failure path alike; a result filed under the
    dropped row would fail its foreign key, so the marker would never finish.
    """
    task = _load(world)
    _queue_and_profile(world, _trained(world, task))
    with world.session() as session:
        clean = session.scalars(select(Table).where(Table.name == "clean")).one()
        art = Table(
            id=uuid.uuid4(),
            namespace_id=clean.namespace_id,
            name="art",
            table_type=TableType.ARTIFACT,
        )
        session.add(art)
        art_id = art.id
        session.commit()
        pins = {"silver.clean": _clean_snapshot(session)}
    read = ScoringRead(
        parameter="scores", model="silver.m", version=1, pointer=None, sql=TRAINING_SQL
    )
    marks = model_drift_phase.ModelMarks(
        task_run_id=task,
        principal_id=world.admin.id,
        environment="dev",
        asset="silver.art",
        scoring=(read,),
    )
    with world.session() as session:
        marks(session)
        marker = session.scalars(select(DriftProfile).where(DriftProfile.subject == SCORING)).one()
        marker.read = {**(marker.read or {}), "pins": pins}
        if last:
            marker.attempts = MAX_ATTEMPTS
        gone = session.get(Table, art_id)
        session.delete(gone)
        session.commit()
        if last:
            session.execute(
                update(DriftProfile).values(
                    claimed_at=datetime.now(UTC) - timedelta(seconds=CLAIM_SECONDS + 5)
                )
            )
            session.commit()
            sweep_drift(session, _engine(world), should_stop=lambda: False)
        else:
            profile_own_markers(session, _engine(world), task)
        marker = session.scalars(select(DriftProfile).where(DriftProfile.subject == SCORING)).one()
        assert marker.state == "failed"
        assert session.scalars(select(MlDriftResult)).all() == []
    assert (
        f"The scoring asset of drift profile {marker.id} no longer exists; it is not judged."
        in [r.getMessage() for r in caplog.records if r.name == model_drift_phase.__name__]
    )


def test_a_read_the_harness_did_not_make_says_not_read(world: World) -> None:
    """A scoring set the task never read has nothing to read again: no_metrics, not_read."""
    task = _load(world)
    _queue_and_profile(world, _trained(world, task))
    (result,) = _scoring(world, task, None)
    assert (result.column_name, result.state, result.observed) == (
        "amount",
        "no_metrics",
        {"reason": "not_read"},
    )
    with world.session() as session:
        marker = session.scalars(select(DriftProfile).where(DriftProfile.subject == SCORING)).one()
        assert (marker.state, marker.read) == ("failed", None)


def test_a_failed_scoring_profile_says_so_per_feature(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A scoring profile that fails for good says no_metrics with the reason for each feature."""
    task = _load(world)
    _queue_and_profile(world, _trained(world, task))
    monkeypatch.setattr(model_drift_phase, "execute_query", _raise)
    with world.session() as session:
        pins = {"silver.clean": _clean_snapshot(session)}
        session.execute(update(DriftProfile).values(attempts=MAX_ATTEMPTS - 1))
        session.commit()
    assert _scoring(world, task, pins) == []
    with world.session() as session:
        session.execute(
            update(DriftProfile)
            .where(DriftProfile.subject == SCORING)
            .values(
                attempts=MAX_ATTEMPTS,
                claimed_at=datetime.now(UTC) - timedelta(seconds=CLAIM_SECONDS + 5),
            )
        )
        session.commit()
        sweep_drift(session, _engine(world), should_stop=lambda: False)
        (result,) = session.scalars(select(MlDriftResult))
    assert (result.state, result.observed) == ("no_metrics", {"reason": "error"})


@pytest.mark.parametrize("path", ["worker", "sweep"])
def test_a_model_marker_whose_failure_cannot_be_recorded_still_finishes(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, path: str
) -> None:
    """A fallback that raises finishes the marker failed, without results, and logs it (#1086).

    `worker` fails the last attempt in the scoring task's worker; `sweep` takes over a marker
    whose last attempt's worker died, and goes on to the next one, which fails alike.
    """
    task = _load(world)
    _queue_and_profile(world, _trained(world, task))

    def unwritable(*_args: object, **_kwargs: object) -> None:
        raise OSError("the results could not be written")

    monkeypatch.setattr(model_drift_phase, "execute_query", _raise)
    monkeypatch.setattr(model_drift_phase, "_record", unwritable)
    with world.session() as session:
        pins = {"silver.clean": _clean_snapshot(session)}
    caplog.set_level(logging.WARNING, logger=drift_phase.__name__)
    assert _scoring(world, task, pins) == []  # its first attempt fails
    caplog.clear()
    with world.session() as session:
        if path == "worker":
            # The last attempt, in the task's worker, which claims only what is unclaimed.
            session.execute(
                update(DriftProfile)
                .where(DriftProfile.subject == SCORING)
                .values(attempts=MAX_ATTEMPTS - 1, claimed_at=None)
            )
            session.commit()
            profile_own_markers(session, _engine(world), task)
        if path == "sweep":
            # Its worker died during the last attempt; another marker waits behind it.
            session.execute(
                update(DriftProfile)
                .where(DriftProfile.subject == SCORING)
                .values(
                    state="due",
                    attempts=MAX_ATTEMPTS + 1,
                    claimed_at=datetime.now(UTC) - timedelta(seconds=CLAIM_SECONDS + 5),
                )
            )
            first = session.scalars(
                select(DriftProfile).where(DriftProfile.subject == SCORING)
            ).one()
            columns = {c.key: getattr(first, c.key) for c in DriftProfile.__table__.columns}
            later = first.created_at + timedelta(seconds=1)
            session.add(DriftProfile(**{**columns, "id": uuid.uuid4(), "created_at": later}))
            session.commit()
            assert sweep_drift(session, _engine(world), should_stop=lambda: False) == 2
        markers = session.scalars(select(DriftProfile).where(DriftProfile.subject == SCORING))
        assert [marker.state for marker in markers] == ["failed"] * (2 if path == "sweep" else 1)
        assert session.scalars(select(MlDriftResult)).all() == []
    fallback = [r for r in caplog.records if "could not record its failure" in r.getMessage()]
    assert len(fallback) == (2 if path == "sweep" else 1)  # one per marker
    assert all(record.exc_info is not None for record in fallback)


def _scoring_marks(world: World, seen: list[TaskStatus]) -> Callable[..., object]:
    """Give `silver.clean`'s next attempt scoring marks, noting the task's state when they run.

    Parameters
    ----------
    world
        The world.
    seen
        Gets the task's state, as the database had it, each time the marks run.

    Returns
    -------
    callable
        A stand-in for `tasks._dispatch`.
    """
    dispatch = tasks_module._dispatch
    read = ScoringRead(
        parameter="scores", model="silver.m", version=1, pointer=None, sql=TRAINING_SQL
    )

    def with_marks(*args: object, **kwargs: object) -> object:
        outcome = dispatch(*args, **kwargs)  # ty: ignore[invalid-argument-type]
        current = _task(world, "silver.clean")
        marks = model_drift_phase.ModelMarks(
            task_run_id=current.id,
            principal_id=world.admin.id,
            environment="dev",
            asset="silver.clean",
            scoring=(read,),
        )

        def queue(session: Session) -> None:
            seen.append(_task(world, "silver.clean").status)
            marks(session)

        return None if outcome is None else dataclasses.replace(outcome, drift_marks=queue)

    return with_marks


def test_a_successful_attempt_queues_its_model_profiles_with_its_outcome(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The marks run inside the recording, and its worker profiles what they queued."""
    _queue_and_profile(world, _trained(world, _load(world)))
    seen: list[TaskStatus] = []
    monkeypatch.setattr(tasks_module, "_dispatch", _scoring_marks(world, seen))
    _load(world)
    assert seen == [TaskStatus.RUNNING]
    with world.session() as session:
        marker = session.scalars(select(DriftProfile).where(DriftProfile.subject == SCORING)).one()
        assert (marker.state, marker.task_run_id) == ("failed", _task(world, "silver.clean").id)


def test_a_worker_that_dies_after_the_outcome_leaves_the_marks_to_the_sweep(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The success and its marks are one commit: a crash after it loses no profile."""
    _queue_and_profile(world, _trained(world, _load(world)))
    seen: list[TaskStatus] = []
    monkeypatch.setattr(tasks_module, "_dispatch", _scoring_marks(world, seen))

    def died(*_args: object, **_kwargs: object) -> None:
        raise SystemExit(1)

    monkeypatch.setattr(tasks_module, "profile_own_markers", died)
    with pytest.raises(SystemExit):
        _load(world)
    assert _task(world, "silver.clean").status is TaskStatus.SUCCEEDED
    with world.session() as session:
        marker = session.scalars(select(DriftProfile).where(DriftProfile.subject == SCORING)).one()
        assert marker.state == "due"


def test_a_stopping_worker_queues_no_marks_and_its_retry_does(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The watchdog records a stopping worker's attempt as failed; its retry queues the marks.

    Only Python tasks carry marks, and a Python task has no write run (`TaskRun.query_run_id`):
    the stop never records its attempt a success (`record_attempt`'s `on_committed` needs the
    write run's evidence), so it queues nothing and the retry, which succeeds, queues them.
    """
    _queue_and_profile(world, _trained(world, _load(world)))
    seen: list[TaskStatus] = []
    dispatch = _scoring_marks(world, seen)

    def stopping(*args: object, **kwargs: object) -> object:
        outcome = dispatch(*args, **kwargs)
        ACTIVITY.stopping = True
        return outcome

    monkeypatch.setattr(tasks_module, "_dispatch", stopping)
    world.set_manifest(_entry("silver.clean", "SELECT 1 AS id, 1.0::DOUBLE AS amount"))
    _start(world, Selection(patterns=("silver.clean",)))
    claimed = _claim(world)
    try:
        run_claimed(_engine(world), claimed)
    finally:
        ACTIVITY.stopping = False
    assert seen == []
    assert _task(world, "silver.clean").status is TaskStatus.RUNNING
    with world.session() as session:
        assert (
            session.scalars(select(DriftProfile).where(DriftProfile.subject == SCORING)).all() == []
        )
        # As a Python task: no write run.
        session.execute(
            update(TaskRun).where(TaskRun.id == claimed.task_run_id).values(query_run_id=None)
        )
        session.commit()
    record_memory_failure(
        world.session,
        Limit(4 * 1024**3, "4GB", "x"),
        lambda: 0.5,
        "w1",
        Activity(),
        earlier_tasks=(TaskClaim(claimed.task_run_id, "w1", claimed.claim),),
    )
    assert _task(world, "silver.clean").status is TaskStatus.PENDING
    with world.session() as session:
        assert (
            session.scalars(select(DriftProfile).where(DriftProfile.subject == SCORING)).all() == []
        )
        session.execute(
            update(TaskRun)
            .where(TaskRun.id == claimed.task_run_id)
            .values(next_attempt_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        session.commit()
        scheduler_tick(session, datetime.now(UTC), lambda: 0.5)
    monkeypatch.setattr(tasks_module, "_dispatch", dispatch)
    run_claimed(_engine(world), _claim(world))
    assert seen == [TaskStatus.RUNNING]
    with world.session() as session:
        marker = session.scalars(select(DriftProfile).where(DriftProfile.subject == SCORING)).one()
        assert marker.task_run_id == claimed.task_run_id


_SCORED_AT = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
_PREDICTIONS = (
    "SELECT id, (id % 2) + 1 AS model_version, "
    "CASE WHEN id < 600 THEN TIMESTAMPTZ '2026-12-10 12:00:00+00' "
    "ELSE TIMESTAMPTZ '2026-12-09 12:00:00+00' END AS scored_at, "
    "(id % 3) + 1 AS horizon, (id % 97)::DOUBLE AS q50 FROM (SELECT range AS id FROM range(1000))"
)
"""`silver.preds`: this run's 600 rows of two versions and three horizons, and 400 of an earlier
run, as an append table holds them."""


def _predicted(
    world: World, by: tuple[str, ...], pointers: dict[int, str | None] | None = None
) -> list[MlDriftResult]:
    """Build `silver.preds` and profile the run's predictions of `silver.m` versions 1 and 2.

    Parameters
    ----------
    world
        The world.
    by
        The segment columns of its `drift:`.
    pointers
        The versions the run scored, with their pointers; 1 and 2 when `None`.

    Returns
    -------
    list of MlDriftResult
        The results of the run.
    """
    task = _load(world)
    _trained(world, task, numbers=(1, 2))
    world.set_manifest(_entry("silver.preds", _PREDICTIONS))
    _start(world, Selection(patterns=("silver.preds",)))
    run_claimed(_engine(world), _claim(world))
    scoring = _task(world, "silver.preds")
    assert scoring.status is TaskStatus.SUCCEEDED, scoring.error_message
    with world.session() as session:
        table = session.scalars(select(Table).where(Table.name == "preds")).one()
        storage = StorageResolver(session).for_environment("dev")
        assert table.metadata_location is not None
        snapshot = read_metadata(storage.file_io, table.metadata_location).current_snapshot_id
        assert snapshot is not None
    marks = model_drift_phase.ModelMarks(
        task_run_id=scoring.id,
        principal_id=world.admin.id,
        environment="dev",
        asset="silver.preds",
        predictions=model_drift_phase.PredictionMarks(
            table="silver.preds",
            snapshot_id=snapshot,
            entry_drift=entry_drift(DriftConfig(columns=("q50",), by=by), predictions=True),
            columns={"version": "model_version", "scored_at": "scored_at"},
            scored_at=_SCORED_AT,
            model="silver.m",
            pointers={1: "champion", 2: "challenger"} if pointers is None else pointers,
        ),
    )
    with world.session() as session:
        marks(session)
        session.commit()
        profile_own_markers(session, _engine(world), scoring.id)
        return list(
            session.scalars(select(MlDriftResult).where(MlDriftResult.task_run_id == scoring.id))
        )


def test_only_this_runs_rows_are_profiled(world: World) -> None:
    """Rows of an earlier run in the table are left out; each version and horizon is its own."""
    results = _predicted(world, ("horizon",))
    assert sorted(
        (r.version, r.pointer, (r.segment or {})["horizon"], r.state) for r in results
    ) == [
        (version, pointer, horizon, "no_history")
        for version, pointer in ((1, "champion"), (2, "challenger"))
        for horizon in (1, 2, 3)
    ]
    with world.session() as session:
        stored = session.scalars(
            select(DriftProfile).where(DriftProfile.model_version_id.is_not(None))
        ).all()
        marker = session.scalars(
            select(DriftProfile).where(
                DriftProfile.subject == "predictions", DriftProfile.model_version_id.is_(None)
            )
        ).one()
    rows = sorted(
        (row.segment["horizon"], parse_profile(row.profile).rows)
        for row in stored
        if row.subject == "predictions" and row.segment is not None
    )
    assert rows == [(1, 100), (1, 100), (2, 100), (2, 100), (3, 100), (3, 100)]
    assert (marker.state, marker.read, marker.profile) == ("done", None, None)


def test_too_many_segments_says_so(world: World) -> None:
    """More segments than a profile holds: each scored version says so for each column."""
    results = _predicted(world, ("id",))
    assert sorted((r.version, r.column_name, r.state, r.observed) for r in results) == [
        (version, "q50", "no_metrics", {"reason": "too_many_segments"}) for version in (1, 2)
    ]


def test_a_scored_version_without_a_record_is_left_out(world: World) -> None:
    """A version number the run named but no model record has gets no result."""
    results = _predicted(world, ("id",), pointers={1: "champion", 2: None, 3: None})
    assert sorted({r.version for r in results}) == [1, 2]


def test_a_model_profile_whose_claim_was_taken_over_records_nothing(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A profile that outlived its claim records no result: the sweep that took it does."""
    task = _load(world)
    _queue_and_profile(world, _trained(world, task))
    monkeypatch.setattr(model_drift_phase, "finish_profile", lambda *_a, **_k: False)
    with world.session() as session:
        pins = {"silver.clean": _clean_snapshot(session)}
    assert _scoring(world, task, pins) == []
    assert _scoring(world, task, None) == []
    with world.session() as session:
        (marker,) = session.scalars(
            select(DriftProfile).where(DriftProfile.subject == SCORING).limit(1)
        )
        model_drift_phase.fail_model_marker(
            session, marker, now=datetime.now(UTC), attempt=marker.attempts, reason="error"
        )
        assert session.scalars(select(MlDriftResult)).all() == []


def test_a_prediction_profile_whose_claim_was_taken_over_records_nothing(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A prediction profile that outlived its claim records no result either."""
    monkeypatch.setattr(model_drift_phase, "finish_profile", lambda *_a, **_k: False)
    assert _predicted(world, ("horizon",)) == []


def test_a_principal_gone_reads_nothing(world: World) -> None:
    """A run principal that is gone or deactivated cannot read again."""
    with world.session() as session, pytest.raises(ValueError) as caught:
        model_drift_phase._principal(session, uuid.uuid4())
    assert str(caught.value) == model_drift_phase.NO_PRINCIPAL


def test_a_failed_prediction_profile_says_so_per_version_and_column(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A prediction profile that fails for good says no_metrics for each version scored."""
    monkeypatch.setattr(model_drift_phase, "execute_query", _raise)
    monkeypatch.setattr(drift_phase, "MAX_ATTEMPTS", 1)
    results = _predicted(world, ("horizon",))
    assert sorted((r.version, r.column_name, r.state, r.observed) for r in results) == [
        (version, "q50", "no_metrics", {"reason": "error"}) for version in (1, 2)
    ]


def test_a_prediction_profile_of_a_table_gone_queues_nothing(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    """Without the prediction table, or with a damaged `drift:`, no marker is queued.

    A table gone is logged, as a scoring set's asset gone is.
    """
    task = _load(world)
    for table, drift in (("silver.gone", {"columns": ["q50"]}), ("silver.clean", {"columns": 5})):
        marks = model_drift_phase.ModelMarks(
            task_run_id=task,
            principal_id=world.admin.id,
            environment="dev",
            asset=table,
            predictions=model_drift_phase.PredictionMarks(
                table=table,
                snapshot_id=1,
                entry_drift=drift,
                columns={"version": "model_version", "scored_at": "scored_at"},
                scored_at=_SCORED_AT,
                model="silver.m",
                pointers={1: None},
            ),
        )
        with world.session() as session:
            marks(session)
            assert _profiles(session) == []
    assert [r.getMessage() for r in caplog.records if r.name == model_drift_phase.__name__] == [
        f"The prediction table silver.gone of task run {task} no longer exists; its predictions' "
        "drift is not judged."
    ]
