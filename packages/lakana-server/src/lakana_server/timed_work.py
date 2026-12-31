"""Blocking work with a time limit, in a daemon thread of its own, never started twice at once.

A database or a storage that hangs cannot be interrupted from outside, so the caller stops
waiting and the thread stays. Work that is still running from an earlier call is not started
again: what hangs holds one thread and one connection, however often it is asked for.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
from collections.abc import Callable
from typing import TypeVar

_T = TypeVar("_T")


class StillRunning(Exception):
    """The same work, started by an earlier call, has not ended yet."""


class TimedWork:
    """Runs pieces of blocking work, each known by a key.

    Parameters
    ----------
    name
        What the threads are named after.
    timeout_seconds
        How long `within_time` waits for one piece of work.
    """

    def __init__(self, name: str, timeout_seconds: float) -> None:
        self._name = name
        self._timeout = timeout_seconds
        self._running: dict[str, threading.Event] = {}
        """Set when the work of that key has ended; set before its outcome reaches the loop."""

    async def within_time(self, key: str, work: Callable[[], _T]) -> _T:
        """Run one piece of work in its own thread and wait for it, up to the time limit.

        Parameters
        ----------
        key
            Names the work; the same key is not started twice at once.
        work
            What to run.

        Returns
        -------
        object
            What `work` returned.

        Raises
        ------
        StillRunning
            If the same work started earlier is still running.
        """
        started = self.start(key, work)
        if started is None:
            raise StillRunning
        return await asyncio.wait_for(started, self._timeout)

    def start(self, key: str, work: Callable[[], _T]) -> asyncio.Future[_T] | None:
        """Start one piece of work in a daemon thread, unless it is still running.

        Parameters
        ----------
        key
            Names the work.
        work
            What to run.

        Returns
        -------
        asyncio.Future or None
            Settles with the work's result or error; `None` when the same work is still
            running from an earlier call.
        """
        self._running = {known: e for known, e in self._running.items() if not e.is_set()}
        if key in self._running:
            return None
        loop = asyncio.get_running_loop()
        future: asyncio.Future[_T] = loop.create_future()
        ended = threading.Event()

        def run() -> None:
            """Run the work, mark it ended, and hand its outcome to the event loop."""
            try:
                outcome: tuple[_T | None, BaseException | None] = (work(), None)
            except Exception as exc:
                outcome = (None, exc)
            ended.set()
            # The loop may be closed when hanging work ends late; nobody waits then.
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(settle, future, *outcome)

        self._running[key] = ended
        threading.Thread(target=run, name=f"lakana-{self._name}-{key}", daemon=True).start()
        return future


def settle(future: asyncio.Future[_T], result: _T | None, error: BaseException | None) -> None:
    """Hand a thread's outcome to its future, unless nobody waits for it any more.

    Parameters
    ----------
    future
        The future of the work.
    result
        What the work returned.
    error
        What it raised, or `None`.
    """
    if future.done():
        return
    if error is not None:
        future.set_exception(error)
    else:
        future.set_result(result)  # ty: ignore[invalid-argument-type]


def failure_reason(exc: BaseException, timeout: float) -> str:
    """Say in a few words why a piece of work failed, without the error's own text.

    Parameters
    ----------
    exc
        What the work raised.
    timeout
        Its time limit.

    Returns
    -------
    str
        The reason, for the log: an error's text can name a host or a password.
    """
    if isinstance(exc, TimeoutError):
        return f"no answer within {timeout:g} s"
    if isinstance(exc, StillRunning):
        return "the check started earlier has not ended"
    return type(exc).__name__
