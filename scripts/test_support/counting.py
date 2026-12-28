"""Count what an operation costs: database statements, storage requests, files and bytes.

`recording` switches the counters on for a block and gives the `Recorder` that holds what they
saw. Nothing in the product knows of them: SQLAlchemy's own events report the statements, the
methods through which Lakana and pyiceberg reach the storage are wrapped for the length of the
block, and so is the hand-over to the query process. `CountingProxy` counts an object store's
requests on the wire, so it also sees the query process and every retry.

A count is kept by a key that names what it is and holds nothing that changes between two runs:
``SELECT environments`` or ``read metadata.json``, never an id or a path. Next to each count is
the line of Lakana that caused it, for the message of a failed check
(`scripts/counted_operations.py`).
"""

from __future__ import annotations

import contextlib
import functools
import http.client
import re
import sys
import threading
from collections import Counter, defaultdict
from collections.abc import Callable, Generator, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, cast
from unittest import mock

from fsspec.implementations.local import LocalFileSystem
from pyiceberg.io.pyarrow import PyArrowFile, PyArrowFileIO
from sqlalchemy import Engine, event

import lakana_worker.pipeline
import lakana_worker.query_process
from lakana_core.storage.fsspec_storage import FsspecStorage
from lakana_worker.query_process import QueryChild
from lakana_worker.query_protocol import Request

STATEMENTS = "statements"
COMMITS = "commits"
STORAGE = "storage"
BYTES = "bytes"
QUERY_PROCESS = "query process"
REQUESTS = "requests"
RESULT_READ = "query result read back"

_TABLES = re.compile(r'\b(?:FROM|JOIN|INTO|UPDATE)\s+"?([a-z_][a-z0-9_]*)"?', re.IGNORECASE)
_ROW_LOCK = re.compile(r"\bFOR (?:NO KEY )?(?:UPDATE|SHARE)\b.*", re.IGNORECASE | re.DOTALL)
_SOURCE = re.compile(r"/packages/[a-z-]+/src/(lakana.*)$")
_PLUMBING = ("lakana_core/db.py", "lakana_core/storage/fsspec_storage.py")
"""Modules every statement or request passes through: naming them says nothing."""


def statement_key(sql: str) -> str:
    """Name a statement by its verb and the tables it touches.

    Parameters
    ----------
    sql
        The statement as it is sent.

    Returns
    -------
    str
        For example ``SELECT principals, roles``: the tables in alphabetical order, each once.
    """
    verb = sql.split(None, 1)[0].upper()
    # ``DO UPDATE SET`` and ``IS NOT DISTINCT FROM NULL`` name no table, and the row lock is only
    # written on Postgres: the same statement has the same key on both databases.
    names = _TABLES.findall(_ROW_LOCK.sub("", sql))
    tables = sorted({name.lower() for name in names} - {"set", "null"})
    return f"{verb} {', '.join(tables)}".strip()


def object_kind(path: str) -> str:
    """Name the kind of object a path leads to, without its ids.

    Parameters
    ----------
    path
        A path or a key in the storage.

    Returns
    -------
    str
        ``metadata.json``, ``manifest list``, ``manifest``, ``data file``, ``query result``,
        ``task log`` or ``other``.
    """
    name = path.rsplit("/", 1)[-1]
    if name.endswith(".metadata.json"):
        return "metadata.json"
    if name.endswith(".avro"):
        return "manifest list" if name.startswith("snap-") else "manifest"
    if name.endswith(".parquet"):
        return "data file"
    if "_artifacts/queries/" in path:
        return "query result"
    return "other"


def _caller() -> str:
    """Name the line of Lakana that led here.

    Returns
    -------
    str
        ``file:line in function`` of the innermost frame of the product that is not plumbing.
    """
    frame = sys._getframe(1)
    while frame is not None:
        found = _SOURCE.search(frame.f_code.co_filename)
        if found is not None and found.group(1) not in _PLUMBING:
            return f"{found.group(1)}:{frame.f_lineno} in {frame.f_code.co_name}"
        frame = frame.f_back  # ty: ignore[invalid-assignment]
    return "outside Lakana's packages"


class Recorder:
    """What the counters saw, by group and key."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counts: defaultdict[str, Counter[str]] = defaultdict(Counter)
        self.sent_from: defaultdict[str, Counter[str]] = defaultdict(Counter)
        """For each key, the lines of Lakana that caused it, with how often each did."""

    def add(self, group: str, key: str, amount: int = 1, *, where: str | None = None) -> None:
        """Count something.

        Parameters
        ----------
        group
            One of this module's groups, such as `STATEMENTS`.
        key
            What it is.
        amount
            How much of it.
        where
            The line that caused it; `None` for what no single line causes.
        """
        with self._lock:
            self._counts[group][key] += amount
            if where is not None:
                self.sent_from[key][where] += 1

    def counts(self) -> dict[str, dict[str, int]]:
        """Give what was counted.

        Returns
        -------
        dict
            Group to key to count, both in alphabetical order; no key has the count 0.
        """
        with self._lock:
            return {
                group: {key: n for key, n in sorted(found.items()) if n}
                for group, found in sorted(self._counts.items())
                if any(found.values())
            }


@contextlib.contextmanager
def _statements(recorder: Recorder, engine: Engine) -> Generator[None]:
    """Count the statements and commits of an engine.

    Parameters
    ----------
    recorder
        Where they go.
    engine
        The engine of the server and of the worker.

    Yields
    ------
    None
        The block whose statements count.
    """

    def executed(
        connection: object, cursor: object, statement: str, *rest: object, **more: object
    ) -> None:
        recorder.add(STATEMENTS, statement_key(statement), where=_caller())

    def committed(connection: object) -> None:
        recorder.add(COMMITS, "COMMIT", where=_caller())

    event.listen(engine, "before_cursor_execute", executed)
    event.listen(engine, "commit", committed)
    try:
        yield
    finally:
        event.remove(engine, "before_cursor_execute", executed)
        event.remove(engine, "commit", committed)


def _wrapped(
    owner: type, name: str, seen: Callable[[Any, tuple[Any, ...], Any], Any]
) -> contextlib.AbstractContextManager[object]:
    """Replace a method by itself and a look at each call.

    Parameters
    ----------
    owner
        The class.
    name
        The method.
    seen
        Called with the object, the arguments and the answer; what it gives is the new answer.

    Returns
    -------
    context manager
        Replaces the method for the length of its block.
    """
    real = getattr(owner, name)

    @functools.wraps(real)
    def method(self: Any, *args: Any, **kwargs: Any) -> Any:  # ruff: ignore[any-type]
        return seen(self, args, real(self, *args, **kwargs))

    return cast("contextlib.AbstractContextManager[object]", mock.patch.object(owner, name, method))


_STORAGE_CALLS = {
    "read": "read",
    "read_end": "read",
    "read_chunks": "read",
    "open_write": "write",
    "delete": "delete",
    "exists": "look for",
    "list_objects": "list",
    "list_children": "list",
    "list_children_page": "list",
    "list": "list",
}
"""The methods of Lakana's storage that reach the store, and the verb each counts as."""


@contextlib.contextmanager
def _storage(recorder: Recorder) -> Generator[None]:
    """Count the calls to the storage by Lakana's own class and by pyiceberg's.

    A call is one operation on one object (or one listing), which on an object store is one
    request or a few; `CountingProxy` counts those.

    Parameters
    ----------
    recorder
        Where they go.

    Yields
    ------
    None
        The block whose calls count.
    """
    written: list[PyArrowFile] = []

    def lakana(verb: str, self: object, args: tuple[Any, ...], answer: Any) -> Any:  # ruff: ignore[any-type]
        kind = object_kind(args[0]) if verb != "list" else "a prefix"
        recorder.add(STORAGE, f"{verb} {kind}", where=_caller())
        if verb != "read" or kind != "query result":
            return answer
        if isinstance(answer, bytes):
            recorder.add(BYTES, RESULT_READ, len(answer))
            return answer
        return pieces(answer)

    def write(self: FsspecStorage, args: tuple[Any, ...], answer: None) -> None:
        # On local files `write` goes through `open_write`, which counts it.
        if not isinstance(self._fs, LocalFileSystem):
            lakana("write", self, args, answer)

    def pieces(chunks: Iterator[bytes]) -> Iterator[bytes]:
        for chunk in chunks:
            recorder.add(BYTES, RESULT_READ, len(chunk))
            yield chunk

    def iceberg(verb: str, self: PyArrowFile, args: object, answer: object) -> object:
        kind = object_kind(self.location)
        recorder.add(STORAGE, f"{verb} {kind}", where=_caller())
        if verb == "write" and kind == "data file":
            written.append(self)
        return answer

    def removed(self: object, args: tuple[Any, ...], answer: object) -> object:
        recorder.add(STORAGE, f"delete {object_kind(str(args[0]))}", where=_caller())
        return answer

    with contextlib.ExitStack() as stack:
        for name, verb in _STORAGE_CALLS.items():
            stack.enter_context(_wrapped(FsspecStorage, name, functools.partial(lakana, verb)))
        stack.enter_context(_wrapped(FsspecStorage, "write", write))
        for name, verb in {
            "open": "read",
            "create": "write",
            "exists": "look for",
            "__len__": "look for",
        }.items():
            stack.enter_context(_wrapped(PyArrowFile, name, functools.partial(iceberg, verb)))
        stack.enter_context(_wrapped(PyArrowFileIO, "delete", removed))
        yield
    for file in written:
        recorder.add(BYTES, "data files written", len(file.to_input_file()))


@contextlib.contextmanager
def _query_processes(recorder: Recorder) -> Generator[None]:
    """Count the query processes, the files each is handed and the bytes each sends back.

    Parameters
    ----------
    recorder
        Where they go.

    Yields
    ------
    None
        The block whose query processes count.
    """
    encode = lakana_worker.query_process.encode_request

    def handed(request: Request) -> bytes:
        recorder.add(QUERY_PROCESS, f"started to {request.mode}")
        files = sum(len(value) for value in request.parameters.values() if isinstance(value, list))
        recorder.add(QUERY_PROCESS, "data files handed over", files)
        return encode(request)

    def received(self: object, args: object, answer: bytes) -> bytes:
        recorder.add(BYTES, "sent by the query process", len(answer))
        return answer

    def closed(self: QueryChild, args: object, answer: object) -> object:
        recorder.add(BYTES, "read by the query process", self.resources.bytes_read or 0)
        return answer

    stored = lakana_worker.pipeline._store_result

    def store(*args: Any) -> int:  # ruff: ignore[any-type]
        size = stored(*args)
        recorder.add(BYTES, "query result stored", size)
        return size

    with (
        mock.patch.object(lakana_worker.query_process, "encode_request", handed),
        mock.patch.object(lakana_worker.pipeline, "_store_result", store),
        _wrapped(QueryChild, "read", received),
        _wrapped(QueryChild, "__exit__", closed),
        # The worker looks for a cancel twice a second while a query runs, so a slow machine
        # would count more statements: only the first look, which every query has, is left.
        mock.patch.object(lakana_worker.pipeline, "_CANCEL_POLL_SECONDS", 3600.0),
    ):
        yield


@contextlib.contextmanager
def recording(engine: Engine) -> Generator[Recorder]:
    """Count everything Lakana does in a block.

    Parameters
    ----------
    engine
        The metadata database's engine, which the server and the worker must share.

    Yields
    ------
    Recorder
        Fills while the block runs.
    """
    recorder = Recorder()
    with _statements(recorder, engine), _storage(recorder), _query_processes(recorder):
        yield recorder


_HOP_BY_HOP = {"connection", "transfer-encoding", "keep-alive", "content-length"}


def _sender(agent: str) -> str:
    """Name who sent a request to the object store.

    Parameters
    ----------
    agent
        The ``User-Agent`` header.

    Returns
    -------
    str
        ``query process`` (DuckDB), ``pyiceberg`` (Arrow's S3 client) or ``Lakana`` (s3fs).
    """
    agent = agent.lower()
    if "duckdb" in agent or not agent:
        return "query process"
    return "pyiceberg" if "aws-sdk-cpp" in agent else "Lakana"


class CountingProxy:
    """An HTTP server on 127.0.0.1 that passes requests on to an object store and counts them.

    The store checks signatures against the ``Host`` header, which is passed on as it came, so
    the address of the proxy is simply the endpoint of the environment's storage. A request
    counts by its method, the kind of object and its sender; the bytes of data files and query
    results count too, those of metadata do not: they hold ids and times whose length varies.

    Parameters
    ----------
    upstream
        ``host:port`` of the store.
    """

    def __init__(self, upstream: str) -> None:
        self.recorder: Recorder | None = None
        """Where requests count; `None` lets them pass uncounted."""
        proxy = self

        class Handler(BaseHTTPRequestHandler):
            """Passes one connection's requests on."""

            protocol_version = "HTTP/1.1"
            disable_nagle_algorithm = True
            wbufsize = -1

            def setup(self) -> None:
                super().setup()
                self.store = http.client.HTTPConnection(upstream, timeout=60)

            def finish(self) -> None:
                self.store.close()
                super().finish()

            def log_message(self, format: str, *args: object) -> None:
                """Stay silent."""

            def handle_expect_100(self) -> bool:
                """Tell a client that asked first to send its body.

                Returns
                -------
                bool
                    Always `True`: the request goes on.
                """
                answer = super().handle_expect_100()
                self.wfile.flush()
                return answer

            def framed(self) -> bytes:
                """Read a body sent in chunks (Arrow's client does), framing included.

                Returns
                -------
                bytes
                    The body as it came; empty when it is not sent in chunks.
                """
                if self.headers.get("Transfer-Encoding", "").lower() != "chunked":
                    return b""
                read = []
                size = -1
                while size != 0:
                    line = self.rfile.readline()
                    size = int(line.split(b";")[0], 16)
                    read += [line, self.rfile.read(size + 2)]
                return b"".join(read)

            def pass_on(self) -> None:
                """Send the request to the store and its answer back."""
                body = self.framed() or self.rfile.read(
                    int(self.headers.get("Content-Length") or 0)
                )
                self.store.putrequest(
                    self.command, self.path, skip_host=True, skip_accept_encoding=True
                )
                for name, value in self.headers.items():
                    self.store.putheader(name, value)
                self.store.endheaders(body or None)
                answer = self.store.getresponse()
                content = answer.read()
                proxy.count(self.command, self.path, self.headers["User-Agent"], body, content)
                self.send_response_only(answer.status, answer.reason)
                for name, value in answer.getheaders():
                    if name.lower() not in _HOP_BY_HOP:
                        self.send_header(name, value)
                size = answer.getheader("Content-Length") if self.command == "HEAD" else None
                self.send_header("Content-Length", size or str(len(content)))
                self.end_headers()
                self.wfile.write(content)
                self.wfile.flush()

            do_GET = do_HEAD = do_PUT = do_POST = do_DELETE = pass_on

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.endpoint = f"http://127.0.0.1:{self._server.server_port}"
        """The address to give Lakana in place of the store's."""

    def count(self, method: str, path: str, agent: str | None, sent: bytes, got: bytes) -> None:
        """Count one request.

        Parameters
        ----------
        method
            The HTTP method.
        path
            The request's path and query string.
        agent
            The ``User-Agent`` header.
        sent
            The request's body.
        got
            The answer's body.
        """
        recorder = self.recorder
        if recorder is None:
            return
        name, _, query = path.partition("?")
        kind = "a prefix" if "list-type=" in query else object_kind(name)
        recorder.add(REQUESTS, f"{method} {kind} by {_sender(agent or '')}")
        if kind in ("data file", "query result") and method in ("GET", "PUT"):
            recorder.add(BYTES, f"{method} {kind}", len(got if method == "GET" else sent))

    @contextlib.contextmanager
    def counting(self) -> Generator[Recorder]:
        """Count the requests of a block.

        Yields
        ------
        Recorder
            Fills while the block runs.
        """
        self.recorder = Recorder()
        try:
            yield self.recorder
        finally:
            self.recorder = None

    def __enter__(self) -> CountingProxy:
        """Start serving.

        Returns
        -------
        CountingProxy
            This proxy.
        """
        threading.Thread(target=self._server.serve_forever, args=(0.02,), daemon=True).start()
        return self

    def __exit__(self, *exc: object) -> None:
        """Stop serving.

        Parameters
        ----------
        *exc
            How the block ended.
        """
        self._server.shutdown()
        self._server.server_close()
