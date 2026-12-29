"""Spill directories and the cleanup of those a stopped worker left behind.

Each query has a directory `lakana-spill-<pid>-<start>-<random>` that DuckDB may spill into,
up to `max_temp_directory_size` (10 GB), removed when the query ends. A worker that stops
(the memory watchdog, a kill) cannot remove it, and a restarted container keeps its ``/tmp``.
At start every worker removes the directories whose owner is gone.

Ownership: the name carries the creating process's id and its start time (field 22 of
``/proc/<pid>/stat``, in clock ticks since boot). A directory is removed when that process no
longer exists, or when the id now belongs to a process with another start time (the id was
reused). Where there is no ``/proc``, or for an older directory without an owner, the age
decides: a directory untouched for a day is removed.

**The scratch directory** (`LAKANA_QUERY_LIMITS__TEMP_DIRECTORY`) may be a volume that several
workers share, each in a container that sees only its own processes, so a process id says nothing
there. Each worker makes a directory of its own in it, holds an exclusive `flock` on a file in
that directory for as long as it lives, and keeps its queries' directories inside. The kernel
drops the lock when the worker ends, however it ends. A starting worker (`open_scratch`) removes
the directories whose lock is free, and only those. Sweeping and making a directory happen under
one more lock, so no worker meets another's directory before it is locked.

How much a query may write is decided when it starts (`Scratch.grant`): its configured limit, or
its worker's equal share of the disk when that is less. The share is what all queries together may
use, the free space and what they have written less a reserve, divided by the workers that live. So
a query leaves the other workers theirs, however little it needs itself. It also never gets more
than the free space without the reserve and without what the running queries of all live workers may
still write, which is less than a share for a while after a worker joins. Each worker keeps the sum
it granted in the file `granted` of its own directory, and grants are decided one at a time, under
the same lock as the sweep. So the queries of all these workers together leave the reserve alone.
Other programs, and workers with another directory on the same disk, are seen only by what they
have written.
"""

from __future__ import annotations

import contextlib
import errno
import fcntl
import logging
import os
import re
import shutil
import stat
import tempfile
import threading
import time
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

PREFIX = "lakana-spill-"
MAX_AGE_SECONDS = 24 * 3600.0
"""How old an unowned directory (or any, without `/proc`) must be before it is removed."""
_OWNED = re.compile(r"lakana-spill-(\d+)-(\d+)-[A-Za-z0-9_]{8}")
_LEGACY = re.compile(r"lakana-spill-[A-Za-z0-9_]{8}")
SCRATCH_SETTING = "LAKANA_QUERY_LIMITS__TEMP_DIRECTORY"
_WORKER_PREFIX = "lakana-worker-"
_WORKER_DIRECTORY = re.compile(r"lakana-worker-[A-Za-z0-9_]{8}")
_LOCK = "lock"
_DOOR = "lakana-scratch.lock"
"""Held while a worker removes abandoned directories and makes its own, and during a grant."""
_GRANTED = "granted"
"""In a worker's directory: how much its running queries may write, in bytes."""
DOOR_SECONDS = 10.0
"""How long a query waits for the lock before it runs without the disk."""
START_SECONDS = 120.0
"""The same for a worker that starts: another may be removing large files."""
MIN_FREE_FILES = 100
"""With fewer free inodes no query gets the disk: one makes a handful of files and directories."""
RESERVE_FRACTION = 0.1
"""Share of the disk that queries never take."""
RESERVE_MAX_BYTES = 10 * 1000**3
"""The reserve is never more than this."""
_SIZE = re.compile(
    r"\s*((?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:e\+?[0-9]{1,2})?)\s*"
    r"(?:b|bytes?|([kmgt])(?:(i)?b)?|(kilo|mega|giga|tera)bytes?)\s*",
    re.ASCII | re.I,
)
_POWERS = {"": 0, "k": 1, "m": 2, "g": 3, "t": 4}


def start_time(pid: int, proc: Path = Path("/proc")) -> int | None:
    """Read when a process started, in clock ticks since boot.

    Parameters
    ----------
    pid
        The process.
    proc
        The ``/proc`` directory.

    Returns
    -------
    int or None
        The start time, or `None` when the process does not exist or ``/proc`` has none.
    """
    try:
        return int((proc / str(pid) / "stat").read_text().rpartition(")")[2].split()[19])
    except (OSError, ValueError, IndexError):
        return None


def spill_prefix(proc: Path = Path("/proc")) -> str:
    """Build the name prefix for this process's spill directories.

    Parameters
    ----------
    proc
        The ``/proc`` directory.

    Returns
    -------
    str
        ``lakana-spill-<pid>-<start>-``; the start is 0 where it cannot be read.
    """
    pid = os.getpid()
    return f"{PREFIX}{pid}-{start_time(pid, proc) or 0}-"


def _size(directory: Path) -> int:
    """Sum the sizes of the files below a directory, without following links.

    Parameters
    ----------
    directory
        The directory.

    Returns
    -------
    int
        Bytes.
    """
    total = 0
    for base, _, names in os.walk(directory, followlinks=False):
        for name in names:
            try:
                total += os.lstat(os.path.join(base, name)).st_size
            except OSError:
                continue
    return total


def _abandoned(entry: Path, proc: Path, now: float) -> bool:
    """Decide whether a spill directory's owner is gone.

    Parameters
    ----------
    entry
        A directory directly under the temp directory, not a symlink.
    proc
        The ``/proc`` directory.
    now
        The current time.

    Returns
    -------
    bool
        Whether it should be removed.
    """
    owned = _OWNED.fullmatch(entry.name)
    if owned is not None and int(owned.group(2)) != 0 and proc.is_dir():
        return start_time(int(owned.group(1)), proc) != int(owned.group(2))
    if owned is None and _LEGACY.fullmatch(entry.name) is None:
        return False
    try:
        return now - entry.stat().st_mtime > MAX_AGE_SECONDS
    except OSError:
        return False


def sweep_spill_directories(
    temp: Path | None = None, proc: Path = Path("/proc"), now: float | None = None
) -> int:
    """Remove the spill directories that no live worker owns.

    Only directories directly under `temp` whose names match the exact pattern are
    considered; a symlink is never followed or removed.

    Parameters
    ----------
    temp
        The temp directory; `tempfile.gettempdir()` by default.
    proc
        The ``/proc`` directory.
    now
        The current time (a seam for tests).

    Returns
    -------
    int
        How many directories were removed. One log line gives the count and the bytes freed.
    """
    base = Path(tempfile.gettempdir()) if temp is None else temp
    moment = time.time() if now is None else now
    removed = freed = 0
    try:
        entries = list(base.iterdir())
    except OSError:
        return 0
    for entry in entries:
        if not entry.name.startswith(PREFIX) or entry.is_symlink() or not entry.is_dir():
            continue
        if not _abandoned(entry, proc, moment):
            continue
        size = _size(entry)
        shutil.rmtree(entry, ignore_errors=True)
        if not entry.exists():
            removed += 1
            freed += size
    if removed:
        logger.info(
            "Removed %d spill director%s left by a worker that stopped (%d MB freed).",
            removed,
            "y" if removed == 1 else "ies",
            freed // (1024 * 1024),
        )
    return removed


def size_in_bytes(text: str) -> int:
    """Read a size as DuckDB does: ``GB`` is decimal, ``GiB`` binary.

    DuckDB also reads a negative number and ``none`` (no limit) and ignores what follows the unit.
    Those are refused here, so no limit is ever in force that Lakana does not know.

    Parameters
    ----------
    text
        The size, such as ``10GB``.

    Returns
    -------
    int
        Bytes.

    Raises
    ------
    ValueError
        If the text is not a number and a unit.
    """
    matched = _SIZE.fullmatch(text)
    if matched is None:
        raise ValueError("not a number and a unit")
    unit = (matched[2] or (matched[4] or "")[:1]).lower()
    return int(float(matched[1]) * (1024 if matched[3] else 1000) ** _POWERS[unit])


@dataclass(frozen=True)
class Grant:
    """What one query may write.

    Parameters
    ----------
    size
        DuckDB's ``max_temp_directory_size`` for it.
    spill
        Whether it may spill at all.
    low_disk
        Whether the disk had less room for it than the configured limit.
    """

    size: str
    spill: bool
    low_disk: bool


class Scratch:
    """One worker's directory for the temporary files of its queries.

    The directory is made by `enter`. While the disk is too full for that, queries run without
    it, and the next one that asks for room tries again.

    Parameters
    ----------
    root
        The scratch directory, which other workers may share.
    """

    def __init__(self, root: Path) -> None:
        self._root = root
        self._own: tuple[Path, int] | None = None
        self._mutex = threading.Lock()
        self._granted = 0
        self._usable = True

    @property
    def path(self) -> Path:
        """The worker's own directory; there is one whenever a query was granted room.

        Returns
        -------
        Path
            The directory.

        Raises
        ------
        RuntimeError
            If the disk had no room for one yet.
        """
        if self._own is None:
            raise RuntimeError("the worker has no scratch directory yet")
        return self._own[0]

    def enter(self) -> None:
        """Clean up after dead workers and make this worker's directory. The caller holds the door.

        Raises
        ------
        OSError
            If it cannot be made; nothing is left behind then.
        """
        _remove_abandoned(self._root)
        path = Path(tempfile.mkdtemp(prefix=_WORKER_PREFIX, dir=self._root))
        lock = None
        try:
            lock = _locked(path / _LOCK, wait=0)
            assert lock is not None  # nosec B101 -- a new file nobody else knows
            self._own = (path, lock)
            self._note(0)
        except OSError:
            self._own = None
            shutil.rmtree(path, ignore_errors=True)
            if lock is not None:
                os.close(lock)
            raise

    def say_unusable(self, exc: OSError) -> None:
        """Log, once until it works again, that queries run without the directory.

        Parameters
        ----------
        exc
            Why it cannot be used.
        """
        if self._usable:
            logger.warning(
                "The directory for temporary files of queries (%s) cannot be used: %s. "
                "Queries run without it until it can.",
                SCRATCH_SETTING,
                exc.strerror,
            )
        self._usable = False

    def _note(self, change: int) -> None:
        """Change what this worker's queries may write, where the other workers read it.

        Parameters
        ----------
        change
            Bytes to add.

        Raises
        ------
        OSError
            If the file cannot be written; nothing is changed then.
        """
        with self._mutex:
            flags = os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC
            descriptor = os.open(self.path / _GRANTED, flags, 0o600)
            try:
                # One write of the same length each time: a reader never sees half a number.
                os.pwrite(descriptor, b"%020d" % (self._granted + change), 0)
            finally:
                os.close(descriptor)
            self._granted += change

    def _room(self, wanted: int) -> int:
        """Say how much a further query of this worker may write. The caller holds the door.

        Parameters
        ----------
        wanted
            Bytes the query may write at most.

        Returns
        -------
        int
            Bytes: at most the worker's share, and never what the running queries of a live
            worker may still write, or the reserve.

        Raises
        ------
        OSError
            If the directory cannot be read.
        """
        root = self._root
        # Before the free space: what is written in between then counts twice, never not at all.
        living = {
            entry: use for entry in _worker_directories(root) if (use := _use(entry)) is not None
        }
        disk = shutil.disk_usage(root)
        files = os.statvfs(root)
        if files.f_files and files.f_favail < MIN_FREE_FILES:
            return 0
        free = disk.free - min(int(disk.total * RESERVE_FRACTION), RESERVE_MAX_BYTES)
        room = free - sum(use.pending for use in living.values())
        whole = free + sum(use.granted - use.pending for use in living.values())
        share = min(wanted, whole // max(1, len(living)))
        if self._granted:
            # A second query beside a running one: only what no other worker's share needs.
            room -= sum(
                max(0, share - use.granted) for entry, use in living.items() if entry != self.path
            )
        return max(0, min(share, room))

    def _take(self, wanted: int) -> int:
        """Take room for one query, at most what there is.

        Parameters
        ----------
        wanted
            Bytes the query may write at most.

        Returns
        -------
        int
            Bytes it may write; 0 when the directory cannot be used now.
        """
        try:
            with _door(self._root, DOOR_SECONDS):
                if self._own is None:
                    self.enter()
                size = self._room(wanted)
                self._note(size)
        except OSError as exc:
            self.say_unusable(exc)
            return 0
        if not self._usable:
            logger.info("The directory for temporary files of queries can be used again.")
        self._usable = True
        return size

    @contextmanager
    def grant(self, limit: str) -> Generator[Grant, None, None]:
        """Decide how much one query may write, and count it for as long as the query runs.

        Parameters
        ----------
        limit
            The configured limit (`max_temp_directory_size`).

        Yields
        ------
        Grant
            The configured limit, or what the worker's share of the disk has room for when that is
            less.
        """
        wanted = size_in_bytes(limit)
        size = self._take(wanted) if wanted else 0
        low = size < wanted
        try:
            yield Grant(f"{size // 1024}KiB" if low else limit, size >= 1024, low)
        finally:
            if size:
                with contextlib.suppress(OSError):  # it then counts until the worker ends
                    self._note(-size)

    def close(self) -> None:
        """Remove the directory and give the lock back."""
        if self._own is None:
            return
        path, lock = self._own
        with contextlib.suppress(OSError), _door(self._root, DOOR_SECONDS):
            shutil.rmtree(path, ignore_errors=True)
        os.close(lock)


def _locked(path: Path, *, wait: float) -> int | None:
    """Open a file, made if missing, and lock it for this process alone.

    Parameters
    ----------
    path
        The file. A symbolic link is not followed.
    wait
        Seconds to wait for another holder of the lock.

    Returns
    -------
    int or None
        The descriptor that holds the lock; `None` when another one still holds it.

    Raises
    ------
    OSError
        If the file cannot be opened, or the file system has no locks.
    """
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    deadline = time.monotonic() + wait
    while True:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return descriptor
        except BlockingIOError:
            if time.monotonic() >= deadline:
                os.close(descriptor)
                return None
            time.sleep(0.01)
        except OSError:
            os.close(descriptor)
            raise


@contextmanager
def _door(root: Path, wait: float) -> Generator[None, None, None]:
    """Keep the other workers of the scratch directory out for the length of the block.

    Parameters
    ----------
    root
        The scratch directory.
    wait
        Seconds to wait for another worker.

    Yields
    ------
    None
        While no other worker sweeps, starts, stops or takes room.

    Raises
    ------
    OSError
        If the lock cannot be taken.
    """
    descriptor = _locked(root / _DOOR, wait=wait)
    if descriptor is None:
        raise OSError(0, f"another worker kept it locked for {wait:.0f} s")
    try:
        yield
    finally:
        os.close(descriptor)


def _worker_directories(root: Path) -> list[Path]:
    """List the directories of workers, live or not.

    Parameters
    ----------
    root
        The scratch directory.

    Returns
    -------
    list of Path
        The directories.
    """
    return [
        entry
        for entry in root.iterdir()
        if _WORKER_DIRECTORY.fullmatch(entry.name) and not entry.is_symlink() and entry.is_dir()
    ]


@dataclass(frozen=True)
class _Use:
    """What the running queries of a live worker have of the disk.

    Parameters
    ----------
    granted
        Bytes they may write in all.
    pending
        Bytes of these they have not written yet.
    """

    granted: int
    pending: int


def _use(directory: Path) -> _Use | None:
    """Say what the running queries of a worker have of the disk.

    Parameters
    ----------
    directory
        The worker's directory; the caller holds the door.

    Returns
    -------
    _Use or None
        `None` for a worker that no longer lives, whose files only take space.

    Raises
    ------
    OSError
        If the directory cannot be read.
    """
    abandoned = _locked(directory / _LOCK, wait=0)
    if abandoned is not None:
        os.close(abandoned)
        return None
    try:
        granted = int((directory / _GRANTED).read_text())
    except FileNotFoundError:  # a worker that starts or stops
        return _Use(0, 0)
    except ValueError as exc:
        raise OSError(0, "another worker's note in it cannot be read") from exc
    return _Use(granted, max(0, granted - _size(directory)))


def _remove_abandoned(root: Path) -> None:
    """Remove the directories of workers that no longer live.

    Parameters
    ----------
    root
        The scratch directory; the caller holds its door.
    """
    removed = freed = 0
    for entry in _worker_directories(root):
        try:
            descriptor = _locked(entry / _LOCK, wait=0)
        except OSError:  # one unreadable entry must not keep the worker from starting
            continue
        if descriptor is None:
            continue
        size = _size(entry)
        shutil.rmtree(entry, ignore_errors=True)
        os.close(descriptor)
        if not entry.exists():
            removed += 1
            freed += size
    if freed:
        logger.info(
            "Removed the temporary files of queries that %d stopped worker%s left (%d MB freed).",
            removed,
            "" if removed == 1 else "s",
            freed // (1024 * 1024),
        )


def open_scratch(directory: str) -> Scratch:
    """Check the scratch directory, clean it up and make this worker's own directory in it.

    Parameters
    ----------
    directory
        `LAKANA_QUERY_LIMITS__TEMP_DIRECTORY`.

    Returns
    -------
    Scratch
        The worker's directory, locked until the process ends. On a full disk it is made later, by
        the first query that finds room.

    Raises
    ------
    ValueError
        If the directory does not exist, is not a directory, belongs to another user, is open to
        other users, cannot be written to, or its file system has no locks. The message names the
        setting and says what to do.
    """
    root = Path(os.path.realpath(directory))
    try:
        found = root.stat()
    except OSError as exc:
        raise ValueError(
            f"{SCRATCH_SETTING} is {directory}, which the worker cannot find ({exc.strerror}). "
            f"Create it as the worker's user (mkdir -m 700 {directory}), or unset the setting."
        ) from exc
    if not stat.S_ISDIR(found.st_mode):
        raise ValueError(f"{SCRATCH_SETTING} is {directory}, which is not a directory. Name one.")
    if found.st_uid != os.geteuid():
        raise ValueError(
            f"{SCRATCH_SETTING} is {directory}, which belongs to another user (id "
            f"{found.st_uid}; the worker runs as {os.geteuid()}). Give it to the worker's user: "
            f"chown {os.geteuid()} {directory}"
        )
    if found.st_mode & 0o077:
        raise ValueError(
            f"{SCRATCH_SETTING} is {directory}, which other users can open (mode "
            f"{stat.S_IMODE(found.st_mode):04o}). It holds rows of tables, so close it: "
            f"chmod 700 {directory}"
        )
    scratch = Scratch(root)
    try:
        with _door(root, START_SECONDS):
            scratch.enter()
    except OSError as exc:
        if exc.errno in (errno.ENOSPC, errno.EDQUOT):
            scratch.say_unusable(exc)
            return scratch
        raise ValueError(
            f"The worker cannot use {directory} ({SCRATCH_SETTING}): {exc.strerror}. It must be "
            "able to write there and to lock files; use a directory on a local disk that is not "
            "mounted read-only."
        ) from exc
    return scratch
