"""The query process with a clock: runs the real one and writes when each of its steps ended.

``traced_worker`` starts it in place of ``-m lakana_worker.query_child``, with the trace file and
``with`` or ``without`` (httpfs). Only the benchmark uses it; the product has no such switch.
Leaving httpfs out also leaves out the settings that extension owns, so it measures what loading
costs and is no way to run Lakana. The check of the extension's signature is never changed.
"""

import time

_BEGIN = time.monotonic()

import os  # ruff: ignore[module-import-not-at-top-of-file] -- the clock starts first
import sys  # ruff: ignore[module-import-not-at-top-of-file]
from collections.abc import Callable, Iterator  # ruff: ignore[module-import-not-at-top-of-file]
from typing import Any  # ruff: ignore[module-import-not-at-top-of-file]

from lakana_worker import query_child  # ruff: ignore[module-import-not-at-top-of-file]

_OWNED_BY_HTTPFS = ("SET s3_", "SET ca_cert_file", "SET enable_server_cert_verification")


class WithoutHttpfs:
    """A connection that passes by the settings only httpfs knows.

    Parameters
    ----------
    connection
        The real one.
    """

    def __init__(self, connection: Any) -> None:  # ruff: ignore[any-type]
        self._connection = connection

    def execute(self, statement: str, *args: object) -> None:
        """Run a statement unless httpfs owns the setting.

        Parameters
        ----------
        statement
            The statement.
        *args
            Its values.
        """
        if not statement.startswith(_OWNED_BY_HTTPFS):
            self._connection.execute(statement, *args)


class TimedReader:
    """A result that writes when its first batch came.

    Parameters
    ----------
    reader
        DuckDB's reader.
    mark
        Writes that a step ended.
    """

    def __init__(self, reader: Any, mark: Callable[[str], None]) -> None:  # ruff: ignore[any-type]
        self.schema = reader.schema
        self._reader = reader
        self._mark = mark

    def __iter__(self) -> Iterator[object]:
        """Give the batches.

        Yields
        ------
        pa.RecordBatch
            Each batch.
        """
        for number, batch in enumerate(self._reader):
            if number == 0:
                self._mark("first batch")
            yield batch


def trace(mark: Callable[[str], None], httpfs: str) -> None:
    """Make the query process's module write when each of its steps ended.

    Parameters
    ----------
    mark
        Writes that a step ended.
    httpfs
        ``with``, or ``without`` to leave the extension and its settings out.
    """

    def after(function: Callable[..., Any], step: str) -> Callable[..., Any]:
        def timed(*args: Any, **kwargs: Any) -> Any:  # ruff: ignore[any-type]
            answer = function(*args, **kwargs)
            mark(step)
            return answer

        return timed

    configure, stream = query_child.configure, query_child._stream

    def configure_without(connection: object, request: Any) -> None:  # ruff: ignore[any-type]
        configure(WithoutHttpfs(connection), request)  # ty: ignore[invalid-argument-type]

    def timed_stream(reader: object, *args: Any) -> object:  # ruff: ignore[any-type]
        mark("planned")
        return stream(TimedReader(reader, mark), *args)  # ty: ignore[invalid-argument-type]

    query_child.Session.open = after(query_child.Session.open, "database opened")
    if httpfs == "without":
        query_child.load_httpfs = lambda connection, request: None
        query_child.configure = after(configure_without, "configured")
    else:
        query_child.load_httpfs = after(query_child.load_httpfs, "httpfs loaded")
        query_child.configure = after(configure, "configured")
    query_child._stream = timed_stream


def main() -> None:
    """Trace this query process and run it."""
    file = os.open(sys.argv[1], os.O_WRONLY | os.O_APPEND)

    def mark(step: str) -> None:
        os.write(file, f"{step}\t{time.monotonic()}\n".encode())

    os.write(file, f"python started\t{_BEGIN}\n".encode())
    mark("modules imported")
    trace(mark, sys.argv[2])
    query_child.run_cli()


if __name__ == "__main__":
    main()
