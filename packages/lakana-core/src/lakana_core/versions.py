"""Which release of Lakana and of the query engine did a piece of work.

Recorded with every query run and task attempt, and in the summary of the snapshots Lakana writes.
The process that does the work says which versions it runs; nobody fills one in afterwards, so a
missing version means that it was not recorded, never "probably this one".
"""

from __future__ import annotations

import functools
import re
from importlib.metadata import PackageNotFoundError, version

MAX_VERSION_LENGTH = 64
"""The longest version stored, and the width of the database columns."""
_VERSION = re.compile(rf"[0-9A-Za-z][0-9A-Za-z.+!_-]{{0,{MAX_VERSION_LENGTH - 1}}}")


def valid_version(value: object) -> str | None:
    """Accept a version from a process or a file we do not trust.

    Parameters
    ----------
    value
        What it says.

    Returns
    -------
    str or None
        The value if it is a text of 1 to `MAX_VERSION_LENGTH` letters, digits and ``.+!_-`` that
        starts with a letter or a digit, else `None`.
    """
    return value if isinstance(value, str) and _VERSION.fullmatch(value) else None


@functools.cache
def lakana_version() -> str | None:
    """Give the version of Lakana this process runs.

    Returns
    -------
    str or None
        The installed version of `lakana-core`, which every package of a release shares; `None`
        in a source checkout that is not installed.
    """
    try:
        return valid_version(version("lakana-core"))
    except PackageNotFoundError:
        return None
