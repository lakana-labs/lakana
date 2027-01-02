"""Handing freed memory back to the system.

A history write runs in the worker for a SQL asset and in the server for the REST route a Python
asset calls; both call `trim_heap` after it, so it lives here rather than in either package. Both
also read Parquet footers, and call `trim_freed` after a large one (`catalog/footers.py`).

A compaction reads and writes hundreds of files one after the other. `arrow_returns_at_once` and
`footer_used` keep what it frees from adding up, and `trim_freed` hands back the rest after each
pass.
"""

from __future__ import annotations

import contextlib
import ctypes
import gc
import sys
from collections.abc import Generator
from threading import Lock

import pyarrow as pa

_USUAL_WAIT = 1000
"""Milliseconds that Arrow's jemalloc keeps freed pages if nothing else was asked for."""

_FOOTERS_AT_ONCE = 512 * 1024
"""How many bytes of footers may be read before those no longer used are freed."""


def _libc() -> ctypes.CDLL:
    """Load the C library the process already uses.

    Returns
    -------
    ctypes.CDLL
        The library; its functions are looked up by name.

    Raises
    ------
    OSError
        If it cannot be loaded.
    """
    return ctypes.CDLL(None)


def trim_heap(platform: str = sys.platform) -> None:
    """Hand the memory a large write freed back to the system.

    A history write builds and drops millions of Python objects (pyiceberg's manifests and
    records, the diff's lists). Some sit in reference cycles that only the cyclic collector
    frees, and glibc keeps the pages it freed; both would count against every later query under
    the worker's memory limit, and against the server's memory the same way. Measured in the
    worker at a million open versions of 8 columns, all changed: two writes in a row left the
    process about 1.7 GiB above its start, and about 0.3 GiB with this (`gc.collect`, then
    `malloc_trim(0)`, about 2.5 s), which also lowered the second write's peak from about 3.0 to
    2.3 GiB. The collection runs everywhere; the trim only on
    Linux with glibc (musl has no `malloc_trim`, macOS and Windows another allocator).

    Parameters
    ----------
    platform
        `sys.platform`; a parameter so that a test can pretend another one.
    """
    gc.collect()
    trim_freed(platform)


def trim_freed(platform: str = sys.platform) -> None:
    """Hand back what is freed already; without a collection this takes milliseconds.

    Parameters
    ----------
    platform
        As for `trim_heap`.
    """
    if not platform.startswith("linux"):
        return
    try:
        trim = _libc().malloc_trim
    except (OSError, AttributeError):
        return
    trim(0)


@contextlib.contextmanager
def arrow_returns_at_once() -> Generator[None]:
    """Let Arrow hand freed memory back to the system without waiting.

    Arrow decodes columns in as many threads as there are processors, and each keeps pages it
    freed for a while, or for good: over many files the process grows to several times what is in
    use. The worker lets Arrow use jemalloc (`lakana_worker.allocator`), which hands back the
    pages of every thread. Not waiting costs time (a compaction of local files took a quarter
    longer), so only work that goes over many files asks for it.

    The waiting time counts for the parts of jemalloc that are made while it is set. Those in use
    already keep theirs, which is a second. And those made meanwhile never wait, also after the
    usual time is set again: a worker whose first job is a compaction reads files a little slower
    until it restarts.

    With another allocator, or a pyarrow without jemalloc, this changes nothing.

    Yields
    ------
    None
        While freed memory goes back at once.
    """
    with contextlib.suppress(NotImplementedError):
        pa.jemalloc_set_decay_ms(0)
    try:
        yield
    finally:
        with contextlib.suppress(NotImplementedError):
            pa.jemalloc_set_decay_ms(_USUAL_WAIT)


class _Footers:
    """Counts the bytes of the footers read since the last collection."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._size = 0

    def add(self, size: int) -> bool:
        """Count one more.

        Parameters
        ----------
        size
            Its bytes in the file.

        Returns
        -------
        bool
            Whether it is time to collect; the count then starts again.
        """
        with self._lock:
            self._size += size
            due = self._size >= _FOOTERS_AT_ONCE
            if due:
                self._size = 0
        return due


_footers = _Footers()


def footer_used(size: int) -> None:
    """Free footers that are no longer used, every now and then.

    pyarrow's footer and its schema refer to each other, so a footer whose schema was looked at
    stays until the cyclic collector runs. That counts Python's objects, of which a footer has
    few, and not its tens of kilobytes outside of Python. Only the youngest objects are looked
    at, which takes milliseconds.

    Parameters
    ----------
    size
        The bytes of a footer that is not needed any more, as it is in the file.
    """
    if _footers.add(size):
        gc.collect(0)
