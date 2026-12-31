"""What the worker spends its time on, for the usage records.

The dequeue loop does one thing at a time: a task, a query, a deploy, or it waits. `UsageMeter`
keeps the stack of what it does and gives every moment to the entry on top. While a Python task
runs, the loop serves queries: a query on top of the task takes its own time, and the task gets
the rest. Starting and ending work is a look at the clock and an addition in memory, never a
statement, so the meter costs neither a query's first row nor a commit anything.

`UsageWriter` stores the totals from a thread of its own, once a minute and at a clean stop. While
the database is away the totals wait in memory, one entry per thing and day. Nothing here can fail
the work it measures: the first error of the meter ends the measuring, and says so once.
"""

from __future__ import annotations

import contextlib
import functools
import logging
import threading
import time
import uuid
from collections.abc import Callable, Generator
from contextlib import AbstractContextManager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from typing import Concatenate, ParamSpec

from sqlalchemy.orm import Session

from lakana_core.db import db_now
from lakana_core.log_events import LogEvent, log_event
from lakana_core.models import QueryRun, UsageKind
from lakana_core.runs import pools
from lakana_core.runs.resources import AttemptResources
from lakana_core.usage.recording import (
    OPEN_DAYS,
    DayTotal,
    Figures,
    Subject,
    Work,
    limited,
    subjects,
    write_totals,
)

logger = logging.getLogger(__name__)

WRITE_SECONDS = 60.0
"""How often the totals are stored; what a killed worker loses at most."""

MAX_WAITING = 10_000
"""The most different things whose names wait to be looked up. More than a worker can claim while
the database is away; anything past it counts without a name."""

GIB = 2**30

MOST_CORES = 1024
MOST_MEMORY = 64 * 1024 * GIB
MOST_BYTES_A_SECOND = 256 * GIB
"""What no machine does more of. A process says itself what it took, and Python code runs in some
of them, so each one's figures count up to this for the time it ran."""

IDLE = Work(UsageKind.IDLE)
"""What the loop does when it does nothing."""

_P = ParamSpec("_P")


@dataclass(eq=False)
class _Entry:
    """One piece of work on the stack.

    Parameters
    ----------
    work
        What it is.
    seconds
        The time it was on top.
    failed
        Whether it ended in a failure.
    """

    work: Work
    seconds: float = 0.0
    failed: bool = False


_ENTRY: ContextVar[_Entry | None] = ContextVar("lakana_usage_entry", default=None)
"""The work of this thread. A thread that works for none (a sweep, say) has none, and what its
processes take is not counted."""


def work_of(query: QueryRun) -> Work:
    """Say what a query run counts as, from the loaded row.

    Parameters
    ----------
    query
        The run.

    Returns
    -------
    Work
        The task that asked for it, a table's maintenance, or interactive work of its
        environment, without the query's id.
    """
    if query.task_run_id is not None:
        return Work(UsageKind.TASK, task_run_id=query.task_run_id)
    if pools.kind_of(query.task_run_id, query.write_mode) == pools.PIPELINE:
        return Work(
            UsageKind.MAINTENANCE, environment_id=query.environment_id, name=query.target_name
        )
    return Work(UsageKind.INTERACTIVE, environment_id=query.environment_id)


def _never_raises(
    method: Callable[Concatenate[UsageMeter, _P], None],
) -> Callable[Concatenate[UsageMeter, _P], None]:
    """Make a method of the meter end the measuring instead of raising.

    Parameters
    ----------
    method
        The method.

    Returns
    -------
    callable
        The method, which logs its first error and gives up.
    """

    @functools.wraps(method)
    def guarded(self: UsageMeter, /, *args: _P.args, **kwargs: _P.kwargs) -> None:
        """Call the method unless the meter gave up.

        Parameters
        ----------
        self
            The meter.
        *args
            Passed on.
        **kwargs
            Passed on.
        """
        try:
            method(self, *args, **kwargs)
        except Exception:
            self.give_up("its time could not be measured")

    return guarded


class UsageMeter:
    """Gives every moment of the dequeue loop to the work it is spent on.

    Parameters
    ----------
    monotonic
        The clock; a test replaces it.
    """

    def __init__(self, monotonic: Callable[[], float] = time.monotonic) -> None:
        self._monotonic = monotonic
        self._lock = threading.Lock()
        self._stack: list[_Entry] = []
        self._since = 0.0
        self._running = False
        self._counted_from = 0.0
        self._measured = 0.0
        self._waiting: dict[Work, Figures] = {}

    @_never_raises
    def start(self) -> None:
        """Begin to measure, idle. Before it, and after `stop`, nothing is counted."""
        with self._lock:
            self._stack = [_Entry(IDLE)]
            self._since = self._counted_from = self._monotonic()
            self._running = True

    @_never_raises
    def stop(self) -> None:
        """Count what is open and measure no more; what was counted can still be taken."""
        with self._lock:
            if self._running:
                self._settle()
                self._measured += self._monotonic() - self._counted_from
                self._running = False

    def give_up(self, why: str) -> None:
        """Stop for good and forget what was not stored; says so once.

        Parameters
        ----------
        why
            What happened, for the log line.
        """
        with self._lock:
            was_running, self._running = self._running, False
            self._waiting = {}
            self._measured = 0.0
        if was_running:
            logger.exception(
                "This worker records no more usage until it is restarted: %s. Its work goes on.",
                why,
                extra=log_event(LogEvent.USAGE_NOT_RECORDED),
            )

    def _settle(self) -> None:
        """Give the time since the last look to the entry on top. The caller holds the lock."""
        now = self._monotonic()
        top = self._stack[-1]
        top.seconds += now - self._since
        self._add(top.work, Figures(worker_seconds=now - self._since))
        self._since = now

    def _add(self, work: Work, figures: Figures) -> None:
        """Add figures to what waits. The caller holds the lock.

        Parameters
        ----------
        work
            What they belong to.
        figures
            The figures.
        """
        if work not in self._waiting and len(self._waiting) >= MAX_WAITING:
            work = Work(work.kind)
        self._waiting[work] = self._waiting.get(work, Figures()).plus(figures)

    @_never_raises
    def _enter(self, entry: _Entry) -> None:
        """Put work on top.

        Parameters
        ----------
        entry
            The work.
        """
        with self._lock:
            if self._running:
                self._settle()
                self._stack.append(entry)

    @_never_raises
    def _leave(self, entry: _Entry) -> None:
        """Take work off, and count it as failed if it ended so.

        Parameters
        ----------
        entry
            The work.
        """
        with self._lock:
            if self._running and entry in self._stack:
                self._settle()
                self._stack.remove(entry)
                if entry.failed:
                    self._add(entry.work, Figures(failed_worker_seconds=entry.seconds))

    @contextlib.contextmanager
    def working(self, work: Work) -> Generator[None, None, None]:
        """Measure a block as one piece of work.

        Parameters
        ----------
        work
            What it is.

        Yields
        ------
        None
            The block; an exception that leaves it counts as a failure and goes on.
        """
        entry = _Entry(work)
        token = _ENTRY.set(entry)
        self._enter(entry)
        try:
            yield
        except BaseException:
            entry.failed = True
            raise
        finally:
            _ENTRY.reset(token)
            self._leave(entry)

    @_never_raises
    def process(self, resources: AttemptResources, seconds: float) -> None:
        """Count what an ended process took for the work of this thread.

        Parameters
        ----------
        resources
            Its figures.
        seconds
            How long it ran.
        """
        entry = _ENTRY.get()
        # The figures of a person's query are not even kept in memory (`recording._values`).
        if entry is None or entry.work.kind is UsageKind.INTERACTIVE:
            return
        seconds = max(seconds, 0.0)
        peak = limited(resources.peak_memory_bytes, MOST_MEMORY)
        with self._lock:
            if self._running:
                self._add(
                    entry.work,
                    Figures(
                        cpu_seconds=limited(resources.cpu_seconds, MOST_CORES * seconds),
                        memory_gib_seconds=None if peak is None else peak / GIB * seconds,
                        bytes_read=limited(resources.bytes_read, MOST_BYTES_A_SECOND * seconds),
                    ),
                )

    def take(self) -> tuple[dict[Work, Figures], float]:
        """Hand over what was counted since the last call.

        Returns
        -------
        tuple
            The figures by work, and the whole time of the loop measured on its own.
        """
        with self._lock:
            if self._running:
                self._settle()
                now = self._monotonic()
                self._measured += now - self._counted_from
                self._counted_from = now
            taken, self._waiting = self._waiting, {}
            measured, self._measured = self._measured, 0.0
        return taken, measured


def failed() -> None:
    """Mark the work of this thread as failed."""
    entry = _ENTRY.get()
    if entry is not None:
        entry.failed = True


def current_entry() -> _Entry | None:
    """Give the work of this thread, to hand to a thread that works for it.

    Returns
    -------
    _Entry or None
        The work, if there is one.
    """
    return _ENTRY.get()


@contextlib.contextmanager
def working_for(entry: _Entry | None) -> Generator[None, None, None]:
    """Count the processes of this thread for another thread's work.

    Parameters
    ----------
    entry
        What `current_entry` gave there.

    Yields
    ------
    None
        The block.
    """
    token = _ENTRY.set(entry)
    try:
        yield
    finally:
        _ENTRY.reset(token)


METER = UsageMeter()
"""The meter of this process. It counts once `UsageWriter` runs."""


class UsageWriter:
    """Stores the meter's totals, from a thread of its own.

    Parameters
    ----------
    session_factory
        Called for a fresh session per write; used as a context manager.
    worker_id
        The worker's id.
    meter
        What is stored.
    monotonic
        Carries the database's clock on while the database is away; a test replaces it.
    """

    def __init__(
        self,
        session_factory: Callable[[], AbstractContextManager[Session]],
        worker_id: str,
        *,
        meter: UsageMeter = METER,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._session_factory = session_factory
        self._worker_id = worker_id
        self._meter = meter
        self._monotonic = monotonic
        self._stop = threading.Event()
        self._clock: tuple[datetime, float] | None = None
        self._unnamed: dict[date, dict[Work, Figures]] = {}
        self._totals: dict[tuple[date, Subject], DayTotal] = {}
        self._changed: set[tuple[date, Subject]] = set()
        self._away = False

    def _today(self) -> date | None:
        """Give the UTC day by the database's clock, carried on since it was last read.

        Returns
        -------
        datetime.date or None
            The day; `None` before the database was reached once.
        """
        if self._clock is None:
            return None
        told, at = self._clock
        return (told + timedelta(seconds=self._monotonic() - at)).date()

    def write_once(self) -> bool:
        """Store the totals that changed since the last time.

        A failed write is logged once per outage and never raised; its totals are stored by the
        next one that succeeds, on the days they belong to.

        Returns
        -------
        bool
            Whether the database took the totals. A row whose environment or repository is being
            removed at this moment may be left for the next time.
        """
        self._collect()
        try:
            with self._session_factory() as session:
                self._clock = (db_now(session), self._monotonic())
                self._collect()
                self._name(session)
                today = self._clock[0].date()
                changed = [self._totals[key] for key in self._changed]
                waiting = write_totals(session, self._worker_id, changed, today=today)
        except Exception as exc:
            if not self._away:
                logger.warning(
                    "The usage of this worker could not be stored (%s); it is kept and tried "
                    "again every %g s.",
                    type(exc).__name__,
                    WRITE_SECONDS,
                    extra=log_event(LogEvent.USAGE_NOT_RECORDED),
                )
            self._away = True
            return False
        if self._away:
            logger.info("The usage of this worker is stored again.")
        self._away = False
        self._changed = {key for key in self._changed if self._totals[key].id in waiting}
        self._totals = {
            key: total
            for key, total in self._totals.items()
            if key[0] >= today or key in self._changed
        }
        return True

    def _collect(self) -> None:
        """Take what the meter counted, for the day it is now. Waits until the day is known."""
        today = self._today()
        if today is None:
            return
        taken, measured = self._meter.take()
        if measured:
            taken[Work(UsageKind.MEASURED)] = Figures(worker_seconds=measured)
        waiting = self._unnamed.setdefault(today, {})
        for work, figures in taken.items():
            key = work if work in waiting or len(waiting) < MAX_WAITING else Work(work.kind)
            waiting[key] = waiting.get(key, Figures()).plus(figures)
        # What can no longer be written goes, so an outage of days does not fill the memory.
        oldest = today - timedelta(days=OPEN_DAYS)
        self._unnamed = {day: kept for day, kept in self._unnamed.items() if day >= oldest}
        self._totals = {key: total for key, total in self._totals.items() if key[0] >= oldest}
        self._changed &= self._totals.keys()

    def _name(self, session: Session) -> None:
        """Look up the names of what waits and add it to the totals of its day.

        Parameters
        ----------
        session
            Database session.
        """
        named = subjects(session, {work for kept in self._unnamed.values() for work in kept})
        for day, kept in self._unnamed.items():
            for work, figures in kept.items():
                key = (day, named[work])
                total = self._totals.get(key) or DayTotal(uuid.uuid4(), *key, Figures())
                self._totals[key] = replace(total, figures=total.figures.plus(figures))
                self._changed.add(key)
        self._unnamed = {}

    def run(self) -> None:
        """Store the totals every `WRITE_SECONDS` until `stop`, and once more then."""
        try:
            while not self._stop.wait(WRITE_SECONDS):
                self.write_once()
            self.write_once()
        except Exception:
            self._meter.give_up("the thread that stores it ended")

    def start(self) -> threading.Thread:
        """Start the meter, and run `run` in a daemon thread.

        Returns
        -------
        threading.Thread
            The started thread.
        """
        self._meter.start()
        thread = threading.Thread(target=self.run, name="lakana-usage", daemon=True)
        thread.start()
        return thread

    def stop(self) -> None:
        """Stop measuring and ask the thread to store the rest and end; join it after."""
        self._meter.stop()
        self._stop.set()
