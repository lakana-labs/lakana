"""The worker with a clock: runs the real one and writes when each step of a query ended.

Started by `scripts.benchmarks.stack` with the trace file and, after it, ``NAME=VALUE`` settings
for the query processes. Every line of the trace is a step and the machine's monotonic clock,
which all processes share. While a file named `EAGER` lies beside the trace, the worker looks for
work every few milliseconds, so that its pause of up to a second does not hide what is measured.
"""

from __future__ import annotations

import functools
import os
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Protocol

from lakana_worker import __main__ as worker
from lakana_worker import executor, pipeline, poller
from lakana_worker.query_process import QueryChild

EAGER = "eager"
_EAGER_SECONDS = 0.005


def child_command(
    trace_file: str, httpfs: str = "as needed", settings: Sequence[str] = ()
) -> list[str]:
    """Give the command of the query process that writes a trace.

    Parameters
    ----------
    trace_file
        The trace file, which exists.
    httpfs
        ``as needed``, ``with`` or ``without``.
    settings
        ``NAME=VALUE`` environment variables the product does not set.

    Returns
    -------
    list of str
        The command, with the real one's flags.
    """
    script = str(Path(__file__).with_name("traced_child.py"))
    command = [sys.executable, "-I", "-B", script, trace_file, httpfs]
    return ["env", *settings, *command] if settings else command


class Clock(Protocol):
    """What `pause` needs of the `time` module."""

    def monotonic(self) -> float:
        """Tell the time.

        Returns
        -------
        float
            Seconds.
        """
        ...

    def sleep(self, seconds: float, /) -> None:
        """Wait.

        Parameters
        ----------
        seconds
            How long.
        """


def trace(mark: Callable[[str], None]) -> None:
    """Make the worker's modules write when each step of a query began or ended.

    Parameters
    ----------
    mark
        Writes that a step was reached.
    """

    def timed(owner: Any, name: str, begin: str | None, end: str) -> None:  # ruff: ignore[any-type]
        real: Callable[..., Any] = getattr(owner, name)

        def wrapped(*args: Any, **kwargs: Any) -> Any:  # ruff: ignore[any-type]
            if begin is not None:
                mark(begin)
            answer = real(*args, **kwargs)
            mark(end)
            return answer

        setattr(owner, name, wrapped)

    timed(pipeline, "_run_one", "picked up", "outcome committed")
    timed(pipeline, "_resolve_and_rewrite", None, "tables resolved")
    timed(QueryChild, "__enter__", None, "process started")
    timed(pipeline, "execute_query", None, "result complete")
    timed(pipeline, "_store_result", None, "result stored")


def pause(eager: Path, seconds: float, clock: Clock = time) -> None:
    """Sleep, or hardly sleep while a file exists.

    Parameters
    ----------
    eager
        The file.
    seconds
        How long to sleep without it.
    clock
        What tells the time and sleeps.
    """
    end = clock.monotonic() + seconds
    while (left := end - clock.monotonic()) > 1e-6:
        clock.sleep(_EAGER_SECONDS if eager.exists() else min(left, 0.05))
        if eager.exists():
            return


def main() -> None:
    """Trace the worker and run it."""
    file = os.open(sys.argv[1], os.O_WRONLY | os.O_APPEND)
    trace(lambda step: os.write(file, f"{step}\t{time.monotonic()}\n".encode()))
    executor._ARGV = child_command(sys.argv[1], settings=sys.argv[2:])
    sleep = functools.partial(pause, Path(sys.argv[1]).with_name(EAGER))
    poller.time = SimpleNamespace(**{**vars(time), "sleep": sleep})  # ty: ignore[invalid-assignment]
    worker.main()


if __name__ == "__main__":
    main()
