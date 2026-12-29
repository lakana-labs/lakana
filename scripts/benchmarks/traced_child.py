"""The query process with a clock: runs the real one and writes when each of its steps ended.

``traced_worker`` starts it in place of ``-m lakana_worker.query_child``, with the trace file and
whether to load httpfs: ``as needed`` like the product, or always ``with`` or ``without`` it, which
only the benchmark can ask for. The check of the extension's signature is never changed.
"""

import time

_BEGIN = time.monotonic()

import os  # ruff: ignore[module-import-not-at-top-of-file] -- the clock starts first
import sys  # ruff: ignore[module-import-not-at-top-of-file]
from collections.abc import Callable, Iterator  # ruff: ignore[module-import-not-at-top-of-file]
from typing import Any  # ruff: ignore[module-import-not-at-top-of-file]

from lakana_worker import query_child  # ruff: ignore[module-import-not-at-top-of-file]
from lakana_worker.query_protocol import Request  # ruff: ignore[module-import-not-at-top-of-file]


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
        ``as needed``, or ``with`` or ``without`` whatever the query reads.
    """

    def after(function: Callable[..., Any], step: str) -> Callable[..., Any]:
        def timed(*args: Any, **kwargs: Any) -> Any:  # ruff: ignore[any-type]
            answer = function(*args, **kwargs)
            mark(step)
            return answer

        return timed

    needed, stream = query_child.reads_remote_files, query_child._stream

    def reads_remote_files(request: Request) -> bool:
        load = needed(request) if httpfs == "as needed" else httpfs == "with"
        if not load:
            mark("httpfs loaded")  # nothing to load: the step takes no time
        return load

    def timed_stream(reader: object, *args: Any) -> object:  # ruff: ignore[any-type]
        mark("planned")
        return stream(TimedReader(reader, mark), *args)  # ty: ignore[invalid-argument-type]

    query_child.Session.open = after(query_child.Session.open, "database opened")
    query_child.reads_remote_files = reads_remote_files
    query_child.load_httpfs = after(query_child.load_httpfs, "httpfs loaded")
    query_child.configure = after(query_child.configure, "configured")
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
