"""The `queries` resource: `Client.queries`, and the `QueryRun` handle."""

from __future__ import annotations

import contextlib
import os
import time
from collections.abc import Callable, Iterator, Sequence
from datetime import datetime
from typing import Any, BinaryIO, Literal

import pyarrow as pa
import pyarrow.ipc

from lakana import _http, _usage
from lakana._http import (
    BUSY_ATTEMPTS,
    HttpTransport,
    csv_param,
    every_page,
    page_of,
    query_params,
    request_list,
    retry_wait,
    route_of_a_newer_server,
    whole_list,
)
from lakana._models import (
    MaskedColumn,
    Page,
    QueryEnvironment,
    QueryListEntry,
    QueryStatus,
    ResultColumn,
    ResultPage,
    WaitingFor,
)
from lakana._routes import ROUTES
from lakana.errors import (
    InvalidResponse,
    LakanaError,
    QueryFailed,
    ValidationError,
)

ResultFileFormat = Literal["csv", "xlsx"]
"""The file formats the server makes of a whole result: CSV and a spreadsheet."""

_EnvironmentList = list[QueryEnvironment]


def _int(value: object) -> int | None:
    """Keep a number the server sent as a count, drop anything else.

    Parameters
    ----------
    value
        A decoded JSON value.

    Returns
    -------
    int or None
        `value` if it is an integer (not a boolean), else `None`.
    """
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _waiting_for_from_json(data: object) -> WaitingFor | None:
    """Build a `WaitingFor` from the `waiting_for` value of a response body.

    A reason is only a help for the reader, so a value that cannot be read never fails a
    command: anything but an object with a string `code` and a string `message` is `None`, and
    an optional field of the wrong shape is left out.

    Parameters
    ----------
    data
        The decoded value, normally an object, or `None` (a status that is not waiting, or a
        server that predates the field). Fields this SDK does not know are ignored; an unknown
        code is kept as is.

    Returns
    -------
    WaitingFor or None
        The reason, or `None`.
    """
    if not isinstance(data, dict):
        return None
    code, message = data.get("code"), data.get("message")
    if not isinstance(code, str) or not isinstance(message, str):
        return None
    upstream = data.get("upstream")
    when = data.get("next_attempt_at")
    names = (
        tuple(upstream)
        if isinstance(upstream, list) and all(isinstance(n, str) for n in upstream)
        else None
    )
    try:
        next_attempt = datetime.fromisoformat(when) if isinstance(when, str) else None
    except ValueError:
        next_attempt = None
    return WaitingFor(
        code=code,
        message=message,
        workers=_int(data.get("workers")),
        ahead=_int(data.get("ahead")),
        upstream=names,
        upstream_count=_int(data.get("upstream_count")),
        hidden_upstream=_int(data.get("hidden_upstream")),
        attempt=_int(data.get("attempt")),
        max_attempts=_int(data.get("max_attempts")),
        next_attempt_at=next_attempt,
        other_workers=_int(data.get("other_workers")),
        running=_int(data.get("running")),
        limit=_int(data.get("limit")),
    )


def _optional_time(value: str | None) -> datetime | None:
    """Parse an ISO 8601 time of a response, or `None` when the field is absent or `null`.

    Parameters
    ----------
    value
        The time as the server wrote it, or `None`.

    Returns
    -------
    datetime or None
        The parsed time, or `None`.
    """
    return None if value is None else datetime.fromisoformat(value)


def _status_from_json(data: dict[str, Any]) -> QueryStatus:
    """Build a `QueryStatus` from the platform API's JSON response body.

    Parameters
    ----------
    data
        The decoded `QueryStatusOut` JSON body.

    Returns
    -------
    QueryStatus
        The parsed query status.
    """
    return QueryStatus(
        id=data["query_id"],
        status=data["status"],
        error_message=data.get("error_message"),
        lineage=data.get("lineage"),
        write_mode=data.get("write_mode"),
        target=data.get("target"),
        rows_written=data.get("rows_written"),
        snapshot_id=data.get("snapshot_id"),
        watermark=data.get("watermark"),
        schema_diff=data.get("schema_diff"),
        maintenance=data.get("maintenance"),
        error_cause=data.get("error_cause"),
        waiting_for=_waiting_for_from_json(data.get("waiting_for")),
        origin=data.get("origin"),
        sql=data.get("sql"),
        created_at=_optional_time(data.get("created_at")),
        started_at=_optional_time(data.get("started_at")),
        finished_at=_optional_time(data.get("finished_at")),
        result_rows=data.get("result_rows"),
        result_bytes=data.get("result_bytes"),
        result_parts=data.get("result_parts"),
        error_line=data.get("error_line"),
        error_column=data.get("error_column"),
        peak_memory_bytes=data.get("peak_memory_bytes"),
        cpu_seconds=data.get("cpu_seconds"),
        bytes_read=data.get("bytes_read"),
        engine_version=data.get("engine_version"),
        lakana_version=data.get("lakana_version"),
        second_try_threads=data.get("second_try_threads"),
    )


def _entry_from_json(data: dict[str, Any]) -> QueryListEntry:
    """Build a `QueryListEntry` from a `QueryListOut` body.

    Parameters
    ----------
    data
        The decoded row.

    Returns
    -------
    QueryListEntry
        The entry.
    """
    started = data["started_at"]
    finished = data["finished_at"]
    return QueryListEntry(
        id=data["id"],
        submitter=data["submitter"],
        kind=data["kind"],
        target=data["target"],
        status=data["status"],
        created_at=datetime.fromisoformat(data["created_at"]),
        started_at=None if started is None else datetime.fromisoformat(started),
        finished_at=None if finished is None else datetime.fromisoformat(finished),
        error_cause=data["error_cause"],
        waiting_for=_waiting_for_from_json(data.get("waiting_for")),
        environment=data.get("environment"),
        origin=data.get("origin"),
    )


def _list_params(
    include_ended: bool,
    status: str | Sequence[str] | None,
    submitter: str | None,
    origin: str | Sequence[str] | None,
    since: datetime | None,
    limit: int | None,
    cursor: str | None,
) -> dict[str, object]:
    """Build the query parameters of the query lists.

    Parameters
    ----------
    include_ended
        Also list the ended queries.
    status
        The status filter.
    submitter
        The submitter filter.
    origin
        The origin filter.
    since
        The oldest end time of a listed ended query.
    limit
        The page size.
    cursor
        The cursor of the page.

    Returns
    -------
    dict of str to object
        The parameters that are set.
    """
    return query_params(
        include_ended="true" if include_ended else "false",
        status=csv_param(status),
        submitter=submitter,
        origin=csv_param(origin),
        since=None if since is None else since.isoformat(),
        limit=limit,
        cursor=cursor,
    )


def _has_whitespace(text: str) -> bool:
    """Tell whether a text has whitespace anywhere in it.

    Parameters
    ----------
    text
        The text.

    Returns
    -------
    bool
        Whether it does.
    """
    return any(character.isspace() for character in text)


def _write_target(
    into: str | None, mode: str | None, incremental_key: str | None, evolve_schema: bool
) -> dict[str, object] | None:
    """Build a submission's `target`, refusing options without their partner.

    Parameters
    ----------
    into
        The target table.
    mode
        The write mode.
    incremental_key
        The incremental key.
    evolve_schema
        Whether to evolve the schema.

    Returns
    -------
    dict or None
        The `target` object, or `None` for a plain query.

    Raises
    ------
    ValidationError
        If `into` is given without `mode`, or `mode`, `incremental_key` or
        `evolve_schema` without `into`. The server checks which
        options each mode allows.
    """
    if into is None:
        if mode is not None or incremental_key is not None or evolve_schema:
            raise ValidationError("mode, incremental_key and evolve_schema need into.")
        return None
    if mode is None:
        raise ValidationError("into needs mode: create, replace, append or view.")
    return {
        "table": into,
        "mode": mode,
        "incremental_key": incremental_key,
        "evolve_schema": evolve_schema,
    }


_LIST_ALL_INSTEAD = "list one environment with `lakana query list --env ENV`"
"""What to do instead of `Queries.list()` of every environment against a server without it."""

_ENVIRONMENTS_INSTEAD = "see the environments with `lakana env list`"
"""What to do instead of `Queries.environments` against a server without that route."""


_PAGE_BUSY_CODE = "result_page_limit"
"""The code of the server's busy answer for a result page: 429 while another page of the same
principal is prepared, 503 while the server prepares as many as it can."""


def _page_from_json(data: dict[str, Any]) -> ResultPage:
    """Build a `ResultPage` from the JSON page the server answers.

    Parameters
    ----------
    data
        The decoded page.

    Returns
    -------
    ResultPage
        The page; `masked_columns` and `preview_table` are `None` when the server sent `null`.
    """
    masked = data.get("masked_columns")
    preview = data.get("preview")
    return ResultPage(
        columns=tuple(
            ResultColumn(c["name"], c["type"], bool(c.get("type_cut", False)))
            for c in data["columns"]
        ),
        rows=tuple(tuple(row) for row in data["rows"]),
        row_count=data["row_count"],
        next_offset=data.get("next_offset"),
        duration_ms=data.get("duration_ms"),
        masked_columns=None
        if masked is None
        else tuple(MaskedColumn(m["table"], m["column"]) for m in masked),
        preview_table=None if preview is None else preview["table"],
        row_cut=tuple(data.get("row_cut", ())),
        columns_cut=data.get("columns_cut", 0),
        masked_columns_cut=data.get("masked_columns_cut", 0),
        preview_table_cut=False if preview is None else bool(preview.get("cut", False)),
    )


class QueryRun:
    """A handle to a submitted query, for polling status and fetching results.

    Parameters
    ----------
    transport
        The HTTP transport to send requests through.
    id
        The query's id.
    environment
        The environment the query runs against.
    """

    def __init__(self, transport: HttpTransport, id: str, environment: str) -> None:
        self._transport = transport
        self.id = id
        self.environment = environment

    def status(self) -> QueryStatus:
        """Fetch this query's current status.

        Returns
        -------
        QueryStatus
            The query's status.

        Raises
        ------
        lakana.errors.NotFound
            If the query does not exist, or was submitted by another
            principal.
        """
        response = self._transport.request(
            ROUTES["queries.get"], path_params={"env": self.environment, "query_id": self.id}
        )
        return _status_from_json(response.json())

    def wait(
        self,
        *,
        timeout: float | None = None,
        poll_interval: float = 0.25,
        max_interval: float = 2.0,
        on_update: Callable[[QueryStatus], None] | None = None,
    ) -> QueryStatus:
        """Poll this query until it reaches a terminal state.

        Parameters
        ----------
        timeout
            Seconds to keep polling before giving up, or `None` to poll
            indefinitely.
        poll_interval
            Seconds to wait before the first re-check, doubling after every
            subsequent non-terminal check, up to `max_interval`. The default asks sooner at
            first, so that a short query is noticed soon: after 0.05 seconds, then each pause is
            half as long again as the one before.
        max_interval
            The largest interval between polls.
        on_update
            Called with every polled `QueryStatus`, including the last one, before `wait`
            returns or raises (so a progress display can show why a query is `QUEUED`:
            `status.waiting_for`). It is called on every poll, not only when something
            changed: compare with the previous call to react to a change. An exception it
            raises ends the wait and propagates. `None` (the default) calls nothing.

        Returns
        -------
        QueryStatus
            The query's status, once `SUCCEEDED`.

        Raises
        ------
        lakana.errors.QueryFailed
            If the query's status becomes `FAILED` or `CANCELLED`, carrying the server's
            own `error_message` and, in `.cause`, its machine-readable cause (`cancelled` for
            a cancelled query).
        TimeoutError
            If `timeout` elapses before the query reaches a terminal state.
        """
        deadline = None if timeout is None else time.monotonic() + timeout
        # A changed default would break the promise for `wait`'s signature, so the default is
        # told by its value.
        by_default = poll_interval == 0.25  # ruff: ignore[float-equality-comparison] -- the literal
        interval, growth = (0.05, 1.5) if by_default else (poll_interval, 2.0)
        while True:
            status = self.status()
            if on_update is not None:
                on_update(status)
            if status.status == "SUCCEEDED":
                return status
            if status.status == "FAILED":
                raise QueryFailed(status.error_message or "", cause=status.error_cause)
            if status.status == "CANCELLED":
                raise QueryFailed(
                    status.error_message or "The query was cancelled.",
                    cause=status.error_cause or "cancelled",
                )
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError(f"Query {self.id} still {status.status} after {timeout}s")
            time.sleep(interval)
            interval = min(interval * growth, max_interval)

    def cancel(self) -> QueryStatus:
        """Cancel this query if it is queued, or ask the worker to stop it if it runs.

        Returns
        -------
        QueryStatus
            The query's status after the request: `CANCELLED`, still `RUNNING` (it ends within
            the server's grace period; poll `status()` or call `wait()`), or the final status
            of a query that had already ended, which is not an error.

        Raises
        ------
        lakana.errors.NotFound
            If the query does not exist, or you neither submitted it nor hold
            `MANAGE_ENVIRONMENT` on its environment.
        lakana.errors.ValidationError
            If the query is the write of a pipeline task (cancel the run) or a maintenance run
            that has started.
        lakana.errors.Conflict
            If a worker is starting the query or finishing it at this moment and the cancel
            found it locked; nothing was changed. Check the status and cancel again if the
            query is still running.
        """
        response = self._transport.request(
            ROUTES["queries.cancel"], path_params={"env": self.environment, "query_id": self.id}
        )
        return _status_from_json(response.json())

    def result(self) -> pa.Table:
        """Fetch this query's result as a pyarrow Table.

        Returns
        -------
        pa.Table
            The query's result, read from the server's Arrow IPC **file**
            response.

        Raises
        ------
        lakana.errors.NotFound
            If the query does not exist, or was submitted by another
            principal.
        lakana.errors.Conflict
            If the query has not succeeded yet, or it succeeded but is not a read: a write, a view
            or a maintenance run has no result rows, and the message names the command that
            shows what it did.
        lakana.errors.Gone
            If the result has expired: the server deletes stored results some time after the query
            ended, 30 days unless the operator changed it. Run the query again.
        """
        response = self._transport.request(
            ROUTES["queries.result"], path_params={"env": self.environment, "query_id": self.id}
        )
        _usage.add_bytes_read(len(response.content))
        with pyarrow.ipc.open_file(pa.BufferReader(response.content)) as reader:
            return reader.read_all()

    def result_part(self, n: int) -> pa.Table:
        """Fetch one part of a result a task's read stored in parts.

        A Python asset's task reads a batched input this way: it submits its read with
        ``batch_rows`` (`Queries.submit`), and `QueryStatus.result_parts` says how many parts
        there are, numbered from 0. Only the task's own token can read them, and only while the
        task runs.

        Parameters
        ----------
        n
            The part's number, from 0 to `QueryStatus.result_parts` minus one.

        Returns
        -------
        pa.Table
            The rows of that part, read from the server's Arrow IPC **file** response.

        Raises
        ------
        lakana.errors.NotFound
            If the query does not exist, was submitted by another principal or another token,
            or `n` is past the last part (the message names the range).
        lakana.errors.Conflict
            If the query has not succeeded yet, or its result is one file (read it with
            `result`).
        lakana.errors.LakanaError
            With status 410, if the parts were removed because the task ended.
        """
        response = self._transport.request(
            ROUTES["queries.result"],
            path_params={"env": self.environment, "query_id": self.id},
            params={"part": n},
        )
        _usage.add_bytes_read(len(response.content))
        with pyarrow.ipc.open_file(pa.BufferReader(response.content)) as reader:
            return reader.read_all()

    def write_file(self, target: BinaryIO, *, format: ResultFileFormat) -> int:
        """Write the server's CSV or spreadsheet of the whole result into `target`.

        The server makes the file and the body is streamed, so memory holds one piece at a
        time. This SDK reads no spreadsheet: it only moves bytes. Every download of a whole
        result is recorded in the audit log.

        Parameters
        ----------
        target
            A file opened for binary writing.
        format
            ``"csv"`` (RFC 4180, UTF-8, every value as it is) or ``"xlsx"`` (one sheet; values
            a cell cannot hold are written as text or refused).

        Returns
        -------
        int
            The bytes written.

        Raises
        ------
        lakana.errors.NotFound
            If the query does not exist, or was submitted by another principal.
        lakana.errors.Conflict
            If the query has not succeeded yet, or is not a read.
        lakana.errors.Gone
            If the result has expired, as in `result`.
        lakana.errors.ValidationError
            If the result cannot be a file of this format; the message says why and, for a
            spreadsheet, names the command that saves a CSV instead.
        lakana.errors.RateLimited
            If another result file of yours is prepared (status 429), or the server prepares as
            many as it can (status 503).
        lakana.errors.LakanaConnectionError
            If the server could not be reached, or the body broke before its end; what was
            written is then incomplete.
        """
        written = 0
        with self._transport.stream(
            ROUTES["queries.result"],
            path_params={"env": self.environment, "query_id": self.id},
            params={"format": format},
        ) as chunks:
            for chunk in chunks:
                target.write(chunk)
                written += len(chunk)
        _usage.add_bytes_read(written)
        return written

    def download(self, path: str | os.PathLike[str], *, format: ResultFileFormat) -> int:
        """Save the server's CSV or spreadsheet of the whole result at `path`.

        The file is written to `<path>.part` in the same directory and moved onto `path` when
        it is complete, so `path` never holds half a file. A failure removes the part file
        and leaves `path` as it was.

        Parameters
        ----------
        path
            Where to save the file. An existing file is replaced.
        format
            ``"csv"`` or ``"xlsx"``; see `write_file`.

        Returns
        -------
        int
            The bytes written.

        Raises
        ------
        lakana.errors.NotFound
            As `write_file`.
        lakana.errors.Conflict
            As `write_file`.
        lakana.errors.Gone
            As `write_file`.
        lakana.errors.ValidationError
            As `write_file`.
        lakana.errors.ServerError
            As `write_file`.
        lakana.errors.LakanaConnectionError
            As `write_file`; `path` is then left as it was.
        OSError
            If the file cannot be written.
        """
        target = os.fspath(path)
        part = f"{target}.part"
        try:
            with open(part, "wb") as handle:
                written = self.write_file(handle, format=format)
            os.replace(part, target)
        except BaseException:
            with contextlib.suppress(OSError):
                os.remove(part)
            raise
        return written

    def page(self, *, limit: int = 100, offset: int = 0) -> ResultPage:
        """Fetch one page of this query's result as JSON, cells bounded in size.

        This is the page the web UI shows. When the server is busy converting other pages, yours
        or anybody's, it says how long to wait; this method waits that long and asks again, up
        to five attempts in all, then raises the last answer.

        Parameters
        ----------
        limit
            Rows on the page, 1 to 1,000 (at most 100 for a preview).
        offset
            Rows to skip, at least 0. Use the page's `next_offset` for the next page.

        Returns
        -------
        ResultPage
            The page.

        Raises
        ------
        lakana.errors.NotFound
            If the query does not exist, or was submitted by another principal.
        lakana.errors.Conflict
            If the query has not succeeded yet, or is not a read.
        lakana.errors.Gone
            If the result has expired, as in `result`.
        lakana.errors.ValidationError
            If `limit` or `offset` is out of range.
        lakana.errors.InvalidResponse
            If the answer is not a result page (a proxy's page, or a wrong URL).
        lakana.errors.RateLimited
            If the server is still busy after the attempts.
        lakana.errors.LakanaError
            For any other answer that is not a page.
        """

        def fetch() -> ResultPage:
            response = self._transport.request(
                ROUTES["queries.result"],
                path_params={"env": self.environment, "query_id": self.id},
                params={"format": "json", "limit": limit, "offset": offset},
            )
            _usage.add_bytes_read(len(response.content))
            try:
                return _page_from_json(response.json())
            except (ValueError, KeyError, TypeError, AttributeError) as exc:
                raise InvalidResponse(
                    "The server's answer to a result page was not what a Lakana server sends. "
                    "Check the URL."
                ) from exc

        for _ in range(BUSY_ATTEMPTS - 1):
            try:
                return fetch()
            except LakanaError as exc:
                if exc.status not in {429, 503} or exc.code != _PAGE_BUSY_CODE:
                    raise
                _http.wait(retry_wait(exc))
        return fetch()


class Queries:
    """The `queries` resource of the platform API.

    Parameters
    ----------
    transport
        The HTTP transport to send requests through.
    """

    def __init__(self, transport: HttpTransport) -> None:
        self._transport = transport

    # `list` and `iter` take the same filters and each documents them: a public method states its
    # own parameters.
    # jscpd:ignore-start
    def list(
        self,
        environment: str | None = None,
        *,
        include_ended: bool = False,
        status: str | Sequence[str] | None = None,
        submitter: str | None = None,
        origin: str | Sequence[str] | None = None,
        since: datetime | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> Page[QueryListEntry]:
        """List one page of queries: running, then queued, then (optionally) ended.

        `iter` walks every page. Without `environment`, the list spans the environments where
        you hold `SUBMIT_QUERY` or `MANAGE_ENVIRONMENT`; one where you hold neither is left out,
        so that list is never refused for a missing right. Each entry names its `environment`.

        With `SUBMIT_QUERY` you see the queries you submitted (a task token: its own); with
        `MANAGE_ENVIRONMENT` on the environment, everyone's. A row never holds the SQL text, an
        error message or a result, not even your own: read those through the query's status.
        Running queries come first, longest running first, then queued ones in the order they
        will be taken, with the reason each waits in `waiting_for`; with `include_ended`, then
        the queries that ended in the last 24 hours (or since `since`), newest first. `limit`
        cuts that order. `status`, `submitter` and `origin` only narrow what you may see.

        Parameters
        ----------
        environment
            The environment; `None` for every environment you may query.
        include_ended
            Also list the queries that ended in the last 24 hours (or since `since`).
        status
            Only queries in this status or one of these (``queued``, ``running``,
            ``succeeded``, ``failed``, ``cancelled``). An ended status lists the ended queries
            of the last 24 hours (or since `since`), with or without `include_ended`.
        submitter
            Only the queries submitted by the principal with this name.
        origin
            Only queries of this origin or one of these (``written``, ``preview``, ``check``,
            ``write``, ``maintenance``, ``task``).
        since
            List the queries that ended at or after this time, of any age, instead of those
            of the last 24 hours, with or without `include_ended`. It needs a time zone.
        limit
            Most entries returned (1 to 1,000); `None` leaves it to the server (100).
        cursor
            A previous page's `next_cursor`. Send the same filters with every page.

        Returns
        -------
        Page of QueryListEntry
            The entries, in the order above, and the cursor of the next page (`None` on the last).

        Raises
        ------
        lakana.errors.PermissionDenied
            With `environment`, if you may not submit queries there.
        lakana.errors.NotFound
            With `environment`, if it does not exist; without it, with a sentence saying so, if
            the server is older than this package and has no `GET /api/v1/queries`.
        lakana.errors.ValidationError
            If `environment` is empty, `limit` is outside 1 to 1,000, a status or an origin is
            unknown, `since` has no time zone, or `cursor` is not one the server issued for this
            list.
        """
        response = request_list(
            self._transport,
            one=ROUTES["queries.list"],
            every=ROUTES["queries.list_all"],
            environment=environment,
            params=_list_params(include_ended, status, submitter, origin, since, limit, cursor),
            instead=_LIST_ALL_INSTEAD,
        )
        return page_of(response, _entry_from_json)

    def iter(
        self,
        environment: str | None = None,
        *,
        include_ended: bool = False,
        status: str | Sequence[str] | None = None,
        submitter: str | None = None,
        origin: str | Sequence[str] | None = None,
        since: datetime | None = None,
        page_size: int = 100,
    ) -> Iterator[QueryListEntry]:
        """Yield every query of an environment, or of every environment, page by page.

        Parameters
        ----------
        environment
            The environment; `None` for every environment you may query.
        include_ended
            Also the queries that ended in the last 24 hours (or since `since`).
        status
            Only queries in this status or one of these.
        submitter
            Only the queries submitted by the principal with this name.
        origin
            Only queries of this origin or one of these.
        since
            The queries that ended at or after this time, of any age, with or without
            `include_ended`. It needs a time zone.
        page_size
            Entries per request (1 to 1,000).

        Returns
        -------
        Iterator of QueryListEntry
            Each entry, once, in the order of `list`; raises as `list` does.
        """
        return every_page(
            lambda cursor: self.list(
                environment,
                include_ended=include_ended,
                status=status,
                submitter=submitter,
                origin=origin,
                since=since,
                limit=page_size,
                cursor=cursor,
            )
        )

    # jscpd:ignore-end

    def environments(self) -> _EnvironmentList:
        """List the environments where you may submit a query, sorted by name.

        Returns
        -------
        list of QueryEnvironment
            Each one's name and whether it is protected; empty when there is none.

        Raises
        ------
        lakana.errors.NotFound
            With a sentence saying so, if the server is older than this package and has no
            `GET /api/v1/queries/environments`.
        """
        with route_of_a_newer_server("GET /api/v1/queries/environments", _ENVIRONMENTS_INSTEAD):
            found = whole_list(self._transport, ROUTES["queries.environments"])
        return [
            QueryEnvironment(name=item["name"], protected=item["protected"]) for item in found.items
        ]

    def submit(
        self,
        environment: str,
        sql: str,
        *,
        into: str | None = None,
        mode: str | None = None,
        incremental_key: str | None = None,
        evolve_schema: bool = False,
        break_glass_reason: str | None = None,
        batch_rows: int | None = None,
    ) -> QueryRun:
        """Submit a query for execution.

        Parameters
        ----------
        environment
            The environment to run the query against.
        sql
            The SQL text to run.
        into
            Write the result into this table or view.
        mode
            `create`, `replace`, `append` or `view`.
        incremental_key
            With `mode="append"`, append only rows whose key is past the
            target's maximum.
        evolve_schema
            Let the target adopt the result's schema.
        break_glass_reason
            Write to a protected environment outside a run: 10-500 characters, needs
            `MANAGE_ENVIRONMENT`, audited. The next run of the deployed code may overwrite
            the fix.
        batch_rows
            Have the result stored in parts of at most this many rows (1,000 to 1,000,000),
            read with `QueryRun.result_part`. Only a Python asset's task may ask, with the token
            the worker gave it, and only for a read.

        Returns
        -------
        QueryRun
            A handle for polling status and fetching results.

        Raises
        ------
        lakana.errors.NotFound
            If the environment does not exist.
        lakana.errors.ValidationError
            If the write options don't go together, or `batch_rows` is out of range, comes
            with `into`, or comes from anything but a task's token; and, before a request, if
            `environment` has whitespace in it and `sql` has none, as when the two changed
            places.
        """
        if _has_whitespace(environment) and not _has_whitespace(sql):
            raise ValidationError(
                "The environment and the SQL text look swapped: the first argument has "
                "whitespace in it and the second has none. The environment comes first: "
                "sql('dev', 'SELECT 1'). If they are in that order, write the SQL text with a "
                "space in it."
            )
        body: dict[str, object] = {"sql": sql}
        target = _write_target(into, mode, incremental_key, evolve_schema)
        if target is not None:
            body["target"] = target
        if break_glass_reason is not None:
            body["break_glass_reason"] = break_glass_reason
        if batch_rows is not None:
            body["batch_rows"] = batch_rows
        response = self._transport.request(
            ROUTES["queries.submit"], path_params={"env": environment}, json=body
        )
        return QueryRun(self._transport, id=response.json()["query_id"], environment=environment)

    def get(self, environment: str, query_id: str) -> QueryRun:
        """Build a handle for an already-submitted query.

        Parameters
        ----------
        environment
            The environment the query runs against.
        query_id
            The query's id.

        Returns
        -------
        QueryRun
            A handle for polling status and fetching results. No request is
            sent until the handle is used.
        """
        return QueryRun(self._transport, id=query_id, environment=environment)

    def cancel(self, environment: str, query_id: str) -> QueryStatus:
        """Cancel a query by id; the same call as `get(environment, query_id).cancel()`.

        Parameters
        ----------
        environment
            The environment the query runs against.
        query_id
            The query's id.

        Returns
        -------
        QueryStatus
            The query's status after the request: `CANCELLED`, still `RUNNING` (it ends within
            the server's grace period), or the final status of a query that had already ended.

        Raises
        ------
        lakana.errors.NotFound
            If the query does not exist, or you neither submitted it nor hold
            `MANAGE_ENVIRONMENT` on its environment.
        lakana.errors.ValidationError
            If the query is the write of a pipeline task (cancel the run) or a maintenance run
            that has started.
        """
        return self.get(environment, query_id).cancel()
