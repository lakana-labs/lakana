"""A worker whose own memory is the cause hands its work back and restarts (#84)."""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session
from task_run_helpers import World, _claim, _start, _task

from lakana_core.auth import AllowAllAuthorization
from lakana_core.models import (
    AttemptOutcome,
    Environment,
    QueryOrigin,
    QueryRun,
    QueryRunStatus,
    TaskAttempt,
    TaskRun,
    TaskStatus,
    WriteMode,
)
from lakana_worker import memory, own_memory
from lakana_worker.activity import Activity, TaskClaim
from lakana_worker.memory import Limit, MemoryWatchdog, record_memory_failure
from lakana_worker.pipeline import run_one

MB = 1024 * 1024
LIMIT = Limit(4096 * MB, "4GB", "the default")


@pytest.fixture(autouse=True)
def notes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Keep the file of restart times out of the shared temp directory.

    Parameters
    ----------
    tmp_path
        The worker's temp directory in this test.
    monkeypatch
        Sets it.

    Returns
    -------
    Path
        The file.
    """
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    return own_memory._notes_file()


@pytest.mark.parametrize(
    ("own", "consumers", "others", "restarts"),
    [
        (3800, [200], 0, True),
        (3800, [], 0, True),
        (1500, [2600], 0, False),
        (300, [100, 110], 0, False),
        (1000, [600, 600, 600], 0, True),
        (1500, [100], 2500, False),
    ],
    ids=[
        "a small query beside a large worker",
        "nothing beside it",
        "a large query beside a grown worker",
        "small ones beside an ordinary worker",
        "grown more than any of three",
        "an environment build is the largest",
    ],
)
def test_the_worker_restarts_when_that_frees_the_most(
    own: int, consumers: list[int], others: int, restarts: bool
) -> None:
    assert (
        own_memory.restart_frees_most(
            own * MB, 200 * MB, [size * MB for size in consumers], others * MB
        )
        is restarts
    )


class _Killable:
    """Stands in for a query process or a task process."""

    def __init__(self, pid: int) -> None:
        self.pid = pid
        self.asset, self.task_run_id = "sales.daily", uuid.uuid4()
        self.ended = False

    def kill_for_memory(self, detail: str) -> bool:
        """End it.

        Parameters
        ----------
        detail
            The message its user reads.

        Returns
        -------
        bool
            `True`.
        """
        self.ended = True
        return True


@pytest.mark.parametrize(("own", "query"), [(3900, 250), (900, 3300)])
def test_the_watchdog_spares_the_small_query_beside_a_large_worker(
    monkeypatch: pytest.MonkeyPatch, own: int, query: int
) -> None:
    """The installed watchdog, from its measurement to the stop, with scripted sizes."""
    child = _Killable(10)
    monkeypatch.setattr(memory.REGISTRY, "children", lambda: [child])
    sizes = {"own": 200 * MB}
    monkeypatch.setattr(memory, "_resident", lambda *_args: sizes["own"])
    monkeypatch.setattr(memory, "resident_bytes", lambda pid=None: 0 if child.ended else query * MB)
    monkeypatch.setattr(
        memory,
        "tools",
        lambda *_: (lambda: sizes["own"] + (0 if child.ended else query * MB), lambda: None),
    )
    monkeypatch.setattr(
        memory.own_memory_is_the_cause,
        "__kwdefaults__",
        {
            **(memory.own_memory_is_the_cause.__kwdefaults__ or {}),
            "resident": lambda pid: 0 if child.ended else query * MB,
        },
    )
    monkeypatch.setattr(
        memory.stop_largest_consumer,
        "__kwdefaults__",
        {
            **(memory.stop_largest_consumer.__kwdefaults__ or {}),
            "resident": lambda pid: 0 if child.ended else query * MB,
        },
    )
    stops: list[int | None] = []
    monkeypatch.setattr(memory, "stop_worker", lambda *_a, own, **_k: stops.append(own))
    monkeypatch.setattr(MemoryWatchdog, "start", lambda self: None)
    dog = memory.start_watchdog("4GB", lambda: Session(), lambda: 0.5, "w1", "linux")
    assert dog is not None
    sizes["own"] = own * MB
    assert dog.check_once()
    if own > query:
        assert (child.ended, stops) == (False, [own * MB])
        assert len(own_memory._recent(own_memory.time.time())) == 1
    else:
        assert (child.ended, stops) == (True, [])


def test_a_small_worker_that_stops_again_and_again_comes_to_wait(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Its own memory is within the ordinary, so only the number of its stops tells."""
    monkeypatch.setattr(memory, "read_cgroup_limit", lambda: 400 * MB)
    sizes = {"own": 249 * MB}
    monkeypatch.setattr(memory, "_own_bytes", lambda: sizes["own"])
    monkeypatch.setattr(memory, "tools", lambda *_: (lambda: sizes["own"], lambda: None))
    monkeypatch.setattr(memory, "stop_worker", lambda *_a, **_k: None)
    monkeypatch.setattr(MemoryWatchdog, "start", lambda self: None)
    for _restart in range(own_memory.FREE_RESTARTS):
        assert own_memory.wait_before_work("360 MB", "the setting") == 0
        sizes["own"] = 249 * MB
        dog = memory.start_watchdog(None, lambda: Session(), lambda: 0.5, "w1", "linux")
        assert dog is not None
        sizes["own"] = 362 * MB
        assert dog.check_once()
    assert own_memory.wait_before_work("360 MB", "the setting") == 30


@pytest.mark.parametrize("case", ["another person's query", "a thread of the worker"])
def test_a_python_task_is_retried_when_others_filled_the_worker(
    world: World, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """The installed watchdog over scripted sizes: the task's own process keeps its 300 MB."""
    sizes = {"own": 250 * MB}
    monkeypatch.setattr(memory, "_own_bytes", lambda: sizes["own"])
    monkeypatch.setattr(memory, "resident_bytes", lambda pid: 300 * MB)
    monkeypatch.setattr(memory, "tools", lambda *_: (lambda: sizes["own"] + 300 * MB, lambda: None))
    choice = memory.own_memory_is_the_cause
    scripted = {"own_bytes": lambda: sizes["own"], "resident": lambda pid: 300 * MB}
    monkeypatch.setattr(choice, "__kwdefaults__", {**(choice.__kwdefaults__ or {}), **scripted})
    monkeypatch.setattr(memory, "stop_worker", lambda *_a, record, **_k: record())
    monkeypatch.setattr(MemoryWatchdog, "start", lambda self: None)
    _start(world)
    claimed = _claim(world)
    child = _Killable(10)
    child.task_run_id = claimed.task_run_id
    dog = memory.start_watchdog("4GB", world.session, lambda: 0.5, "w1", "linux")
    assert dog is not None
    with (
        monkeypatch.context() as running,
        memory.ACTIVITY.task(TaskClaim(claimed.task_run_id, "w1", claimed.claim)),
    ):
        running.setattr(memory.TASKS, "running", lambda: [child])
        assert not dog.check_once()
        if case == "another person's query":
            with memory.ACTIVITY.query(uuid.uuid4()):
                sizes["own"] = 3700 * MB
                assert not dog.check_once()
        sizes["own"] = 4000 * MB
        assert dog.check_once()
    task = _task(world, claimed.asset)
    assert not child.ended
    assert (task.status, task.attempt) == (TaskStatus.PENDING, 1)
    with world.session() as session:
        (attempt,) = session.scalars(select(TaskAttempt)).all()
    assert attempt.error_message is not None
    assert "The task's own process used 300 MB." in attempt.error_message


@pytest.mark.parametrize(
    ("beside", "status"),
    [
        ("nothing", TaskStatus.FAILED),
        ("its own query", TaskStatus.FAILED),
        ("another query, which ended", TaskStatus.PENDING),
        ("a query that began before it", TaskStatus.PENDING),
        ("a process of its own", TaskStatus.PENDING),
    ],
)
def test_only_a_task_that_worked_alone_inside_the_worker_fails_for_good(
    world: World, beside: str, status: TaskStatus
) -> None:
    _start(world)
    claimed = _claim(world)
    claim = TaskClaim(claimed.task_run_id, "w1", claimed.claim)
    activity = Activity()
    earlier = activity.query(_query(world))
    if beside == "a query that began before it":
        earlier.__enter__()
    with activity.task(claim):
        if beside == "a query that began before it":
            earlier.__exit__(None, None, None)
        if beside == "its own query":
            with activity.query(_query(world, task_run_id=claimed.task_run_id)):
                pass
        if beside == "another query, which ended":
            with activity.query(_query(world)):
                pass
        if beside == "a process of its own":
            activity.runs_apart(claim)
        _stop(world, activity)
    task = _task(world, claimed.asset)
    assert (task.status, task.attempt) == (status, 1)


def _stop(world: World, activity: Activity) -> None:
    """Record a stop for the worker's own memory.

    Parameters
    ----------
    world
        The world.
    activity
        What is in flight.
    """
    record_memory_failure(world.session, LIMIT, lambda: 0.0, "w1", activity, own=True)


def _query(world: World, **fields: object) -> uuid.UUID:
    """Add a query run this worker is running.

    Parameters
    ----------
    world
        The world.
    fields
        Columns to set.

    Returns
    -------
    uuid.UUID
        Its id.
    """
    values: dict[str, object] = {
        "origin": QueryOrigin.WRITTEN,
        "sql_text": "SELECT 1 AS x",
        "status": QueryRunStatus.RUNNING,
        "worker_id": "w1",
        "principal_id": world.admin.id,
        **fields,
    }
    with world.session() as session:
        run = QueryRun(
            id=uuid.uuid4(),
            environment_id=session.scalars(select(Environment)).one().id,
            **values,
        )
        session.add(run)
        session.commit()
        return run.id


def _stored(world: World, run_id: uuid.UUID) -> QueryRun:
    """Read a query run.

    Parameters
    ----------
    world
        The world.
    run_id
        The run.

    Returns
    -------
    QueryRun
        The run, detached.
    """
    with world.session() as session:
        return session.get_one(QueryRun, run_id)


def test_a_task_beside_other_work_is_handed_back_a_bounded_number_of_times(world: World) -> None:
    """It may be innocent, so its attempts do not count at first; then they do."""
    _start(world)
    waits = []
    for round_ in range(own_memory.MAX_HAND_BACKS + 1):
        claimed = _claim(world)
        activity = Activity()
        with (
            activity.task(TaskClaim(claimed.task_run_id, "w1", claimed.claim)),
            activity.query(_query(world)),
        ):
            _stop(world, activity)
        task = _task(world, claimed.asset)
        with world.session() as session:
            attempts = session.scalars(select(TaskAttempt)).all()
            outcomes = [attempt.outcome for attempt in attempts]
            if round_ < own_memory.MAX_HAND_BACKS:
                assert (task.status, task.attempt) == (TaskStatus.PENDING, 0)
                assert outcomes == [AttemptOutcome.RELEASED] * (round_ + 1)
                ended = max(a.finished_at for a in attempts if a.finished_at is not None)
                assert task.next_attempt_at is not None
                waits.append((task.next_attempt_at - ended).total_seconds())
                session.execute(
                    update(TaskRun)
                    .where(TaskRun.id == claimed.task_run_id)
                    .values(status=TaskStatus.READY)
                )
                session.commit()
            else:
                assert task.attempt == 1
                assert outcomes.count(AttemptOutcome.FAILED) == 1
    assert waits == [10]


@pytest.mark.parametrize("grown_before", [False, True])
def test_a_task_that_was_the_only_work_counts_from_the_first_stop(
    world: World, grown_before: bool
) -> None:
    """It filled the worker and would again, unless the worker had grown before it began."""
    _start(world)
    claimed = _claim(world)
    activity = Activity()
    with activity.task(TaskClaim(claimed.task_run_id, "w1", claimed.claim)):
        record_memory_failure(
            world.session,
            LIMIT,
            lambda: 0.5,
            "w1",
            activity,
            own=True,
            grown_before=grown_before,
        )
    task = _task(world, claimed.asset)
    assert task.attempt == 1
    assert task.status is (TaskStatus.PENDING if grown_before else TaskStatus.FAILED)
    with world.session() as session:
        (attempt,) = session.scalars(select(TaskAttempt)).all()
        assert attempt.outcome is AttemptOutcome.FAILED
        if grown_before:
            assert task.next_attempt_at is not None
            assert attempt.finished_at is not None
            waited = (task.next_attempt_at - attempt.finished_at).total_seconds()
            assert waited == task.retry_delay_seconds > 0


@pytest.mark.parametrize(
    ("idle", "blameless"), [(3000, True), (250, False)], ids=["grown before", "grown by the task"]
)
def test_the_watchdog_tells_a_task_that_fills_the_worker_from_one_that_meets_it_full(
    monkeypatch: pytest.MonkeyPatch, idle: int, blameless: bool
) -> None:
    sizes = {"own": 200 * MB}
    monkeypatch.setattr(memory, "_own_bytes", lambda: sizes["own"])
    monkeypatch.setattr(memory, "tools", lambda *_: (lambda: sizes["own"], lambda: None))
    said: list[bool] = []
    monkeypatch.setattr(
        memory, "record_memory_failure", lambda *_a, grown_before, **_k: said.append(grown_before)
    )
    monkeypatch.setattr(memory, "stop_worker", lambda *_a, record, **_k: record())
    monkeypatch.setattr(MemoryWatchdog, "start", lambda self: None)
    dog = memory.start_watchdog("4GB", lambda: Session(), lambda: 0.5, "w1", "linux")
    assert dog is not None
    sizes["own"] = idle * MB
    assert not dog.check_once()
    with memory.ACTIVITY.task(TaskClaim(uuid.uuid4(), "w1", 1)):
        sizes["own"] = 3500 * MB
        assert not dog.check_once()
        sizes["own"] = 4200 * MB
        assert dog.check_once()
    assert said == [blameless]


def test_a_query_that_only_reads_starts_again_once_and_ends_clean(world: World) -> None:
    run_id = _query(world)
    activity = Activity()
    with activity.query(run_id):
        _stop(world, activity)
        waiting = _stored(world, run_id)
        assert (waiting.status, waiting.worker_id) == (QueryRunStatus.QUEUED, None)
        assert waiting.error_message == own_memory.handed_back_query_message("4GB")
        with world.session() as session:
            assert run_one(session, run_id, AllowAllAuthorization(), worker_id="w1") is None
        done = _stored(world, run_id)
        assert (done.status, done.error_message) == (QueryRunStatus.SUCCEEDED, None)
        with world.session() as session:
            session.execute(
                update(QueryRun).values(
                    status=QueryRunStatus.RUNNING, error_message=waiting.error_message
                )
            )
            session.commit()
        _stop(world, activity)
    again = _stored(world, run_id)
    assert (again.status, again.error_cause) == (QueryRunStatus.FAILED, "out_of_memory")
    assert again.error_message is not None
    assert "LAKANA_WORKER__MEMORY_LIMIT" in again.error_message


@pytest.mark.parametrize(
    ("fields", "status"),
    [
        ({"write_mode": WriteMode.APPEND}, QueryRunStatus.FAILED),
        ({"write_mode": WriteMode.APPEND, "rows_written": 3}, QueryRunStatus.SUCCEEDED),
        ({"write_mode": WriteMode.MAINTAIN}, QueryRunStatus.FAILED),
        ({"cancel_requested": True}, QueryRunStatus.FAILED),
        ({"worker_id": "another"}, QueryRunStatus.RUNNING),
    ],
)
def test_nothing_that_may_have_written_runs_twice(
    world: World, fields: dict[str, object], status: QueryRunStatus
) -> None:
    run_id = _query(world, **fields)
    activity = Activity()
    with activity.query(run_id):
        _stop(world, activity)
    assert _stored(world, run_id).status is status


def test_a_worker_over_its_limit_before_any_work_does_not_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """It would restart for ever; the container's own back-off slows a worker that refuses."""
    monkeypatch.setattr(memory, "_own_bytes", lambda: 1100 * MB)
    monkeypatch.setattr(memory, "tools", lambda *_: (lambda: 0, lambda: None))
    with pytest.raises(SystemExit, match="LAKANA_WORKER__MEMORY_LIMIT"):
        memory.start_watchdog("1GB", lambda: Session(), lambda: 0.5, "w1", "linux")


def test_a_worker_that_keeps_restarting_waits_longer_each_time(
    caplog: pytest.LogCaptureFixture,
) -> None:
    waits = []
    for minute in range(8):
        waits.append(own_memory.wait_before_work("4GB", "the setting", now=1000.0 + minute))
        own_memory.note_restart(now=1000.0 + minute)
    assert waits == [0, 0, 0, 30, 60, 120, 240, 300]
    assert "Raise the limit (the setting)" in caplog.text
    assert own_memory.wait_before_work("4GB", "x", now=1000.0 + own_memory.WINDOW_SECONDS + 8) == 0


@pytest.mark.parametrize("content", ["", "{", '{"a": 1}', "[null]", '["x"]'])
def test_an_unreadable_note_never_keeps_a_worker_waiting(notes: Path, content: str) -> None:
    notes.write_text(content)
    assert own_memory.wait_before_work("4GB", "x", now=5.0) == 0


def test_a_link_in_place_of_the_note_is_not_followed(notes: Path, tmp_path: Path) -> None:
    target = tmp_path / "precious"
    target.write_text("kept")
    notes.symlink_to(target)
    own_memory.note_restart(now=1.0)
    assert target.read_text() == "kept"
