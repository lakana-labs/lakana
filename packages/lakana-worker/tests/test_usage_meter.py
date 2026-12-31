"""What the worker records of its own time: the meter, the writing thread, and their failures."""

from __future__ import annotations

import logging
import threading
import time
import uuid
from collections.abc import Collection, Generator
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session
from task_run_helpers import World, _engine, _start

from lakana_core.auth import AllowAllAuthorization
from lakana_core.catalog.query_service import QueryService
from lakana_core.models import (
    Environment,
    QueryRun,
    QueryRunStatus,
    Repository,
    TaskRun,
    TaskStatus,
    UsageKind,
    UsageWork,
)
from lakana_core.runs.resources import AttemptResources
from lakana_core.usage import recording
from lakana_core.usage.recording import LARGEST, OPEN_DAYS, DayTotal, Figures, Work
from lakana_core.usage.upkeep import forget_repository
from lakana_worker import usage_meter
from lakana_worker.poller import poll_forever
from lakana_worker.usage_meter import (
    GIB,
    METER,
    UsageMeter,
    UsageWriter,
    current_entry,
    working_for,
)

_NOON = datetime(2026, 12, 28, 12, tzinfo=UTC)
_USED = AttemptResources(peak_memory_bytes=2 * GIB, cpu_seconds=3.0, bytes_read=100)


class _Clock:
    """A monotonic clock, and the database's, that a test moves by hand."""

    def __init__(self) -> None:
        self.now = 50.0
        self.broken = False

    def __call__(self) -> float:
        """Read the monotonic clock.

        Returns
        -------
        float
            The reading.

        Raises
        ------
        OSError
            Once `broken` is set.
        """
        if self.broken:
            raise OSError("no clock")
        return self.now

    def database(self, _session: Session) -> datetime:
        """Read the database's clock, which was noon at the start.

        Parameters
        ----------
        _session
            Not used.

        Returns
        -------
        datetime.datetime
            The time.
        """
        return _NOON + timedelta(seconds=self.now - 50)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    """Provide the clock, also as the database's.

    Parameters
    ----------
    monkeypatch
        Replaces the database's clock.

    Returns
    -------
    _Clock
        The clock.
    """
    clock = _Clock()
    monkeypatch.setattr(usage_meter, "db_now", clock.database)
    return clock


@pytest.fixture
def meter(clock: _Clock) -> UsageMeter:
    """Provide a running meter.

    Parameters
    ----------
    clock
        Its clock.

    Returns
    -------
    UsageMeter
        The meter.
    """
    meter = UsageMeter(clock)
    meter.start()
    return meter


class _Database:
    """The worker's sessions, which a test can take away.

    Parameters
    ----------
    world
        Holds the database.
    """

    def __init__(self, world: World) -> None:
        self._world = world
        self.away = False
        self.lose_answer = False
        self.refuse = False

    @contextmanager
    def __call__(self) -> Generator[Session, None, None]:
        """Open a session.

        Yields
        ------
        Session
            The session.

        Raises
        ------
        OperationalError
            While `away` is set.
        """
        if self.away:
            raise OperationalError("connect", {}, OSError("away"))
        with self._world.session() as session:
            commit = session.commit

            def refused() -> None:
                """Fail instead of committing.

                Raises
                ------
                OperationalError
                    Always.
                """
                raise OperationalError("commit", {}, OSError("refused"))

            def committed_but_unanswered() -> None:
                """Commit, then fail like a connection lost before the answer.

                Raises
                ------
                OperationalError
                    Always.
                """
                commit()
                raise OperationalError("commit", {}, OSError("lost"))

            if self.refuse:
                session.commit = refused  # type: ignore[method-assign]
            if self.lose_answer:
                session.commit = committed_but_unanswered  # type: ignore[method-assign]
            yield session


def _rows(world: World) -> dict[tuple[date, str], UsageWork]:
    """Read the stored rows; two for one thing and day fail the test.

    Parameters
    ----------
    world
        Holds the database.

    Returns
    -------
    dict
        The rows by day and kind.
    """
    with world.session() as session:
        rows = list(session.scalars(select(UsageWork)))
    found = {(row.day, row.kind): row for row in rows}
    assert len(found) == len(rows)
    return found


def _task_work(world: World, asset: str = "silver.clean") -> Work:
    """Start a run and give the work of one of its tasks.

    Parameters
    ----------
    world
        The deployed project.
    asset
        The task's asset.

    Returns
    -------
    Work
        The work.
    """
    _start(world)
    with world.session() as session:
        task = session.scalars(select(TaskRun).where(TaskRun.asset == asset)).one()
        return Work(UsageKind.TASK, task_run_id=task.id)


def test_every_moment_belongs_to_the_work_on_top(meter: UsageMeter, clock: _Clock) -> None:
    """A query served beside a task takes its time from the task, and all adds up to the whole."""
    task = Work(UsageKind.TASK, task_run_id=uuid.uuid4())
    query = Work(UsageKind.INTERACTIVE, environment_id=uuid.uuid4())
    clock.now += 1
    with meter.working(task):
        clock.now += 10
        with meter.working(query):
            clock.now += 3
        clock.now += 5
        usage_meter.failed()
    clock.now += 2

    parts, measured = meter.take()

    assert {work: figures.worker_seconds for work, figures in parts.items()} == {
        usage_meter.IDLE: 3,
        task: 15,
        query: 3,
    }
    assert (parts[task].failed_worker_seconds, parts[query].failed_worker_seconds) == (15, 0)
    assert measured == 21
    assert meter.take() == ({usage_meter.IDLE: Figures(0.0)}, 0)


def test_a_process_counts_for_the_work_that_started_it(meter: UsageMeter) -> None:
    """Peak times duration, also from a task's own thread; nothing for a sweep or a person."""
    task = Work(UsageKind.TASK, task_run_id=uuid.uuid4())
    query = Work(UsageKind.INTERACTIVE, environment_id=uuid.uuid4())

    def in_the_tasks_thread() -> None:
        """End a process for the task."""
        with working_for(entry):
            meter.process(_USED, 4.0)

    with meter.working(task):
        entry = current_entry()
        for body in (in_the_tasks_thread, lambda: meter.process(_USED, 50.0)):
            thread = threading.Thread(target=body)
            thread.start()
            thread.join()
        with meter.working(query):
            meter.process(_USED, 7.0)

    parts, _ = meter.take()
    assert parts[task] == Figures(0.0, 0.0, 3.0, 8.0, 100)
    assert parts[query] == Figures(0.0)


def test_totals_are_stored_by_name_and_once(world: World, meter: UsageMeter, clock: _Clock) -> None:
    """Writes repeat the day's total; one whose answer was lost adds nothing when repeated."""
    database = _Database(world)
    writer = UsageWriter(database, "w1", meter=meter, monotonic=clock)
    task = _task_work(world)
    for lose_answer in (False, True, False):
        database.lose_answer = lose_answer
        with meter.working(task):
            clock.now += 10
            meter.process(_USED, 2.0)
        assert writer.write_once() is not lose_answer

    rows = _rows(world)
    row = rows[_NOON.date(), "task"]
    with world.session() as session:
        repository_id = session.scalars(select(Repository.id)).one()
    assert (row.repository_id, row.name, row.worker_id) == (repository_id, "silver.clean", "w1")
    assert (row.worker_seconds, row.cpu_seconds, row.memory_gib_seconds, row.bytes_read) == (
        30,
        9,
        12,
        300,
    )
    assert rows[_NOON.date(), "measured"].worker_seconds == 30


@pytest.mark.parametrize(
    ("says", "counts"),
    [
        (2**63 - 1, usage_meter.MOST_BYTES_A_SECOND * 2),
        (-1, None),
        (float("nan"), None),
        (float("inf"), usage_meter.MOST_BYTES_A_SECOND * 2),
    ],
)
def test_a_process_counts_at_most_what_a_machine_can_do(
    meter: UsageMeter, says: int, counts: int | None
) -> None:
    """Its figures are its own word, so each has a limit for the two seconds it ran.

    Parameters
    ----------
    meter
        The meter.
    says
        What the process says of itself.
    counts
        The bytes that are counted.
    """
    work = Work(UsageKind.MAINTENANCE)
    with meter.working(work):
        meter.process(AttemptResources(says, says, says), 2.0)
    figures = meter.take()[0][work]
    assert figures.bytes_read == counts
    if counts is None:
        assert (figures.cpu_seconds, figures.memory_gib_seconds) == (None, None)
    else:
        assert figures.cpu_seconds == usage_meter.MOST_CORES * 2
        assert figures.memory_gib_seconds == usage_meter.MOST_MEMORY / GIB * 2


def test_a_days_total_stops_at_the_columns_limit(
    world: World, meter: UsageMeter, clock: _Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two of the largest figures on one worker and day fail neither their row nor another's."""
    monkeypatch.setattr(usage_meter, "MOST_BYTES_A_SECOND", 2**63)
    writer = UsageWriter(_Database(world), "w1", meter=meter, monotonic=clock)
    for _ in range(2):
        with meter.working(Work(UsageKind.MAINTENANCE)):
            for _ in range(2):
                meter.process(AttemptResources(bytes_read=2**63 - 1), 1.0)
            clock.now += 1
        assert writer.write_once()
    rows = _rows(world)
    assert rows[_NOON.date(), "maintenance"].bytes_read == LARGEST
    assert rows[_NOON.date(), "measured"].worker_seconds == 2


def test_an_outage_over_midnight_loses_nothing_and_says_so_once(
    world: World, meter: UsageMeter, clock: _Clock, caplog: pytest.LogCaptureFixture
) -> None:
    """Every minute lands on its own day once the database is back."""
    database = _Database(world)
    writer = UsageWriter(database, "w1", meter=meter, monotonic=clock)
    assert writer.write_once()
    database.away = True
    with caplog.at_level(logging.INFO, logger=usage_meter.__name__):
        for _ in range(4):
            clock.now += 6 * 3600
            assert not writer.write_once()
        database.away = False
        assert writer.write_once()

    today = _NOON.date()
    rows = _rows(world)
    assert rows[today, "idle"].worker_seconds == 6 * 3600
    assert rows[today + timedelta(days=1), "idle"].worker_seconds == 18 * 3600
    assert [getattr(record, "event", None) for record in caplog.records] == [
        "usage_not_recorded",
        None,
    ]


def test_what_a_sweep_may_have_folded_is_not_written_again(
    world: World, meter: UsageMeter, clock: _Clock
) -> None:
    """After an outage of days the oldest day is given up, so that nothing counts twice."""
    database = _Database(world)
    writer = UsageWriter(database, "w1", meter=meter, monotonic=clock)
    assert writer.write_once()
    database.away = True
    for _ in range(OPEN_DAYS + 2):
        clock.now += 24 * 3600
        writer.write_once()
    database.away = False
    assert writer.write_once()

    last = _NOON.date() + timedelta(days=OPEN_DAYS + 2)
    days = {day for day, kind in _rows(world) if kind == "idle"}
    assert days - {_NOON.date()} == {last - timedelta(days=n) for n in range(OPEN_DAYS + 1)}


def test_a_day_that_waits_for_names_keeps_a_bounded_number(
    world: World, meter: UsageMeter, clock: _Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Past the bound, work counts without its name instead of filling the memory."""
    monkeypatch.setattr(usage_meter, "MAX_WAITING", 2)
    for _ in range(5):
        with meter.working(Work(UsageKind.TASK, task_run_id=uuid.uuid4())):
            clock.now += 1
    parts, _measured = meter.take()
    assert len(parts) == 3
    assert parts[Work(UsageKind.TASK)].worker_seconds == 4


def test_work_of_a_removed_environment_is_kept_without_a_name(
    world: World, meter: UsageMeter, clock: _Clock
) -> None:
    """The environment went between the work and the write; the time still counts."""
    gone = Work(UsageKind.DEPLOY, environment_id=uuid.uuid4(), repository_id=uuid.uuid4())
    with meter.working(gone):
        clock.now += 5
    assert UsageWriter(_Database(world), "w1", meter=meter, monotonic=clock).write_once()
    row = _rows(world)[_NOON.date(), "deploy"]
    assert (row.worker_seconds, row.environment_id, row.repository_id) == (5, None, None)


def test_a_repository_deleted_between_two_tries_is_not_named(
    world: World, meter: UsageMeter, clock: _Clock
) -> None:
    """The write that is repeated keeps the time and drops the name, also for one built again."""
    database = _Database(world)
    writer = UsageWriter(database, "w1", meter=meter, monotonic=clock)
    with meter.working(_task_work(world)):
        clock.now += 5
    database.refuse = True
    assert not writer.write_once()
    database.refuse = False
    with world.session() as session:
        repository = session.scalars(select(Repository)).one()
        again = Repository(id=uuid.uuid4(), name=repository.name, kind=repository.kind)
        again.url = repository.url
        forget_repository(session, repository.id)
        session.execute(delete(Repository))
        session.add(again)
        session.commit()
    assert writer.write_once()
    row = _rows(world)[_NOON.date(), "task"]
    assert (row.worker_seconds, row.repository_id, row.name) == (5, None, None)
    assert row.environment_id is not None


def test_work_of_a_locked_environment_waits_and_keeps_its_day(
    world: World, meter: UsageMeter, clock: _Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rest is stored; the row left out is stored by the next write, though it is tomorrow."""
    writer = UsageWriter(_Database(world), "w1", meter=meter, monotonic=clock)
    with world.session() as session:
        environment_id = session.scalars(select(Environment.id)).one()
    assert writer.write_once()
    clock.now += 12 * 3600 - 5
    with meter.working(Work(UsageKind.DEPLOY, environment_id=environment_id)):
        clock.now += 4
    with monkeypatch.context() as patch:
        patch.setattr(recording, "hold_parents", lambda *_args: (set(), {environment_id}))
        assert writer.write_once()
    today = _NOON.date()
    assert {key for key in _rows(world) if key[1] != "measured"} == {(today, "idle")}
    clock.now += 60
    assert writer.write_once()
    rows = _rows(world)
    assert rows[today, "deploy"].worker_seconds == 4
    assert (today + timedelta(days=1), "deploy") not in rows


def test_a_name_cleared_since_stays_cleared(world: World, meter: UsageMeter, clock: _Clock) -> None:
    """A later write of the same day changes figures only, never brings a removed name back."""
    writer = UsageWriter(_Database(world), "w1", meter=meter, monotonic=clock)
    with world.session() as session:
        environment_id = session.scalars(select(Environment.id)).one()
    work = Work(UsageKind.MAINTENANCE, environment_id=environment_id, name="silver.clean")
    for _ in range(2):
        with meter.working(work):
            clock.now += 5
        assert writer.write_once()
        with world.session() as session:
            session.execute(update(UsageWork).values(environment_id=None, name=None))
            session.commit()
    row = _rows(world)[_NOON.date(), "maintenance"]
    assert (row.worker_seconds, row.environment_id, row.name) == (10, None, None)


def test_a_broken_meter_never_fails_the_work(
    meter: UsageMeter, clock: _Clock, caplog: pytest.LogCaptureFixture
) -> None:
    """The work goes on, one line says that nothing is recorded any more."""
    done = []
    clock.broken = True
    for step in range(3):
        with meter.working(Work(UsageKind.TASK, task_run_id=uuid.uuid4())):
            meter.process(_USED, 1.0)
            done.append(step)
    meter.stop()
    assert done == [0, 1, 2]
    assert [getattr(record, "event", None) for record in caplog.records] == ["usage_not_recorded"]
    assert meter.take() == ({}, 0)


def test_the_works_own_error_passes_through(meter: UsageMeter, clock: _Clock) -> None:
    """The meter counts the work as failed and changes nothing about its error.

    Raises
    ------
    KeyError
        Inside the block, by the test itself.
    """
    work = Work(UsageKind.MAINTENANCE)
    with pytest.raises(KeyError, match="own"), meter.working(work):
        clock.now += 2
        raise KeyError("own")
    parts, _ = meter.take()
    assert parts[work].failed_worker_seconds == 2


def test_the_worker_goes_on_when_the_writing_thread_dies(
    world: World, meter: UsageMeter, clock: _Clock, caplog: pytest.LogCaptureFixture
) -> None:
    """The meter stops and keeps nothing, so its memory does not grow for nobody."""
    writer = UsageWriter(_Database(world), "w1", meter=meter, monotonic=clock)
    writer.stop()
    meter.start()
    clock.broken = True
    writer._clock = (_NOON, 50.0)
    writer.run()
    clock.broken = False
    with meter.working(Work(UsageKind.MAINTENANCE)):
        clock.now += 2
    assert meter.take() == ({}, 0)
    assert [getattr(record, "event", None) for record in caplog.records] == ["usage_not_recorded"]


def test_a_clean_stop_stores_the_last_seconds(
    world: World, meter: UsageMeter, clock: _Clock
) -> None:
    """What was measured since the last write is written before the thread ends."""
    writer = UsageWriter(_Database(world), "w1", meter=meter, monotonic=clock)
    thread = writer.start()
    clock.now += 7
    writer.stop()
    thread.join(10)
    assert not thread.is_alive()
    assert _rows(world)[_NOON.date(), "idle"].worker_seconds == 7


def test_a_stop_during_a_write_loses_nothing(
    world: World, meter: UsageMeter, clock: _Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The write that runs ends first, then what was measured meanwhile is stored too."""
    writing, go_on = threading.Event(), threading.Event()

    def slow(
        session: Session, worker_id: str, totals: Collection[DayTotal], *, today: date
    ) -> set[uuid.UUID]:
        """Write once the test lets it.

        Parameters
        ----------
        session
            Passed on.
        worker_id
            Passed on.
        totals
            Passed on.
        today
            Passed on.

        Returns
        -------
        set
            What the real one gives.
        """
        writing.set()
        assert go_on.wait(10)
        return recording.write_totals(session, worker_id, totals, today=today)

    monkeypatch.setattr(usage_meter, "write_totals", slow)
    monkeypatch.setattr(usage_meter, "WRITE_SECONDS", 0.001)
    writer = UsageWriter(_Database(world), "w1", meter=meter, monotonic=clock)
    thread = writer.start()
    assert writing.wait(10)
    clock.now += 7
    writer.stop()
    go_on.set()
    thread.join(10)
    assert not thread.is_alive()
    assert _rows(world)[_NOON.date(), "idle"].worker_seconds == 7


def test_the_work_of_a_worker_adds_up(world: World) -> None:
    """The kinds together are the whole time of the loop, within 1 % or 0.1 s.

    The whole time is the meter's own second measurement and this test's clock around the loop.
    Real query processes run; the queries' stored times bound the interactive part from below.
    """
    _start(world)
    started: list[bool] = []
    with world.session() as session:
        queries = QueryService(session, AllowAllAuthorization())
        asked = [
            queries.submit_query(world.admin, "dev", sql).id
            for sql in ("SELECT sum(range) FROM range(1000)", "SELECT * FROM no.such")
        ]
    drain = threading.Event()

    def once_idle() -> None:
        """Ask for a table's maintenance once its task is done, then end the loop."""
        with world.session() as session:
            waiting = session.scalar(
                select(func.count(QueryRun.id)).where(QueryRun.status == QueryRunStatus.QUEUED)
            )
            task = session.scalars(select(TaskRun).where(TaskRun.asset == "silver.clean")).one()
            if task.status is not TaskStatus.SUCCEEDED or waiting:
                return
            if started:
                drain.set()
                return
            started.append(True)
            QueryService(session, AllowAllAuthorization()).submit_maintenance(
                world.admin, "dev", "silver.clean"
            )

    writer = UsageWriter(world.session, "w1")
    before = time.perf_counter()
    METER.start()
    try:
        poll_forever(
            world.session,
            lambda _s: AllowAllAuthorization(),
            engine=_engine(world),
            drain=drain,
            poll_interval_seconds=0.01,
            maintenance=once_idle,
            worker_id="w1",
        )
    finally:
        METER.stop()
    whole = time.perf_counter() - before
    assert writer.write_once()

    rows = {kind: row for (_, kind), row in _rows(world).items()}
    measured = rows.pop("measured").worker_seconds
    assert set(rows) == {"task", "interactive", "maintenance", "idle"}
    tolerance = max(0.01 * whole, 0.1)
    assert sum(row.worker_seconds for row in rows.values()) == pytest.approx(
        measured, abs=tolerance
    )
    assert measured == pytest.approx(whole, abs=tolerance)

    with world.session() as session:
        runs = [session.get_one(QueryRun, run_id) for run_id in asked]
        ran = sum(
            (run.finished_at - run.started_at).total_seconds()
            for run in runs
            if run.finished_at is not None and run.started_at is not None
        )
    interactive = rows["interactive"]
    assert ran <= interactive.worker_seconds
    assert 0 < interactive.failed_worker_seconds < interactive.worker_seconds
    assert (interactive.cpu_seconds, interactive.memory_gib_seconds) == (None, None)
    assert (interactive.bytes_read, interactive.name) == (None, None)
    task = rows["task"]
    assert task.cpu_seconds and task.memory_gib_seconds
    assert (task.name, task.failed_worker_seconds) == ("silver.clean", 0)
    assert rows["maintenance"].name == "silver.clean"
