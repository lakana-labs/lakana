"""The one stand-in for `os.fsync` of the test suites.

Several `conftest.py` files replace `os.fsync` for the whole session, and one test process can run
the files of several packages. With one function for all of them it does not matter which was last.

Standard library only, so every package's tests can import it.
"""

from __future__ import annotations

import os


def fsync_without_flush(fd: int) -> None:
    """Stand in for `os.fsync`: check the descriptor, but do not wait for the disk.

    Parameters
    ----------
    fd
        The file or directory descriptor; a closed or invalid one still raises `OSError`, as
        `os.fsync` would.
    """
    os.fstat(fd)
