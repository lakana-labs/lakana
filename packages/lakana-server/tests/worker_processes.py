"""Real worker processes for tests: each in a session, a home and an environment of its own.

`worker_process` starts ``python -m lakana_worker``, waits until it registered and kills its whole
process group at the end. With `Host`, the worker believes it runs on another machine: a host
name, cache, attempt, temporary and scratch directories that no other worker sees.
"""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess  # nosec B404 -- the worker under test, fixed argv
import sys
import time
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.orm import Session

from tests.python_asset_helpers import MASTER_KEY, QueryStack

LEASE = 3
"""`LAKANA_RUN__LEASE_SECONDS` of a test server and its workers."""

RENEW = 1
"""`LAKANA_RUN__RENEW_SECONDS`."""

INTERVAL = 0.5
"""`LAKANA_RUN__SCHEDULER_INTERVAL_SECONDS`."""

START_WITHIN = 30.0
"""The bound for a worker process to register."""


@dataclass(frozen=True)
class WorkerProcess:
    """A running worker process.

    Parameters
    ----------
    process
        The child; its pid is also its process group's id.
    id
        The worker's id in the `workers` table.
    log
        The file the worker writes its log to.
    """

    process: subprocess.Popen[bytes]
    id: str
    log: Path

    def kill(self) -> None:
        """Send `SIGKILL` to the worker's process group, reap the worker, and wait for the group.

        Raises
        ------
        AssertionError
            If a process of the group is still alive after the bound.
        """
        with contextlib.suppress(ProcessLookupError):
            os.killpg(self.process.pid, signal.SIGKILL)
        self.process.wait(timeout=30)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                os.killpg(self.process.pid, 0)
            except ProcessLookupError:
                return
            time.sleep(0.05)
        raise AssertionError("a process of the killed worker's group is still alive")


_ENTRY = """
import errno, os, socket
socket.gethostname = lambda: os.environ["TEST_HOST"]
closed = {int(port) for port in os.environ["TEST_CLOSED_PORTS"].split()}
connect = socket.socket.connect
def reach(self, address):
    if isinstance(address, tuple) and address[1] in closed:
        raise OSError(errno.ENETUNREACH, "Network is unreachable")
    return connect(self, address)
socket.socket.connect = reach
from lakana_worker.command import cli
cli([])
"""
"""The worker's own entry point on a machine with another name, and with no way to some ports."""


@dataclass(frozen=True)
class Host:
    """The machine a worker process believes it runs on.

    Parameters
    ----------
    name
        Its host name.
    settings
        `LAKANA_*` settings of this machine, over the ones every worker gets.
    closed_ports
        Ports its worker cannot connect to, as behind a firewall.
    """

    name: str
    settings: Mapping[str, str] = field(default_factory=dict)
    closed_ports: tuple[int, ...] = ()


def _environment(
    stack: QueryStack, home: Path, takes: str | None = None, host: Host | None = None
) -> dict[str, str]:
    """Build the worker's environment from scratch.

    Parameters
    ----------
    stack
        The stack; the database comes from its settings.
    home
        A private home directory (the worker's caches go below it).
    takes
        The value of `LAKANA_WORKER__TAKES`; `None` leaves the setting out (the worker takes all).
    host
        The machine to pretend; it gets a temporary and a scratch directory below `home` too.

    Returns
    -------
    dict
        Only what the worker needs: nothing of the test process's own environment leaks in.
    """
    environment = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(home),
        "LAKANA_DATABASE__URL": stack.services.settings.database.url,
        "LAKANA_SECRETS__MASTER_KEY": MASTER_KEY,
        "LAKANA_RUN__LEASE_SECONDS": str(LEASE),
        "LAKANA_RUN__RENEW_SECONDS": str(RENEW),
        "LAKANA_RUN__SCHEDULER_INTERVAL_SECONDS": str(INTERVAL),
        "LAKANA_RUN__SWEEP_INTERVAL": "0",
        "LAKANA_RUN__DRAIN_GRACE_SECONDS": "2",
        "LAKANA_WORKER__MEMORY_LIMIT": "2GB",
    }
    if takes is not None:
        environment["LAKANA_WORKER__TAKES"] = takes
    if host is not None:
        for name in ("tmp", "scratch"):
            (home / name).mkdir(mode=0o700, exist_ok=True)
        environment |= {
            "TMPDIR": str(home / "tmp"),
            "LAKANA_QUERY_LIMITS__TEMP_DIRECTORY": str(home / "scratch"),
            "TEST_HOST": host.name,
            "TEST_CLOSED_PORTS": " ".join(map(str, host.closed_ports)),
            **host.settings,
        }
    return environment


def _registered(stack: QueryStack, pid: int) -> str | None:
    """Find the id of the worker with this pid in the `workers` table.

    Parameters
    ----------
    stack
        The stack.
    pid
        The worker's process id (the middle part of its id).

    Returns
    -------
    str or None
        The id, or `None` when the worker has not registered.
    """
    with Session(stack.db) as session:
        return session.execute(
            text("SELECT id FROM workers WHERE id LIKE :pattern"), {"pattern": f"%:{pid}:%"}
        ).scalar_one_or_none()


@contextmanager
def worker_process(
    stack: QueryStack, home: Path, *, takes: str | None = None, host: Host | None = None
) -> Generator[WorkerProcess, None, None]:
    """Start a worker process, wait until it registered, and kill it at the end whatever happened.

    Parameters
    ----------
    stack
        The stack.
    home
        A private home directory for this worker.
    takes
        The value of `LAKANA_WORKER__TAKES` for the child; `None` leaves it to the default.
    host
        The machine the worker believes it runs on; `None` for this one.

    Yields
    ------
    WorkerProcess
        The worker.

    Raises
    ------
    AssertionError
        If the worker does not register within `START_WITHIN` seconds or ends early; the
        message carries the tail of its log.
    """
    home.mkdir(parents=True, exist_ok=True)
    log = home / "worker.log"
    with log.open("wb") as sink:
        process = subprocess.Popen(  # nosec B603 -- fixed argv, environment built here
            [sys.executable, *(("-m", "lakana_worker") if host is None else ("-c", _ENTRY))],
            env=_environment(stack, home, takes, host),
            stdout=sink,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
    try:
        deadline = time.monotonic() + START_WITHIN
        worker_id = _registered(stack, process.pid)
        while worker_id is None:
            tail = log.read_text(errors="replace")[-2000:]
            assert process.poll() is None, (
                f"the worker ended at start ({process.returncode}): {tail}"
            )
            assert time.monotonic() < deadline, f"the worker did not register: {tail}"
            time.sleep(0.1)
            worker_id = _registered(stack, process.pid)
        yield WorkerProcess(process, worker_id, log)
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        process.wait(timeout=30)
