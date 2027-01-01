"""Run rewritten queries, each in a process of its own.

The worker's own process opens no DuckDB connection. Every statement runs in a query child
(`lakana_worker.query_child`), started and stopped by `lakana_worker.query_process`; this
module is the worker-facing API on top of both: what a query is given, which limits apply, and
which error each end of a child becomes.

Isolation is what remains once the query has been rewritten
(`lakana_core.query_rewrite.rewrite_query`) to read only the URLs the catalog resolved: the
child holds no credential (its request carries presigned URLs and nothing else, its environment
is built from scratch), and its connection is configured as `lakana_worker.query_child.configure`
documents: in allow-list mode, opening only the locations of the tables the query reads. A
process boundary, not a sandbox: the child runs as the worker's user.

A query is stopped for four reasons, always by "ask, wait `kill_grace_seconds`, kill": its
time limit, the cancel event of the task run it executes for (`cancellation`), a cancel request
on the query run (`cancel_requests`), and the worker's drain (`install_drain`). The memory
watchdog kills without asking (`lakana_worker.memory`). The time limit is therefore hard;
DuckDB's `memory_limit` stays what it was, a target inside the child.

A result is complete only when the batch iterator the supervisor hands out has ended normally:
the child's exit status was 0 and its stream carried the end marker. Batches arrive before
that proof, so a caller stores a read's result or commits a write only after the iterator has
ended, and never when the block is left earlier (`execute_query` and `describe_query` do so by
construction; the write path's core writer consumes the iterator before it commits).

What the time limit and the other reasons cover is the query, including the time the worker
spends between two batches: they are noticed on every read of the child's stream, and the read
that ends the stream evaluates them one last time. Once the last batch has been handed over and
the stream has ended normally, storing the result or committing the write is not interrupted.

A read that ran out of memory, or of room for its temporary files, is run once more from the
start with `SECOND_TRY_THREADS` threads (`_with_a_second_try`), in a process of its own and
within the same time limit. A write never is.
"""

from __future__ import annotations

import logging
import math
import os
import tempfile
import threading
import time
from collections.abc import Callable, Generator, Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import TypeVar, cast

import pyarrow as pa

from lakana_core.batches import PART_MAX_BYTES
from lakana_core.config import QueryLimitsConfig, query_memory
from lakana_core.errors import ValidationError, forget_frames
from lakana_core.result_size import MAX_SCHEMA_BYTES, decoded_size, schema_too_large
from lakana_worker import query_process
from lakana_worker.ca_bundle import query_ca_bundle
from lakana_worker.query_process import ChildFailed, StopReason, Stops
from lakana_worker.query_protocol import (
    BIND,
    CHECK,
    DESCRIBE,
    DISK_ERROR,
    EXTENSION_SOURCE_DUCKDB,
    INTERNAL,
    INVALID,
    MAX_REQUEST_BYTES,
    MEMORY_LIMIT_ADVICE,
    OUT_OF_MEMORY,
    READ,
    STORE_CERTIFICATE_UNVERIFIED,
    TRANSIENT,
    WRITE,
    ParameterValue,
    Request,
    encode_request,
)
from lakana_worker.resources import current_collector
from lakana_worker.spill import Grant, Scratch, size_in_bytes, spill_prefix

__all__ = ["MEMORY_LIMIT_ADVICE"]

logger = logging.getLogger(__name__)

_FETCH_BATCH_ROWS = 2048
"""Rows per fetched Arrow batch — DuckDB's own vector size.

Caps are checked by the worker on the batches as they arrive, so a result can overshoot
a cap by at most one batch before failing: at most 2048 rows over `max_result_rows`, and at
most 2048 rows' worth of the query's largest value over `max_result_bytes`.
A larger batch size would raise that residual — a single 65,536-row batch of
wide values was measured overshooting a 1,000,000-byte `max_result_bytes` by
roughly 1.3 GB of RSS before the check ran — so this stays at DuckDB's own
per-batch granularity rather than trading a bigger residual for fewer,
cheaper checks."""

_WRITE_FETCH_BATCH_ROWS = 65_536
"""Rows per fetched batch for a write stream.

No result cap is checked between a write's batches (writes are bounded by
`max_write_rows`, counted by the core writer), so the batch size only trades
per-batch Python overhead against one batch's memory."""


_CHECK_TIMEOUT_SECONDS = 60.0
"""The time limit of the start-up check's child."""

CANCELLED_MESSAGE = "The query was cancelled."
"""`QueryCancelled`'s message."""

DRAIN_MESSAGE = "The query was stopped because the worker is shutting down. Run it again."
"""The message of a query that the worker's drain stopped."""

WORKER_STALE_MESSAGE = (
    "The worker running this query lost its connection to the database and stopped the query. "
    "Run it again."
)
"""The message of a query that the worker stopped because its heartbeat was a lease old."""

KILLED_SUFFIX = (
    " The query did not stop when asked and was ended after the grace period "
    "({grace:g} s, LAKANA_QUERY_LIMITS__KILL_GRACE_SECONDS)."
)
"""Added to a time-limit or cancel message when the child had to be killed."""

INTERNAL_ADVICE = (
    "Run the query again; if it fails the same way, tell the operator: the worker's log has the "
    "details."
)
"""Added to the message of an unexpected error in the query process."""

BROKEN_MESSAGE = (
    "Query failed: the query process ended without a complete result (exit status {status}). "
    "Nothing was stored. Run the query again; if it fails the same way, tell the operator: "
    "the worker's log has the details."
)
"""A child that delivered no complete result and gave no reason."""

KILLED_FROM_OUTSIDE_MESSAGE = (
    "Query failed: the query process was ended from outside the worker (signal {signal}). "
    "Nothing was stored. If the machine or the container ran out of memory, the kernel ends "
    "the largest process: read or compute less (filter or aggregate earlier, or select fewer "
    "columns), or give the worker more memory. Otherwise run the query again."
)
"""A child that a signal ended and the worker did not send."""

NOT_STARTED_MESSAGE = (
    "Query failed: the worker could not start the query's process. This is a problem with the "
    "worker's installation, not with the query: tell the operator; the worker's log has the "
    "details."
)
"""A child that could not be started at all."""

REQUEST_TOO_LARGE_MESSAGE = (
    "Query refused: it would read {files:,} data files, and the request the query process "
    "needs for them is {size} MiB, over its limit of {limit} MiB. Write the table "
    "again with `replace` (for example `lakana sql ... --into <table> --mode replace`) so that "
    "its data lands in fewer, larger files."
)
"""A query over so many files that its request would not fit the child's limit."""

REQUEST_TOO_LARGE_NO_FILES_MESSAGE = (
    "Query refused: the request the query process needs for it is {size} MiB, over its limit of "
    "{limit} MiB. Shorten the statement; load the data it carries into a table and query that "
    "instead."
)
"""A request over the child's limit that holds no file list (a large statement)."""

CHECK_TIMEOUT_MESSAGE = (
    "The worker cannot run queries: its start-up check in a query process did not answer "
    "within {seconds:g} s. Check that the machine is not out of memory or processor time, that "
    "the worker's Python environment is complete (the duckdb and pyarrow packages) and that its "
    "temp directory is writable."
)
"""The start-up check ran into its own time limit."""

_CANCEL: ContextVar[threading.Event | None] = ContextVar("lakana_query_cancel", default=None)
"""The cancellation event of the task run executing in this context, if any."""

_CANCEL_REQUESTED: ContextVar[Callable[[], bool] | None] = ContextVar(
    "lakana_query_cancel_requested", default=None
)
"""Says whether a cancel request was recorded for the query run executing in this context."""

_DRAINING: Callable[[], bool] | None = None
"""Says whether the worker's drain grace is over; set once by `install_drain`."""

_WORKER_STALE: Callable[[], bool] | None = None
"""Says whether the worker's heartbeat is a lease old; set once by `install_heartbeat`."""

_EXTENSION_SOURCE = EXTENSION_SOURCE_DUCKDB
"""Where query children get DuckDB's ``httpfs`` from; set once by `install_extension_source`."""

_SCRATCH: Scratch | None = None
"""Where queries may spill whatever the storage is; set once by `install_scratch`."""

_ARGV: Sequence[str] | None = None
"""The command that starts a query child; `None` is the real one. Tests start a scripted one."""


class QueryTimeout(ValidationError):
    """The time limit (`timeout_seconds`) stopped the query."""


class QueryCancelled(ValidationError):
    """A cancellation stopped the query: a cancel of its run, a lost lease or a drain."""


class QueryCancelRequested(QueryCancelled):
    """`POST .../queries/{id}/cancel` stopped the query."""


class ResultTooLarge(ValidationError):
    """The result went over `max_result_rows` or `max_result_bytes`."""


class TransientQueryError(ValidationError):
    """Storage or network failed, or the process was ended from outside: a retry may succeed."""


class WorkerStaleQuery(TransientQueryError):
    """The worker could not write its heartbeat for a lease and stopped the query.

    Recorded with the cause `worker_lost`, the cause the scheduler gives a run whose worker is
    gone: one event, one cause, whoever writes first. A task's query is tried again.
    """


class OutOfMemoryQuery(ValidationError):
    """DuckDB ran out of memory, or the memory watchdog stopped the query."""


class MemoryStopQuery(OutOfMemoryQuery):
    """The memory watchdog stopped the query: Lakana's own wording, with no engine output."""


class DiskErrorQuery(OutOfMemoryQuery):
    """The query needed its disk for temporary files, and that disk could not be used."""


class DuckDBInternalError(ValidationError):
    """DuckDB or the query process failed on its own, not on the query."""


_KINDS: dict[str, type[ValidationError]] = {
    INVALID: ValidationError,
    TRANSIENT: TransientQueryError,
    OUT_OF_MEMORY: OutOfMemoryQuery,
    INTERNAL: DuckDBInternalError,
}
"""The error type of each kind of error document a child writes (`interrupted` has none)."""


@contextmanager
def cancellation(event: threading.Event) -> Generator[None, None, None]:
    """Stop every query started in this block once `event` is set.

    The event is read when a query starts, from a context variable, so the task runner sets it
    around `run_one` without threading it through the pipeline. The query child is asked to
    stop and, `kill_grace_seconds` later, killed.

    Parameters
    ----------
    event
        Set by the lease keeper on cancel, lost lease or drain.

    Yields
    ------
    None
        Nothing; the block runs with the event installed.
    """
    token = _CANCEL.set(event)
    try:
        yield
    finally:
        _CANCEL.reset(token)


@contextmanager
def cancel_requests(requested: Callable[[], bool]) -> Generator[None, None, None]:
    """Stop every query started in this block once `requested` says so.

    Parameters
    ----------
    requested
        Says whether a cancel request was recorded for the query run; asked about once a
        second while the query runs.

    Yields
    ------
    None
        Nothing; the block runs with the callable installed.
    """
    token = _CANCEL_REQUESTED.set(requested)
    try:
        yield
    finally:
        _CANCEL_REQUESTED.reset(token)


def install_extension_source(source: str) -> None:
    """Tell every query child where DuckDB may get its ``httpfs`` extension from.

    Parameters
    ----------
    source
        ``duckdb`` (DuckDB's own extension server, the default) or ``none`` (never download), as
        `lakana_core.config.parse_extension_source` returns it. A mirror URL is not supported.
    """
    global _EXTENSION_SOURCE
    _EXTENSION_SOURCE = source


def install_scratch(scratch: Scratch | None) -> None:
    """Set where queries keep their temporary files (`LAKANA_QUERY_LIMITS__TEMP_DIRECTORY`).

    Parameters
    ----------
    scratch
        The worker's scratch directory, or `None` for none.
    """
    global _SCRATCH
    _SCRATCH = scratch


@contextmanager
def _granted(mode: str, spill: bool, limits: QueryLimitsConfig) -> Generator[Grant, None, None]:
    """Decide whether and how much a statement may spill.

    Parameters
    ----------
    mode
        The child's mode. Only a read and a write compute anything that could spill.
    spill
        Whether the caller allows it without a scratch directory (local ``file://`` storage).
    limits
        Supplies `max_temp_directory_size`.

    Yields
    ------
    Grant
        What it may write; a scratch directory's grant counts until the block ends.
    """
    if _SCRATCH is None or mode not in (READ, WRITE):
        yield Grant(limits.max_temp_directory_size, spill, low_disk=False)
        return
    with _SCRATCH.grant(limits.max_temp_directory_size) as grant:
        yield grant


def install_drain(event: threading.Event, grace_seconds: float) -> None:
    """Stop running queries once the worker has been draining for `grace_seconds`.

    Parameters
    ----------
    event
        Set when the worker is told to shut down.
    grace_seconds
        How long a running query may go on after that; then it is asked to stop and, after
        `kill_grace_seconds`, killed.

    Notes
    -----
    Only an ad-hoc query is stopped this way. A query that runs for a task run (inside
    `cancellation`) is stopped by the task's lease keeper, which releases the task after the
    same grace; stopping the query first would cancel the task instead of releasing it.
    """
    since: list[float] = []

    def draining() -> bool:
        """Say whether the drain grace is over.

        Returns
        -------
        bool
            Whether the worker is draining and has been for `grace_seconds`.
        """
        if not event.is_set():
            return False
        if not since:
            since.append(time.monotonic())
        return time.monotonic() - since[0] >= grace_seconds

    global _DRAINING
    _DRAINING = draining


def install_heartbeat(stale: Callable[[], bool]) -> None:
    """Stop running queries once the worker's heartbeat is a lease old.

    Parameters
    ----------
    stale
        Says whether the worker could not write its heartbeat for a lease
        (`WorkerHeartbeat.stale`); answered from memory, because the supervisor asks it while it
        reads a result.

    Notes
    -----
    Every query is stopped this way, a task's too (unlike the drain): a worker that cannot
    reach the database can no longer renew the task's lease either, so the task is going to
    be reclaimed.
    """
    global _WORKER_STALE
    _WORKER_STALE = stale


def timeout_error(limits: QueryLimitsConfig, *, writing: bool, killed: bool) -> QueryTimeout:
    """Build the time-limit error.

    Parameters
    ----------
    limits
        Supplies `timeout_seconds` and `kill_grace_seconds`.
    writing
        The run streams a write, so the message says storage time counts.
    killed
        The child did not stop when asked and was killed after the grace period.

    Returns
    -------
    QueryTimeout
        The error, with a hint fitting the kind of run.
    """
    hint = (
        "Writing to storage counts toward the limit, so a slow store can trip it; "
        "reduce the data written, or ask the operator to raise "
        if writing
        else "Aggregate or filter earlier, add a LIMIT, or ask the operator to raise "
    )
    message = (
        f"Query exceeded the time limit ({limits.timeout_seconds:g} s). "
        f"{hint}LAKANA_QUERY_LIMITS__TIMEOUT_SECONDS."
    )
    if killed:
        message += KILLED_SUFFIX.format(grace=limits.kill_grace_seconds)
    return QueryTimeout(message)


def _translate(failed: ChildFailed, limits: QueryLimitsConfig, writing: bool) -> ValidationError:
    """Turn the end of a query child into the error the pipeline records.

    The worker's stop reason wins over whatever the child reported. A child that did not
    stop when asked is named in the worker's log, and in the message where the user asked
    for the stop or set the limit (a time limit, a cancel request). A signal ends a child
    "from outside" only when the supervisor did not send it itself.

    Parameters
    ----------
    failed
        How the child ended.
    limits
        Supplies `timeout_seconds` and `kill_grace_seconds` for the messages.
    writing
        The run streams a write.

    Returns
    -------
    ValidationError
        The error to raise: one of this module's types, or a plain `ValidationError` for an
        error about the query.
    """
    grace = limits.kill_grace_seconds
    if failed.killed and failed.stop is not None and failed.stop is not StopReason.OUT_OF_MEMORY:
        logger.warning(
            "A query did not stop when asked (%s) and was ended after the grace period of "
            "%g s (LAKANA_QUERY_LIMITS__KILL_GRACE_SECONDS).",
            failed.stop.value,
            grace,
        )
    if failed.stop is StopReason.TIMEOUT:
        return timeout_error(limits, writing=writing, killed=failed.killed)
    if failed.stop is StopReason.CANCEL_REQUEST:
        suffix = KILLED_SUFFIX.format(grace=grace) if failed.killed else ""
        return QueryCancelRequested(CANCELLED_MESSAGE + suffix)
    if failed.stop is StopReason.CANCEL_EVENT:
        return QueryCancelled(CANCELLED_MESSAGE)
    if failed.stop is StopReason.DRAIN:
        return QueryCancelled(DRAIN_MESSAGE)
    if failed.stop is StopReason.WORKER_STALE:
        return WorkerStaleQuery(WORKER_STALE_MESSAGE)
    if failed.stop is StopReason.OUT_OF_MEMORY:
        return MemoryStopQuery(
            failed.detail or "Query failed: the worker ran out of memory and stopped the query."
        )
    if failed.error is not None and failed.error.kind in _KINDS:
        message = failed.error.message
        if failed.error.kind == INTERNAL and not message.startswith(STORE_CERTIFICATE_UNVERIFIED):
            message = f"{message} {INTERNAL_ADVICE}"
        if failed.error.kind == OUT_OF_MEMORY and message.startswith(DISK_ERROR):
            return DiskErrorQuery(message)
        return _KINDS[failed.error.kind](message)
    if failed.returncode is None:
        logger.error("The worker could not start a query process: %a", failed.detail)
        return DuckDBInternalError(NOT_STARTED_MESSAGE)
    if failed.returncode < 0 and not failed.own_kill:
        return TransientQueryError(KILLED_FROM_OUTSIDE_MESSAGE.format(signal=-failed.returncode))
    return DuckDBInternalError(BROKEN_MESSAGE.format(status=failed.returncode))


class _Translated(Iterator[pa.RecordBatch]):
    """Iterate a child's batches, raising the pipeline's errors instead of `ChildFailed`.

    After a failure every further read raises the same error again: an iterator that answered
    `StopIteration` once its error was caught would look like a result that ended normally.

    Parameters
    ----------
    batches
        The supervisor's batches; they end normally only for a complete result.
    limits
        As for `_translate`.
    writing
        As for `_translate`.
    """

    def __init__(
        self, batches: Iterator[pa.RecordBatch], limits: QueryLimitsConfig, writing: bool
    ) -> None:
        self._batches = batches
        self._limits = limits
        self._writing = writing
        self._error: ValidationError | None = None

    def __next__(self) -> pa.RecordBatch:
        """Return the next batch.

        Returns
        -------
        pa.RecordBatch
            The next batch.

        Raises
        ------
        StopIteration
            After the last batch of a result the supervisor proved complete.
        ValidationError
            If the child failed, as `_translate` words it; the same error on every later call.
        """
        if self._error is not None:
            raise self._error
        try:
            return next(self._batches)
        except ChildFailed as failed:
            self._error = _translate(failed, self._limits, self._writing)
            raise self._error from failed


def _refuse_a_request_the_child_cannot_read(request: Request) -> None:
    """Refuse a request over the child's limit before a process is started.

    Parameters
    ----------
    request
        The request, with a temp directory of the length the real one will have.

    Raises
    ------
    ValidationError
        If the encoded request is over `MAX_REQUEST_BYTES`. The message names the number of
        data files in it and what to do (or, without a file list, that the statement is
        large); the child's own check stays as the second line.
    TypeError
        If a bound value has a type the child cannot take (`encode_request`).
    """
    size = len(encode_request(request))
    if size > MAX_REQUEST_BYTES:
        files = sum(len(v) for v in request.parameters.values() if isinstance(v, list))
        template = REQUEST_TOO_LARGE_MESSAGE if files else REQUEST_TOO_LARGE_NO_FILES_MESSAGE
        raise ValidationError(
            template.format(files=files, size=-(-size // 2**20), limit=MAX_REQUEST_BYTES // 2**20)
        )


@contextmanager
def _child(
    mode: str,
    sql: str,
    named: dict[str, object] | None,
    *,
    read_prefixes: Sequence[str],
    spill: bool,
    limits: QueryLimitsConfig,
    batch_rows: int,
    writing: bool = False,
    timeout_seconds: float | None = None,
) -> Generator[tuple[pa.Schema, Iterator[pa.RecordBatch]], None, None]:
    """Run one statement in a query child and stream its result.

    Parameters
    ----------
    mode
        The child's mode (`READ`, `WRITE`, `DESCRIBE`, `BIND` or `CHECK`).
    sql
        The rewritten SQL.
    named
        The values bound by name, or `None`.
    read_prefixes
        The locations the statement may open (see `execute_query`).
    spill
        Whether DuckDB may spill to the child's private temp directory.
    limits
        Supplies the limits the child is given and the time limit and grace the worker applies.
    batch_rows
        Rows per Arrow batch.
    writing
        The run streams a write.
    timeout_seconds
        The time limit if it is not `limits.timeout_seconds`.

    Yields
    ------
    tuple of (pa.Schema, Iterator of pa.RecordBatch)
        The result's schema and its batches. The batches end normally only for a result the
        supervisor proved complete.

    Raises
    ------
    ValidationError
        If the child cannot be started or fails before its schema, or a value cannot be sent
        to it.
    TypeError
        If starting the child raises a `TypeError` that is not about a query parameter.
    ResultTooLarge
        If the names and types of the result's columns pass `MAX_SCHEMA_BYTES`.
    """

    def make_request(temp_directory: str) -> Request:
        """Build the child's request from its private temp directory.

        Parameters
        ----------
        temp_directory
            The directory the child may spill into.

        Returns
        -------
        Request
            The request.
        """
        return Request(
            mode=mode,
            sql=sql,
            # `encode_request` refuses a value of any other type, by the parameter's name.
            parameters=cast("Mapping[str, ParameterValue]", named or {}),
            read_prefixes=tuple(read_prefixes),
            ca_bundle=query_ca_bundle(),
            spill=grant.spill,
            # The worker's start resolves `auto` with its own limit; without one it is 1GB.
            memory_limit=query_memory(limits.memory_limit, None),
            threads=limits.threads,
            temp_directory=temp_directory,
            max_temp_directory_size=grant.size,
            batch_rows=batch_rows,
            extension_directory=query_process.extension_directory(),
            parent_pid=os.getpid(),
            extension_source=_EXTENSION_SOURCE,
            low_disk=grant.low_disk,
        )

    cancel_event = _CANCEL.get()
    stops = Stops(
        cancel_event=cancel_event,
        cancel_requested=_CANCEL_REQUESTED.get(),
        # A task's query is released at drain by its lease keeper, not stopped here.
        draining=_DRAINING if cancel_event is None else None,
        worker_stale=_WORKER_STALE,
    )
    with ExitStack() as stack:
        grant = stack.enter_context(_granted(mode, spill, limits))
        # Without room on the scratch disk the query runs beside it: one that fits in memory
        # never fails because that disk is full.
        prefix = spill_prefix()
        if _SCRATCH is not None and grant.spill and mode in (READ, WRITE):
            prefix = str(_SCRATCH.path / prefix)
        try:
            _refuse_a_request_the_child_cannot_read(
                make_request(str(Path(tempfile.gettempdir(), prefix + "x" * 8, "tmp")))
            )
            schema, batches = stack.enter_context(
                query_process.run(
                    make_request,
                    timeout_seconds=(
                        limits.timeout_seconds if timeout_seconds is None else timeout_seconds
                    ),
                    kill_grace_seconds=limits.kill_grace_seconds,
                    stops=stops,
                    argv=_ARGV,
                    directory_prefix=prefix,
                )
            )
        except ChildFailed as failed:
            error = _translate(failed, limits, writing)
            raise error from failed
        except TypeError as exc:
            if str(exc).startswith("Query parameter "):
                raise ValidationError(str(exc)) from exc
            raise
        _refuse_large_schema(schema)
        yield schema, _Translated(batches, limits, writing)


SECOND_TRY_THREADS = 2
"""The threads of the second try of a read that ran out of memory.

DuckDB lets the table of a `GROUP BY` grow for as long as it fits when it has one or two threads.
With more, a thread whose table is full may begin a new one and keep the same group again and
again, which can take many times the memory.
"""

_clock: Callable[[], float] = time.monotonic
"""The clock the time left for a second try is read from; tests replace it."""

_Read = TypeVar("_Read")


MIN_ADDRESS_SECONDS = 300
"""The shortest validity of a signed file address, however short the query's time limit is."""

MAX_ADDRESS_SECONDS = 7 * 24 * 60 * 60
"""The longest, a limit of Lakana's own; a version 4 signature of S3 allows no more either."""

_ADDRESS_MARGIN_SECONDS = 60
"""Added for the time between signing the addresses and the start of the query's process, when its
time limit begins to count: the rest of the tables are resolved and the statement is rewritten. It
is an estimate, not a bound: if that takes longer, the first table's addresses can end before a
query that runs to its limit does."""


def signed_address_seconds(limits: QueryLimitsConfig) -> int:
    """Say how long the signed addresses of a query's files must stay valid.

    DuckDB opens a file when it gets to it, which can be near the end of a long query, and a second
    try reads with the addresses of the first. So they last as long as the query may run.

    Parameters
    ----------
    limits
        The limits the query runs under; `timeout_seconds` covers both tries together.

    Returns
    -------
    int
        The time limit, the kill grace and a margin, in whole seconds; at least
        `MIN_ADDRESS_SECONDS` and at most `MAX_ADDRESS_SECONDS`.
    """
    needed = limits.timeout_seconds + limits.kill_grace_seconds + _ADDRESS_MARGIN_SECONDS
    return math.ceil(min(MAX_ADDRESS_SECONDS, max(MIN_ADDRESS_SECONDS, needed)))


def _with_a_second_try(
    read: Callable[[QueryLimitsConfig, float], _Read],
    limits: QueryLimitsConfig,
    *,
    handed_over: Callable[[], bool] = lambda: False,
) -> _Read:
    """Run a read, and once more with two threads if it ran out of memory or temporary disk.

    Both tries run the same statement with the same values and prefixes: who may read what, and
    which snapshot, was decided before the first, as for a query that takes as long as both. The
    first try's process and its temporary files are gone before the second starts. The signed
    addresses of the files are those of the first try as well; they stay valid for the time limit,
    which counts both tries (`signed_address_seconds`).

    There is no second try for a query the memory watchdog stopped (the worker as a whole was
    short of memory) or whose disk is broken, nor when less time is left than the first try took.

    Parameters
    ----------
    read
        Runs the whole read in a child of its own, given the limits and its time limit in seconds.
    limits
        The limits; the second try's differ in `threads` alone.
    handed_over
        Says whether anything of the result has left this module; then the read is not repeated.

    Returns
    -------
    object
        What `read` returned.

    Raises
    ------
    OutOfMemoryQuery
        If the read ran out of memory or disk and is not repeated, or did so again.
    ValidationError
        Whatever else the last try raised.
    """
    started = _clock()
    try:
        return read(limits, limits.timeout_seconds)
    except OutOfMemoryQuery as exc:
        took = _clock() - started
        left = limits.timeout_seconds - took
        if (
            isinstance(exc, (MemoryStopQuery, DiskErrorQuery))
            or limits.threads <= SECOND_TRY_THREADS
            or left < took
            or handed_over()
        ):
            raise
        # What the first try had read of its result would otherwise stay until the garbage
        # collector finds it.
        forget_frames(exc)
    collector = current_collector()
    if collector is not None:
        collector.second_try_threads = SECOND_TRY_THREADS
    logger.info(
        "Query run %s ran out of memory or of temporary disk space and is tried once more with "
        "%d threads.",
        "without an id" if collector is None or collector.unit is None else collector.unit,
        SECOND_TRY_THREADS,
    )
    return read(limits.model_copy(update={"threads": SECOND_TRY_THREADS}), left)


def _named(parameters: Mapping[str, object] | None) -> dict[str, object] | None:
    """Refuse anything but a name-to-value mapping as query parameters.

    Every value the platform passes — each URL list and an incremental write's
    watermark — is set as a named DuckDB variable. A positional sequence is what
    once let a user placeholder reach a URL list, so it is refused here rather than
    handed to DuckDB, whatever a caller's static types said.

    Parameters
    ----------
    parameters
        The values to bind, or `None` for none.

    Returns
    -------
    dict of str to object or None
        A copy of `parameters`, or `None`.

    Raises
    ------
    TypeError
        If `parameters` is neither `None` nor a `Mapping`.
    """
    if parameters is None:
        return None
    if not isinstance(parameters, Mapping):
        raise TypeError("Query parameters must be bound by name, as a mapping.")
    return dict(parameters)


def execute_query(
    sql: str,
    parameters: Mapping[str, object] | None = None,
    *,
    read_prefixes: Sequence[str] = (),
    spill: bool = False,
    limits: QueryLimitsConfig | None = None,
) -> pa.Table:
    """Run one rewritten query in a query child and return its result.

    Parameters
    ----------
    sql
        SQL to execute — already rewritten so that every table
        reference is a `read_parquet`/`read_csv`/`read_json` call over a
        `getvariable('<name>')` variable, never a bare catalog name and never a
        file list spelled out in the SQL text.
    parameters
        Values the query process sets as variables before it runs `sql`, as
        `lakana_core.query_rewrite.RewrittenQuery.parameters` comes. Only a
        mapping is accepted: nothing binds positionally (see `_named`).
        Each resolved file list is set as one LIST value, which is the
        whole point: DuckDB treats a bound string as a filename to look for,
        so a storage object key containing a quote fails as "no files found"
        instead of executing as SQL. Only the types the platform binds can be
        sent to the child (lists of strings, integers, decimals, dates and
        timestamps).
    read_prefixes
        The locations the statement may open, each ending in ``/``: the location of every
        table the query reads, in the form its files' URLs take (the URL prefix of a
        presigned URL, ``http(s)://host[:port]/<path>/``; the absolute directory in local
        ``file://`` mode), as `lakana_core.storage.base.Storage.read_url_prefix` makes it.
        DuckDB runs in allow-list mode: nothing else is opened, besides the child's private
        temp directory and the CA bundle (`lakana_worker.ca_bundle`). Every file a variable
        names must lie under one of them, or the child refuses to run (an `internal` failure).
        The default, none, lets a statement read nothing but what it computes itself.
    spill
        Whether DuckDB may spill to the child's private temp directory, up to
        `limits.max_temp_directory_size`, although the worker has no scratch directory
        (`install_scratch`; with one, every read and write may). Only local ``file://`` mode
        passes `True`;
        otherwise a query over `limits.memory_limit` fails as out of memory.
    limits
        Result and execution bounds, including the wall-clock
        `timeout_seconds` and the `kill_grace_seconds` after which a query that
        did not stop is killed. `None` uses `QueryLimitsConfig()`'s defaults. A read that
        runs out of memory may be run again with fewer `threads` (`_with_a_second_try`).

    Returns
    -------
    pyarrow.Table
        The query's result, returned only after the child's stream was proven complete.

    Raises
    ------
    ValidationError
        If the query fails for any reason: it fails to parse; it opens a file
        or an address outside `read_prefixes`; a configuration statement of the child
        fails; the SQL produces no result at all (empty or comment-only text);
        `limits.memory_limit` is not a value DuckDB accepts; an execution error
        surfaces while a later batch is fetched; a value cannot be sent to the
        child. DuckDB's own exception classes never reach a caller: the child
        classifies the failure and this module raises the matching subclass.
    ResultTooLarge
        A `ValidationError` subclass: the result exceeds `limits.max_result_rows` or
        `limits.max_result_bytes`, or its column names and types `MAX_SCHEMA_BYTES`. The
        child is ended at once.
    QueryTimeout
        The query ran past `limits.timeout_seconds`.
    QueryCancelled
        A cancellation, a lost lease or the worker's drain stopped the query.
    TransientQueryError
        Storage or the network failed, or a signal from outside ended the child.
    OutOfMemoryQuery
        DuckDB ran out of memory, or the worker's memory limit stopped the query.
    DuckDBInternalError
        DuckDB failed on its own, or the child ended without a complete result.
    TypeError
        If `parameters` is not a mapping — see `_named`.
    """
    named = _named(parameters)
    limits = limits or QueryLimitsConfig()

    def read(limits: QueryLimitsConfig, timeout_seconds: float) -> pa.Table:
        """Run the query in a child of its own and hold its whole result.

        Parameters
        ----------
        limits
            The limits of this try.
        timeout_seconds
            Its time limit.

        Returns
        -------
        pyarrow.Table
            The complete result.
        """
        with _child(
            READ,
            sql,
            named,
            read_prefixes=read_prefixes,
            spill=spill,
            limits=limits,
            batch_rows=_FETCH_BATCH_ROWS,
            timeout_seconds=timeout_seconds,
        ) as (schema, batches):
            kept = list(
                _within(
                    batches,
                    rows=("max_result_rows", limits.max_result_rows),
                    size=("max_result_bytes", limits.max_result_bytes),
                    message=_WHOLE_TOO_LARGE,
                )
            )
            return pa.Table.from_batches(kept, schema=schema)

    return _with_a_second_try(read, limits)


_WHOLE_TOO_LARGE = "Query result exceeds {setting} ({value}). Aggregate the result or add a LIMIT."
"""`ResultTooLarge`'s message for a result returned whole."""

_COLUMNS_TOO_LARGE = (
    f"The names and types of the result's columns take more than {MAX_SCHEMA_BYTES:,} bytes. "
    "Select fewer columns, or give them and the fields inside them shorter names."
)
"""`ResultTooLarge`'s message for a schema past `MAX_SCHEMA_BYTES`."""

PARTS_TOO_LARGE = (
    "Query result in parts exceeds {setting} ({value}). Narrow the input in an upstream SQL "
    "asset, or ask the operator to raise LAKANA_QUERY_LIMITS__{upper}."
)
"""`ResultTooLarge`'s message for a result stored in parts."""


def _check_total(total: int, setting: str, value: int, message: str) -> None:
    """Refuse a result whose total passes a limit.

    Parameters
    ----------
    total
        The rows or bytes so far.
    setting
        The setting that bounds them.
    value
        Its value.
    message
        `_WHOLE_TOO_LARGE` or `PARTS_TOO_LARGE`.

    Raises
    ------
    ResultTooLarge
        If `total` is over `value`.
    """
    if total > value:
        raise ResultTooLarge(message.format(setting=setting, value=value, upper=setting.upper()))


def _refuse_large_schema(schema: pa.Schema) -> None:
    """Refuse a result by its columns, once and before any of its rows is read.

    Parameters
    ----------
    schema : pyarrow.Schema
        The result's columns.

    Raises
    ------
    ResultTooLarge
        If their names and types pass `MAX_SCHEMA_BYTES`.
    """
    if schema_too_large(schema):
        raise ResultTooLarge(_COLUMNS_TOO_LARGE)


def _within(
    batches: Iterator[pa.RecordBatch],
    *,
    rows: tuple[str, int],
    size: tuple[str, int],
    message: str,
) -> Iterator[pa.RecordBatch]:
    """Pass a result's batches on while its totals stay within two limits.

    Parameters
    ----------
    batches
        The child's batches.
    rows
        The setting that bounds the rows, and its value.
    size
        The setting that bounds the bytes of the batches once decoded (`decoded_size`), and its
        value.
    message
        The refusal, with ``{setting}``, ``{value}`` and ``{upper}`` (the setting in capitals).

    Yields
    ------
    pa.RecordBatch
        Each batch, once the totals with it are within both limits.

    Raises
    ------
    ResultTooLarge
        At the first batch that takes a total over its limit; the batch is not passed on.
    """
    counted = [0, 0]
    for batch in batches:
        counted[0] += batch.num_rows
        # The larger of the two: a dictionary may also hold values that no row names.
        counted[1] += max(batch.nbytes, decoded_size(batch))
        for (setting, value), total in zip((rows, size), counted, strict=True):
            _check_total(total, setting, value, message)
        yield batch


def execute_query_parts(
    sql: str,
    parameters: Mapping[str, object] | None = None,
    *,
    read_prefixes: Sequence[str] = (),
    spill: bool = False,
    limits: QueryLimitsConfig | None = None,
    part_rows: int,
    store_part: Callable[[int, pa.Table], int],
) -> tuple[int, int, int]:
    """Run one rewritten query in a query child and hand its result over in parts.

    The child is the one `execute_query` uses. A part is closed when it holds `part_rows` rows
    (exactly: a batch is split between two parts) or reaches `PART_MAX_BYTES` in memory (it may
    pass it by one batch), and handed to `store_part` at once; only the open part is held. A
    result without rows is one empty part with the result's columns. The totals are bounded by
    `limits.max_write_rows` rows and `limits.max_batched_result_bytes` bytes, counted once
    decoded and again as `store_part` reports them, not by the limits of a whole result: the
    parts are stored, not held.

    The parts are handed over before the child's stream is proven complete. A caller keeps them
    only once this returns, and removes what it stored when this raises. Once one was handed over,
    a read that runs out of memory is not run again (`_with_a_second_try`).

    Parameters
    ----------
    sql
        Rewritten SQL, as for `execute_query`.
    parameters
        Values set as variables for `sql`, as for `execute_query`.
    read_prefixes
        As for `execute_query`.
    spill
        As for `execute_query`.
    limits
        As for `execute_query`, but for the totals named above. `None` uses the defaults.
    part_rows
        The most rows of one part, 1 or more.
    store_part
        Called with each part's number (from 0) and its rows; returns the bytes it stored.

    Returns
    -------
    tuple of (int, int, int)
        The parts stored, the rows in all, and the bytes `store_part` reported in all.

    Raises
    ------
    ResultTooLarge
        The result passes `max_write_rows` or `max_batched_result_bytes`, and the message names
        the setting and what to do; or its column names and types pass `MAX_SCHEMA_BYTES`.
    ValidationError
        Any failure of the query, as for `execute_query`, and whatever `store_part` raises.
    TypeError
        If `parameters` is not a mapping — see `_named`.
    """
    named = _named(parameters)
    limits = limits or QueryLimitsConfig()
    handed_over = False

    def read(limits: QueryLimitsConfig, timeout_seconds: float) -> tuple[int, int, int]:
        """Run the query in a child of its own and hand its parts over.

        Parameters
        ----------
        limits
            The limits of this try.
        timeout_seconds
            Its time limit.

        Returns
        -------
        tuple of (int, int, int)
            As `execute_query_parts`.
        """
        with _child(
            READ,
            sql,
            named,
            read_prefixes=read_prefixes,
            spill=spill,
            limits=limits,
            batch_rows=_FETCH_BATCH_ROWS,
            timeout_seconds=timeout_seconds,
        ) as (schema, batches):
            parts = rows = stored = 0
            size = ("max_batched_result_bytes", limits.max_batched_result_bytes)
            open_part: list[pa.RecordBatch] = []
            open_rows = open_bytes = 0

            def close() -> None:
                nonlocal parts, stored, open_rows, open_bytes, handed_over
                handed_over = True
                stored += store_part(parts, pa.Table.from_batches(open_part, schema=schema))
                # A part's file also holds the schema and its dictionaries, so the files count too.
                _check_total(stored, *size, PARTS_TOO_LARGE)
                parts += 1
                open_part.clear()
                open_rows = open_bytes = 0

            for batch in _within(
                batches,
                rows=("max_write_rows", limits.max_write_rows),
                size=size,
                message=PARTS_TOO_LARGE,
            ):
                rows += batch.num_rows
                start = 0
                while start < batch.num_rows:
                    piece = batch.slice(start, part_rows - open_rows)
                    start += piece.num_rows
                    open_part.append(piece)
                    open_rows += piece.num_rows
                    open_bytes += piece.nbytes
                    if open_rows >= part_rows or open_bytes >= PART_MAX_BYTES:
                        close()
            if open_part or parts == 0:
                close()
            return parts, rows, stored

    return _with_a_second_try(read, limits, handed_over=lambda: handed_over)


@contextmanager
def stream_query(
    sql: str,
    parameters: Mapping[str, object] | None = None,
    *,
    read_prefixes: Sequence[str] = (),
    spill: bool = False,
    limits: QueryLimitsConfig | None = None,
) -> Generator[tuple[pa.Schema, Iterator[pa.RecordBatch]], None, None]:
    """Run one rewritten query for a write and stream its batches.

    The same child `execute_query` uses, with a UTC session zone, but no result
    caps: a write streams to storage and is bounded by `max_write_rows` in the core writer
    instead. The child lives until the ``with`` block ends.

    The batches end normally only when the child's stream was proven complete; otherwise they
    raise the errors of `execute_query`, on every further read as well. A write commits only
    after they have ended, never when the block is left earlier. The time limit covers the whole
    streaming phase, storage time included, because the clock runs while the caller writes
    between batches; it is noticed at the next read, the one that ends the stream included.
    Once the stream has ended normally, writing the last file and the commit are not interrupted.

    Parameters
    ----------
    sql
        Rewritten SQL, as for `execute_query`.
    parameters
        Values set as variables for `sql`, as for `execute_query`: the
        rewriter's URL lists plus, for an incremental append, the watermark.
    read_prefixes
        As for `execute_query`.
    spill
        As for `execute_query`.
    limits
        Supplies `memory_limit`, `threads`, the spill bounds, `timeout_seconds` and
        `kill_grace_seconds`. `None` uses the defaults.

    Yields
    ------
    tuple of (pa.Schema, Iterator of pa.RecordBatch)
        The result's schema, known before any batch is read, and the batches.

    Raises
    ------
    ValidationError
        If starting the query fails, or the SQL produces no result. A failure while iterating
        the batches is raised by the iterator, also as `ValidationError` (a subclass, see
        `execute_query`).
    TypeError
        If `parameters` is not a mapping — see `_named`.
    """
    named = _named(parameters)
    limits = limits or QueryLimitsConfig()
    with _child(
        WRITE,
        sql,
        named,
        read_prefixes=read_prefixes,
        spill=spill,
        limits=limits,
        batch_rows=_WRITE_FETCH_BATCH_ROWS,
        writing=True,
    ) as (schema, batches):
        yield schema, batches


def describe_query(
    sql: str,
    parameters: Mapping[str, object] | None = None,
    *,
    read_prefixes: Sequence[str] = (),
    spill: bool = False,
    limits: QueryLimitsConfig | None = None,
) -> pa.Schema:
    """Plan one rewritten query in a query child and return its result schema without rows.

    Used to find a view's output columns and to diagnose a view
    that no longer plans. Runs `SELECT * FROM (<sql>) LIMIT 0`
    in a UTC-zoned child, as a write does; `sql` is the rewriter's regenerated
    output, never raw user text. The schema is returned only after the child's
    stream was proven complete.

    Parameters
    ----------
    sql
        Rewritten SQL.
    parameters
        Values set as variables for it, as for `execute_query`.
    read_prefixes
        As for `execute_query`.
    spill
        As for `execute_query`.
    limits
        Supplies `memory_limit`, `threads`, the spill bounds, `timeout_seconds` and
        `kill_grace_seconds`. `None` uses the defaults.

    Returns
    -------
    pa.Schema
        The result's schema.

    Raises
    ------
    ValidationError
        If the query does not plan, or its child fails (see `execute_query`).
    TypeError
        If `parameters` is not a mapping — see `_named`.
    """
    named = _named(parameters)
    limits = limits or QueryLimitsConfig()
    described = f"SELECT * FROM ({sql}) AS __lakana_described LIMIT 0"  # nosec B608
    with _child(
        DESCRIBE,
        described,
        named,
        read_prefixes=read_prefixes,
        spill=spill,
        limits=limits,
        batch_rows=_FETCH_BATCH_ROWS,
    ) as (schema, batches):
        for _batch in batches:
            pass
        return schema


def bind_query(sql: str, *, limits: QueryLimitsConfig) -> None:
    """Bind one rewritten query in a query child, without running it.

    Used on a failed read under a row filter or column mask, to learn whether the reader's own
    SQL fails on its own (`lakana_worker.pipeline`). The child opens nothing: it gets no prefix,
    no variable and no spill, so `sql` must read only relations it spells out itself (the
    rewriter's typed empty relations). DuckDB binds the statement and nothing runs.

    Parameters
    ----------
    sql
        Rewritten SQL that reads no file.
    limits
        Supplies `memory_limit`, `threads`, `timeout_seconds` and `kill_grace_seconds`.

    Raises
    ------
    ValidationError
        A plain one, with DuckDB's text, when the statement does not parse or bind (a parser,
        binder or catalog error); one of this module's subclasses for every other failure,
        whose text is never DuckDB's own (`lakana_worker.query_child.NOT_A_BIND_ERROR`).
    """
    with _child(
        BIND,
        sql,
        None,
        read_prefixes=(),
        spill=False,
        limits=limits,
        batch_rows=_FETCH_BATCH_ROWS,
    ) as (_schema, batches):
        list(batches)  # an empty stream; reading it to its end proves the bind complete


def _not_a_size(field: str, limits: QueryLimitsConfig) -> str:
    """Word the refusal of a size at start-up.

    Parameters
    ----------
    field
        The name of the limit.
    limits
        The query limits.

    Returns
    -------
    str
        The message.
    """
    return (
        f"LAKANA_QUERY_LIMITS__{field.upper()} is not a size DuckDB accepts: "
        f"{ascii(getattr(limits, field))[:60]}. Write a number and a unit, such as 1GB "
        "or 512MiB."
    )


def check_limits(limits: QueryLimitsConfig) -> None:
    """Check at start-up that a query child starts and that DuckDB accepts the sizes.

    Runs one child in mode ``check``, which only sets the two sizes and runs no query. Without
    this a malformed ``LAKANA_QUERY_LIMITS__MEMORY_LIMIT`` would fail every query at run time,
    and so would a worker whose Python environment cannot start a child.

    Parameters
    ----------
    limits
        The query limits whose sizes are checked (`memory_limit`, `max_temp_directory_size`).

    Raises
    ------
    ValueError
        If `httpfs` cannot be loaded under `LAKANA_WORKER__EXTENSION_SOURCE` (the message of
        the query that would fail), if DuckDB cannot read one of the sizes (the message names
        the environment variable, cuts
        and escapes the value it quotes, and shows two valid forms), or if no query child can be
        started or none answers (the message says the worker cannot run queries and what to
        check).
    """
    try:
        size_in_bytes(limits.max_temp_directory_size)
    except ValueError as exc:
        raise ValueError(_not_a_size("max_temp_directory_size", limits)) from exc
    try:
        with _child(
            CHECK,
            "",
            None,
            read_prefixes=(),
            spill=False,
            limits=limits,
            batch_rows=_FETCH_BATCH_ROWS,
            timeout_seconds=_CHECK_TIMEOUT_SECONDS,
        ) as (_schema, batches):
            list(batches)  # an empty stream; reading it to its end is the check
    except QueryTimeout as exc:
        raise ValueError(CHECK_TIMEOUT_MESSAGE.format(seconds=_CHECK_TIMEOUT_SECONDS)) from exc
    except ValidationError as exc:
        field = str(exc)
        if field in ("memory_limit", "max_temp_directory_size"):
            raise ValueError(_not_a_size(field, limits)) from exc
        if "LAKANA_WORKER__EXTENSION_SOURCE" in field:
            # The reader of a start-up refusal is the operator, not a user whose query failed.
            raise ValueError(
                field.removeprefix("Query failed: ").replace("Tell the operator: ", "To fix it: ")
            ) from exc
        raise ValueError(
            "The worker cannot run queries: its start-up check in a query process failed "
            f"({exc}). Check that the worker's Python environment is complete (the duckdb and "
            "pyarrow packages) and that its temp directory is writable."
        ) from exc
