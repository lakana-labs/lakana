"""What the worker does when its own memory is what brings it over the limit (#84).

The memory watchdog (`lakana_worker.memory`) ends the query or the Python task that uses the most
memory. When the memory is the worker's own (maintenance, a result being stored, a heap that
grew), that solves nothing: the small query beside it is ended, the total falls just under the
limit, and the next query is ended the same way. A restart is what frees such memory.

**The choice** (`restart_frees_most`): the worker restarts when that frees more than ending any
one query or task would. What a restart frees is what the worker holds beyond its size at start
and `ORDINARY_GROWTH_BYTES`, which every worker takes back within its first queries.

**The work it was running is handed back** (`record_memory_failure` with ``own=True``). A task
attempt is released, as in a drain, and does not count, `MAX_HAND_BACKS` times and after a short
wait; the next one counts like any failure. A task that was the only work is not
handed back: its attempt counts. It fails for good only when nobody else can have filled the
worker: its work happens inside the worker (an SQL asset), the worker served nothing else since
the task began (`Activity.only_filler`), and it had not grown before that (`OwnBefore`). A query
that only reads goes back to the queue, once. A write and maintenance end failed.

**No endless loop.** A worker that is over its limit before it does anything refuses to start. One
that restarted `FREE_RESTARTS` times within `WINDOW_SECONDS` for its memory limit, whatever used
the memory, waits before it takes work again, longer each time. The times are in a small file in
the temp directory, which survives the restart of a container.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import tempfile
import time
from collections.abc import Hashable, Iterable
from pathlib import Path

logger = logging.getLogger(__name__)

ORDINARY_GROWTH_BYTES = 128 * 1024 * 1024
"""How much a worker may grow before that counts as its own memory being the cause. A worker of
223 MB grew to 296 MB in a benchmark of ordinary queries, so by 73 MB."""
MAX_HAND_BACKS = 1
"""How often one task run is handed back for a worker's own memory without counting. An innocent
task is retried after that too; a guilty one stops workers only this often beyond its attempts."""
HAND_BACK_DELAY_SECONDS = 10.0
"""How long a task that was handed back waits before it starts again."""
FREE_RESTARTS = 3
"""Restarts within the window after which the worker waits before it takes work."""
WINDOW_SECONDS = 600.0
FIRST_WAIT_SECONDS = 30.0
MAX_WAIT_SECONDS = 300.0
_NOTES = "lakana-worker-memory-restarts.json"

HANDED_BACK_TASK = "the worker restarted because its own memory reached its limit"
"""The start of an attempt's message when it was handed back; the attempts are counted by it."""


def restart_frees_most(own: int, at_start: int, consumers: Iterable[int], others: int) -> bool:
    """Say whether a restart frees more memory than ending any one query or task.

    Parameters
    ----------
    own
        Resident bytes of the worker's own process.
    at_start
        The same before it did any work.
    consumers
        Resident bytes of each running query and Python task.
    others
        Resident bytes of what else the worker started (an environment build).

    Returns
    -------
    bool
        Whether the worker's own memory is the cause.
    """
    return own - at_start - ORDINARY_GROWTH_BYTES > max((*consumers, others), default=0)


class OwnBefore:
    """The worker's own size before each task it runs began.

    Parameters
    ----------
    at_start
        Resident bytes of the worker's own process before it did any work.
    """

    def __init__(self, at_start: int) -> None:
        self._at_start = self._last = at_start
        self._before: dict[Hashable, int] = {}

    def note(self, tasks: Iterable[Hashable], own: int) -> None:
        """Take a measurement.

        Parameters
        ----------
        tasks
            The tasks that run now. One seen for the first time began after the last measurement.
        own
            Resident bytes of the worker's own process.
        """
        self._before = {task: self._before.get(task, self._last) for task in tasks}
        self._last = own

    def excess(self) -> int:
        """Say what a restart takes away from under the tasks that run.

        Returns
        -------
        int
            Bytes the worker held beyond an ordinary worker's before the first of them began;
            0 without a task.
        """
        before = min(self._before.values(), default=0)
        return max(0, before - self._at_start - ORDINARY_GROWTH_BYTES)


def handed_back_task_message(limit: str) -> str:
    """Say what a task's user reads of an attempt that was handed back.

    Parameters
    ----------
    limit
        The worker's limit.

    Returns
    -------
    str
        The message.
    """
    return f"{HANDED_BACK_TASK} ({limit}); the task starts again and this attempt does not count."


def beside_task_message(limit: str, hint: str, used: int | None) -> str:
    """Say what a task's user reads when its attempt counts but the task is not to blame for sure.

    Parameters
    ----------
    limit
        The worker's limit.
    hint
        Where an operator raises it.
    used
        Resident bytes of the task's own process, when it had one.

    Returns
    -------
    str
        The message.
    """
    size = "" if used is None else f" The task's own process used {used // 1024**2} MB."
    return (
        f"the worker ran out of memory ({limit}) while this task ran, mostly by its own memory."
        f"{size} If this repeats, ask the operator to raise the worker's limit ({hint})."
    )


def handed_back_query_message(limit: str) -> str:
    """Say what a query's user reads while the query waits to start again.

    Parameters
    ----------
    limit
        The worker's limit.

    Returns
    -------
    str
        The message.
    """
    return (
        f"The worker that ran this query restarted because its own memory reached its limit "
        f"({limit}). The query starts again by itself."
    )


def ended_query_message(limit: str, hint: str) -> str:
    """Say what the user reads of a query, a write or maintenance that a restart ended.

    Parameters
    ----------
    limit
        The worker's limit.
    hint
        Where an operator raises it.

    Returns
    -------
    str
        The message.
    """
    return (
        f"Query failed: the worker restarted because its own memory reached its limit ({limit}). "
        f"Run it again. If this repeats, ask the operator to raise the worker's memory limit "
        f"({hint})."
    )


def _notes_file() -> Path:
    """Name the file that holds the times of the restarts.

    Returns
    -------
    Path
        The file, in the worker's temp directory.
    """
    return Path(tempfile.gettempdir(), _NOTES)


def _recent(now: float) -> list[float]:
    """Read the times of the restarts within the window.

    Parameters
    ----------
    now
        The current time.

    Returns
    -------
    list of float
        The times; empty when there is no file or it cannot be read.
    """
    try:
        descriptor = os.open(_notes_file(), os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(descriptor) as file:
            times = json.loads(file.read(4096))
        return [float(t) for t in times if 0 <= now - float(t) < WINDOW_SECONDS]
    except (OSError, ValueError, TypeError):
        return []


def note_restart(now: float | None = None) -> None:
    """Remember that the worker restarts for its memory limit; a failure only loses the note.

    Parameters
    ----------
    now
        The current time (a seam for tests).
    """
    moment = time.time() if now is None else now
    text = json.dumps([*_recent(moment), moment][-20:])
    with contextlib.suppress(OSError):
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW
        with os.fdopen(os.open(_notes_file(), flags, 0o600), "w") as file:
            file.write(text)


def wait_before_work(limit: str, hint: str, now: float | None = None) -> float:
    """Say how long a worker that keeps restarting waits, and log why.

    Parameters
    ----------
    limit
        The worker's limit.
    hint
        Where an operator raises it.
    now
        The current time (a seam for tests).

    Returns
    -------
    float
        Seconds; 0 for a worker that did not restart too often.
    """
    count = len(_recent(time.time() if now is None else now))
    if count < FREE_RESTARTS:
        return 0.0
    seconds = min(MAX_WAIT_SECONDS, FIRST_WAIT_SECONDS * 2 ** (count - FREE_RESTARTS))
    logger.error(
        "This worker restarted %d times in %.0f minutes because its memory reached its limit "
        "(%s). It waits %.0f s before it takes work. Raise the limit (%s), or look in the log "
        "above for what the worker did before each restart.",
        count,
        WINDOW_SECONDS / 60,
        limit,
        seconds,
        hint,
    )
    return seconds
