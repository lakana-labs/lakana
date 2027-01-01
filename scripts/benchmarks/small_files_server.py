"""The server, with no lower limit for the size that a table asks its data files to have.

Started by `scripts.benchmarks.stack`. The step `files` makes many data files of few rows, which
the product does not: it writes at least `SMALLEST_WRITE_BIN_BYTES` into each.
"""

from __future__ import annotations

from lakana_core.catalog import write_limits
from lakana_server import __main__ as server


def main() -> None:
    """Take the limit away and run the server."""
    write_limits.SMALLEST_WRITE_BIN_BYTES = 1
    server.main()


if __name__ == "__main__":
    main()
