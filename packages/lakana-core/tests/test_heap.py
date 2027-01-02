"""Handing the memory a large write freed back to the system: `trim_heap`."""

from __future__ import annotations

import os
import subprocess
import sys
from types import SimpleNamespace
from unittest import mock

import pyarrow as pa
import pytest

from lakana_core import heap as heap_module


@pytest.fixture(autouse=True)
def collections(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Count `trim_heap`'s cyclic collections instead of running them.

    A real `gc.collect()` walks the whole test process's heap, up to 3 s late in a run.

    Parameters
    ----------
    monkeypatch
        Pytest's monkeypatch.

    Returns
    -------
    list of int
        One entry per collection.
    """
    calls: list[int] = []
    monkeypatch.setattr(heap_module, "gc", SimpleNamespace(collect=lambda: calls.append(1)))
    return calls


class _Libc:
    """A C library that records `malloc_trim` calls."""

    def __init__(self) -> None:
        """Start with no call."""
        self.calls: list[int] = []

    def malloc_trim(self, pad: int) -> int:
        """Record a call.

        Parameters
        ----------
        pad
            The padding asked for.

        Returns
        -------
        int
            1, as glibc does when it released memory.
        """
        self.calls.append(pad)
        return 1


def test_trim_heap_asks_glibc_to_return_freed_memory(
    monkeypatch: pytest.MonkeyPatch, collections: list[int]
) -> None:
    libc = _Libc()
    monkeypatch.setattr(heap_module, "_libc", lambda: libc)
    heap_module.trim_heap("linux")
    assert libc.calls == [0]
    assert collections == [1]


@pytest.mark.parametrize("platform", ["darwin", "win32"])
def test_trim_heap_only_collects_off_linux(
    monkeypatch: pytest.MonkeyPatch, collections: list[int], platform: str
) -> None:
    def refuse() -> object:
        """Fail: off Linux the C library is never loaded.

        Raises
        ------
        AssertionError
            Always.
        """
        raise AssertionError("loaded the C library off Linux")

    monkeypatch.setattr(heap_module, "_libc", refuse)
    heap_module.trim_heap(platform)
    assert collections == [1]


@pytest.mark.parametrize("missing", ["library", "symbol"])
def test_trim_heap_skips_a_c_library_without_malloc_trim(
    monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    """Musl has no `malloc_trim`; a library that will not load is skipped the same way."""

    def libc() -> object:
        """Load no usable C library.

        Returns
        -------
        object
            An object without `malloc_trim`.

        Raises
        ------
        OSError
            When the library itself is missing.
        """
        if missing == "library":
            raise OSError("no libc")
        return object()

    monkeypatch.setattr(heap_module, "_libc", libc)
    heap_module.trim_heap("linux")


_BUSY_THREADS = """
import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import pyarrow as pa
from lakana_core.heap import arrow_returns_at_once

def resident():
    text = open("/proc/self/status").read()
    return int(text.split("RssAnon:")[1].split()[0]) * 1024

together = Barrier(8)
def work(_):
    together.wait()
    held = [pa.array(data, size=12_500) for data in [range(12_500)] * 100]
    together.wait()

def kept():
    before = resident()
    list(threads.map(work, range(8)))
    return (resident() - before) / (8 * 100 * 100_000)

with ThreadPoolExecutor(8) as threads:
    with arrow_returns_at_once():
        print(pa.default_memory_pool().backend_name, kept())
"""


def _has_jemalloc() -> bool:
    """Tell whether this pyarrow was built with jemalloc.

    Returns
    -------
    bool
        Whether it was; on Linux those for x86-64 are, and those for ARM are not.
    """
    try:
        pa.jemalloc_memory_pool()
    except NotImplementedError:
        return False
    return True


@pytest.mark.skipif(
    sys.platform != "linux" or not _has_jemalloc(), reason="reads /proc, and needs jemalloc"
)
def test_memory_that_threads_freed_goes_back_at_once() -> None:
    """In a process of its own: Arrow takes the allocator when it is imported."""
    done = subprocess.run(
        [sys.executable, "-c", _BUSY_THREADS],
        env={**os.environ, "ARROW_DEFAULT_MEMORY_POOL": "jemalloc"},
        capture_output=True,
        text=True,
        check=True,
    )
    allocator, kept = done.stdout.split()
    assert allocator == "jemalloc"
    assert float(kept) < 0.25  # of 80 MB; without it nearly all


def test_arrow_waits_again_after_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    waits: list[int] = []
    monkeypatch.setattr(heap_module, "pa", SimpleNamespace(jemalloc_set_decay_ms=waits.append))
    with pytest.raises(OSError, match="gone"), heap_module.arrow_returns_at_once():
        assert waits == [0]
        raise OSError("gone")
    assert waits == [0, 1000]


def test_a_pyarrow_without_jemalloc_does_the_work_all_the_same(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    missing = mock.Mock(side_effect=NotImplementedError)
    monkeypatch.setattr(heap_module, "pa", SimpleNamespace(jemalloc_set_decay_ms=missing))
    with heap_module.arrow_returns_at_once():
        done = True
    assert done


def test_footers_are_collected_by_their_size(monkeypatch: pytest.MonkeyPatch) -> None:
    generations: list[int] = []
    monkeypatch.setattr(heap_module, "gc", SimpleNamespace(collect=generations.append))
    monkeypatch.setattr(heap_module, "_FOOTERS_AT_ONCE", 100)
    monkeypatch.setattr(heap_module, "_footers", heap_module._Footers())
    for _ in range(7):
        heap_module.footer_used(40)
    assert generations == [0, 0]  # the youngest objects alone, after 120 bytes each time
