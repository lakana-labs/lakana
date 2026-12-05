"""The sizes of a result read in parts, defined once.

A Python asset's task may ask for a query's result in parts (`QueryService.submit_query` with
``batch_rows``): the worker stores it as numbered Arrow IPC files, each holding at most
``batch_rows`` rows or `PART_MAX_BYTES` bytes, whichever comes first, and the task reads them one
at a time. A leaf module: nothing here imports the rest of core.
"""

from __future__ import annotations

DEFAULT_BATCH_ROWS = 100_000
"""The rows of one part when the asset does not say otherwise."""

MIN_BATCH_ROWS = 1_000
"""The fewest rows a part may be asked to hold: smaller parts cost a request each for little."""

MAX_BATCH_ROWS = 1_000_000
"""The most rows a part may be asked to hold; `max_result_rows` bounds a whole result the same."""

PART_MAX_BYTES = 64 * 1024**2
"""The size at which the worker closes a part whatever its rows, so a part of wide rows stays
small. A part may pass it by one fetched batch."""


def result_part_location(directory: str, part: int) -> str:
    """Return where part `part` of a result stored in parts lies.

    Parameters
    ----------
    directory
        The run's `result_location`: the root-relative directory of its parts.
    part
        The part's number, from 0.

    Returns
    -------
    str
        ``<directory>/part-<part, six digits>.arrow``, root-relative.
    """
    return f"{directory}/part-{part:06d}.arrow"
