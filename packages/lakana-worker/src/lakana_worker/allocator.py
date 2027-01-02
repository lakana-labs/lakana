"""Which allocator Arrow uses in the worker.

Arrow reads the choice once, when it is imported. So whatever starts a worker calls
`choose_allocator` before it imports the rest, and this module imports nothing of it.
"""

from __future__ import annotations

import os
import platform
import sys
from collections.abc import MutableMapping

ARROW_POOL = "ARROW_DEFAULT_MEMORY_POOL"
"""Arrow's own setting."""

MIMALLOC_DELAY = "MIMALLOC_PURGE_DELAY"
"""mimalloc's own setting: for how many milliseconds it keeps a freed page."""


def choose_allocator(
    environ: MutableMapping[str, str] = os.environ,
    system: str = sys.platform,
    machine: str = platform.machine(),
) -> None:
    """Let Arrow use the allocator that keeps least, unless the operator chose one.

    Arrow's usual one, mimalloc, keeps the pages that each of its threads freed for that thread.
    In work on hundreds of files that adds up to several times what is in use. jemalloc hands
    them back (`lakana_core.heap.arrow_returns_at_once`), but of pyarrow's packages for Linux only
    those for x86-64 have it, and Arrow warns about an allocator it lacks. On ARM mimalloc stays,
    without waiting before it hands back a page: that keeps less than usual, and more than
    jemalloc. Query processes are not concerned: they get an environment of their own.

    Parameters
    ----------
    environ
        The process's environment.
    system
        `sys.platform`; macOS and Windows keep Arrow's usual allocator as it is.
    machine
        `platform.machine()`.
    """
    if not system.startswith("linux"):
        return
    if machine == "x86_64":
        environ.setdefault(ARROW_POOL, "jemalloc")
    elif machine == "aarch64":
        environ.setdefault(MIMALLOC_DELAY, "0")
