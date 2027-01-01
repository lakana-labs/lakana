"""One query process started ahead of time, so that the next query need not wait for its start.

A query process spends its first tenth of a second on starting Python and loading DuckDB and
Arrow, before it knows its query. `ReadyProcess` keeps one that has done this and waits in its read
of standard input, as every query process does. It knows nothing yet: no query, person, table,
limit or address, and no credential. `QueryChild` takes it, sends it one request and closes its
input; it runs that one statement and ends. **No process ever serves two queries.**

**One thread starts them all.** Linux ends a query process when the *thread* that started it ends
(`query_child.die_with_parent`), and queries also run in threads of Python tasks, which end. So the
holder has a thread of its own, which stays until every process it started has been reaped.

**A query never fails because of it.** `take` answers `None` when there is none to use, and the
query starts its own process, as it does with `LAKANA_WORKER__READY_QUERY_PROCESS=false`. After a
ready process that ended by itself, or could not be started, no new one is started until a query
has succeeded, so a broken machine does not start processes in a circle.

**The memory watchdog only signals.** Its thread kills the waiting process and waits for a bounded
time; the holder's thread reaps it and removes its directory, however long the kernel or the disk
takes. While a process is being started the kernel shows the worker's memory a second time for some
milliseconds, so a measurement that a start may have touched never costs a query its process:
`end_for_memory` waits for that start, ends what it made and has the watchdog measure again.
"""

from __future__ import annotations

import logging
import os
import signal
import subprocess  # nosec B404 -- the caller's fixed argv, started by the function it hands over
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from lakana_worker.processes import remove_private_tree, signal_group

logger = logging.getLogger(__name__)

_START_SECONDS = 1.0
"""How long a query waits for a start that is under way (a fork, not the loading after it)."""
_END_SECONDS = 2.0
"""How long the memory watchdog or `close` waits for a killed process to be gone."""
_REAP_SECONDS = 0.5
"""How often the thread of a closed holder looks whether the processes it started are gone."""


@dataclass(frozen=True)
class Started:
    """A process that waits for a request, and its private directory.

    Parameters
    ----------
    process
        The process, with its three pipes; it leads its own process group.
    directory
        Its private directory: its working directory, with ``home`` and ``tmp`` in it.
    """

    process: subprocess.Popen[bytes]
    directory: str

    def exited(self) -> bool:
        """Say whether the process has ended, without reaping it.

        Returns
        -------
        bool
            Whether it has.
        """
        options = os.WEXITED | os.WNOHANG | os.WNOWAIT
        return os.waitid(os.P_PID, self.process.pid, options) is not None

    def kill(self) -> None:
        """Kill the process group; does not wait."""
        signal_group(self.process, signal.SIGKILL)

    def reap(self) -> None:
        """Wait for the killed process and close its pipes."""
        self.process.wait()
        for pipe in (self.process.stdin, self.process.stdout, self.process.stderr):
            if pipe is not None:
                pipe.close()

    def remove(self) -> None:
        """Remove its directory."""
        remove_private_tree(Path(self.directory))


class ReadyProcess:
    """The one query process that waits, and the thread that starts it.

    Parameters
    ----------
    start
        Starts a process; called on the holder's own thread.
    """

    def __init__(self, start: Callable[[], Started]) -> None:
        self._start = start
        self._changed = threading.Condition()
        self._waiting: Started | None = None
        self._wanted = True
        self._starting = False
        self._start_seen = False
        self._ended: list[Started] = []
        self._closed = False
        self._broken = False
        self._warned = False
        self._held: int | None = None
        self._handed: list[subprocess.Popen[bytes]] = []
        self._thread = threading.Thread(target=self._run, name="ready-query-process", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        """Clean up what was ended and start a process whenever one is wanted.

        After `close`, wait for those handed out: they end with this thread.
        """
        while True:
            with self._changed:
                self._changed.wait_for(lambda: self._ended or self._wanted or self._closed)
                ended = self._ended[0] if self._ended else None
                if ended is None:
                    if self._closed:
                        break
                    self._wanted, self._starting, self._start_seen = False, True, True
            if ended is None:
                self._start_one()
            else:
                self._clean_up(ended)
        with self._changed:
            while any(process.returncode is None for process in self._handed):
                self._changed.wait(_REAP_SECONDS)

    def _start_one(self) -> None:
        """Start a process and offer it, or end it if nobody may have it any more."""
        started = failure = None
        try:
            started = self._start()
        except Exception as exc:  # whatever it is: this thread must go on
            failure = exc
        with self._changed:
            self._starting = False
            if started is None:
                self._broken = True
            elif self._closed or self._held is not None:
                self._end(started)
            else:
                self._waiting = started
            self._changed.notify_all()
        if failure is not None and not self._warned:
            self._warned = True
            logger.warning(
                "No query process could be started ahead of time (%s); each query starts its own.",
                failure,
            )

    def _end(self, started: Started) -> None:
        """Kill a process and leave the rest to the holder's thread; the lock is held.

        Parameters
        ----------
        started
            The process, which nobody else owns.
        """
        started.kill()
        self._ended.append(started)
        self._changed.notify_all()

    def _clean_up(self, ended: Started) -> None:
        """Reap a killed process and remove its directory, on the holder's thread.

        Parameters
        ----------
        ended
            The process.
        """
        ended.reap()
        with self._changed:
            self._changed.notify_all()
        ended.remove()
        with self._changed:
            self._ended.remove(ended)
            self._changed.notify_all()

    def take(self) -> Started | None:
        """Hand over the waiting process, and have the next one started.

        Returns
        -------
        Started or None
            The process, which the caller now owns; `None` when there is none to use.
        """
        with self._changed:
            self._changed.wait_for(lambda: not self._starting, timeout=_START_SECONDS)
            taken, self._waiting = self._waiting, None
            died = taken is not None and taken.exited()
            if died:
                self._broken = True
            if taken is not None:
                self._handed = [p for p in self._handed if p.returncode is None]
                self._handed.append(taken.process)
                if died:
                    self._end(taken)
            self._want()
        if died:
            logger.warning(
                "A query process that was started ahead of time ended before it had a query; the "
                "query starts its own."
            )
        if taken is None or died:
            return None
        # Without the lock: a stalled disk must not hold up the memory watchdog, which needs it.
        if Path(taken.directory, "tmp").is_dir():
            return taken
        with self._changed:
            self._end(taken)
        return None

    def _want(self) -> None:
        """Ask the thread for a process unless something speaks against it; the lock is held."""
        if self._closed or self._broken or self._held is not None:
            return
        if self._starting or self._waiting is not None:
            return
        self._wanted = True
        self._changed.notify_all()

    def query_succeeded(self) -> None:
        """Note that a query process works on this machine, so that one is started ahead again."""
        with self._changed:
            if self._broken:
                self._broken = False
                self._want()

    def end_for_memory(self, resident: Callable[[int], int]) -> bool:
        """End the waiting process because the worker is over its memory limit.

        A start that is under way is waited for, and what it made is ended. None is started until
        `room` says that one fits again.

        Parameters
        ----------
        resident
            Measures a process and its descendants.

        Returns
        -------
        bool
            Whether the measurement may read less now: a process was ended, or one was being
            started since the last measurement and may have been counted with the worker's size.
        """
        with self._changed:
            again, self._start_seen = self._start_seen, False
            self._wanted = False
            self._held = self._held or 0  # what a start under way makes is ended by its thread
            self._changed.wait_for(lambda: not self._starting, timeout=_START_SECONDS)
            waiting, self._waiting = self._waiting, None
            if waiting is not None:
                self._held = resident(waiting.process.pid)
                self._end(waiting)
            ended = list(self._ended)
            self._changed.wait_for(
                lambda: all(one.process.returncode is not None for one in ended),
                timeout=_END_SECONDS,
            )
        if waiting is not None:
            logger.info(
                "The query process that was started ahead of time was ended to free memory; none "
                "is started until the worker has room for it."
            )
        return again or waiting is not None

    def room(self, free: int) -> None:
        """Allow a process again once what the last one held would fit; the next query asks for it.

        Parameters
        ----------
        free
            The bytes between what the worker uses and its limit.
        """
        with self._changed:
            self._start_seen = self._starting
            if self._held is not None and free > self._held:
                self._held = None

    def close(self) -> None:
        """End the waiting process and start no other; safe to call twice."""
        with self._changed:
            self._closed = True
            waiting, self._waiting = self._waiting, None
            if waiting is not None:
                self._end(waiting)
            self._changed.notify_all()
            self._changed.wait_for(
                lambda: not self._starting and not self._ended, timeout=_END_SECONDS
            )
