"""The query submission resource of the platform API."""

from __future__ import annotations

import contextlib
import tempfile
import uuid
from collections.abc import Callable, Generator
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import IO, Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.orm import Session

from lakana_core.auth import PrincipalRef
from lakana_core.batches import result_part_location
from lakana_core.catalog.preview import PREVIEW_ROW_LIMIT, previewed_table
from lakana_core.catalog.query_results_sweep import result_can_expire, stored_results_are_there
from lakana_core.catalog.query_service import (
    QUERY_SORTS,
    QueryListItem,
    QueryService,
    WriteTarget,
    refuse_batch_rows,
)
from lakana_core.errors import ConflictError, NotFoundError, ResultGoneError, ValidationError
from lakana_core.identifiers import command_word, shown
from lakana_core.models import QueryOrigin, QueryRun, QueryRunStatus, WriteMode
from lakana_core.result_size import MAX_SCHEMA_BYTES
from lakana_core.runs.waiting import WaitReason
from lakana_core.secrets.keys import KeyProvider
from lakana_core.storage.base import Storage
from lakana_core.storage.resolver import StorageResolver
from lakana_server.api.platform.listing import (
    OneOf,
    OrderParam,
    Page,
    Paging,
    get_paging,
    split_values,
)
from lakana_server.api.platform.schemas import (
    QueryEnvironmentOut,
    QueryListOut,
    QueryListPageOut,
    QueryStatusOut,
    QuerySubmit,
    QuerySubmitOut,
    ResultPageOut,
)
from lakana_server.api.platform.snapshot_ids import snapshot_text, with_snapshot_texts
from lakana_server.api.responses import ErrorOut, errors
from lakana_server.api.routing import AuthenticateFirstRoute
from lakana_server.concurrency import OPEN_RESULT_FILES_PER_PRINCIPAL, ThreadSafeConcurrencyLimiter
from lakana_server.deps import (
    check_statement,
    get_key_provider,
    get_principal,
    get_query_service,
    get_session,
    with_break_glass,
)
from lakana_server.errors import ResultFileLimitError, ResultPageLimitError
from lakana_server.result_files import (
    CSV_MEDIA_TYPE,
    FILE_END_BYTES,
    XLSX_MEDIA_TYPE,
    ResultFileResponse,
    file_pieces,
    read_result,
    refuse_large_schema,
    refuse_unwritable,
    result_file_name,
    write_csv,
    write_xlsx,
)
from lakana_server.result_json import DEFAULT_PAGE_ROWS, MAX_PAGE_ROWS, json_page

router = APIRouter(
    route_class=AuthenticateFirstRoute,
    prefix="/api/v1/environments/{env}/queries",
    tags=["queries"],
    responses=errors(401),
)

all_router = APIRouter(
    route_class=AuthenticateFirstRoute,
    prefix="/api/v1/queries",
    tags=["queries"],
    responses=errors(401),
)
"""The queries of every environment the caller may query, and those environments."""

_SQL_SHOWN = frozenset({QueryOrigin.WRITTEN, QueryOrigin.WRITE})
"""The origins whose SQL the status read gives back: what the submitter wrote themselves."""


_LIST_NAMES = {"query_id": "id", "write_mode": "kind"}
"""What the query list calls the fields of a status that it names differently."""

SHOWN_TO_OTHERS = frozenset(
    name
    for name in QueryStatusOut.model_fields
    if _LIST_NAMES.get(name, name) in QueryListOut.model_fields
)
"""The fields of a status that somebody other than the submitter may see: those the environment's
query list has. A field the list does not have is left out."""


def _status_for_others(run: QueryRun) -> QueryStatusOut:
    """Build the status document of a query run for somebody other than its submitter.

    Parameters
    ----------
    run
        The query run.

    Returns
    -------
    QueryStatusOut
        The fields in `SHOWN_TO_OTHERS`; every other one is `None`. So is `waiting_for`, whose
        numbers are the submitter's own.
    """
    status = _status_out(run, None)
    return QueryStatusOut(**{name: getattr(status, name) for name in SHOWN_TO_OTHERS})


def _status_out(run: QueryRun, waiting: WaitReason | None) -> QueryStatusOut:
    """Build the status document of a query run for its submitter.

    Parameters
    ----------
    run
        The query run.
    waiting
        Why it has not started (`QueryService.waiting_for`), or `None`.

    Returns
    -------
    QueryStatusOut
        Its status, and its error or lineage once finished.
    """
    return QueryStatusOut(
        query_id=str(run.id),
        status=run.status.value,
        error_message=run.error_message,
        lineage=run.lineage_json if run.status == QueryRunStatus.SUCCEEDED else None,
        write_mode=None if run.write_mode is None else run.write_mode.value,
        target=run.target_name,
        rows_written=run.rows_written,
        peak_memory_bytes=run.peak_memory_bytes,
        cpu_seconds=run.cpu_seconds,
        bytes_read=run.bytes_read,
        engine_version=run.engine_version,
        lakana_version=run.lakana_version,
        second_try_threads=run.second_try_threads,
        snapshot_id=snapshot_text(run.snapshot_id),
        watermark=run.watermark,
        schema_diff=run.schema_diff,
        maintenance=with_snapshot_texts(run.maintenance),
        error_cause=run.error_cause,
        origin=run.origin.value,
        sql=run.sql_text if run.origin in _SQL_SHOWN else None,
        created_at=run.created_at,
        started_at=run.started_at,
        finished_at=run.finished_at,
        result_rows=run.result_rows,
        result_bytes=run.result_bytes,
        result_parts=run.result_parts,
        error_line=run.error_line,
        error_column=run.error_column,
        waiting_for=None if waiting is None else waiting.to_json(),
    )


@dataclass(frozen=True)
class QueryFilters:
    """What a list of queries is narrowed to and sorted by.

    The two lists take the same ones: `get_query_filters` declares and documents them once.
    """

    include_ended: bool
    status: list[str]
    submitter: str | None
    origin: list[str]
    since: datetime | None
    sort: str | None
    order: str | None


def get_query_filters(
    include_ended: bool = Query(default=False),
    status: list[str] = Query(default=[], max_length=16),
    submitter: str | None = Query(default=None, max_length=255),
    origin: list[str] = Query(default=[], max_length=16),
    since: datetime | None = None,
    sort: Annotated[str, OneOf(QUERY_SORTS)] | None = None,
    order: OrderParam = None,
) -> QueryFilters:
    """Read the filters and the sort of a list of queries.

    Parameters
    ----------
    include_ended
        Also list the queries that ended in the last 24 hours (or since `since`).
    status
        Only queries in these statuses (`queued`, `running`, `succeeded`, `failed`,
        `cancelled`; any letter case); repeat the parameter or separate the values with commas.
        An ended status lists the ended queries of the last 24 hours (or since `since`), with
        or without `include_ended`.
    submitter
        Only queries submitted by the principal with this name.
    origin
        Only queries of these origins (`written`, `preview`, `check`, `write`, `maintenance`,
        `task`); repeat the parameter or separate the values with commas.
    since
        The ended queries listed are those that ended at or after this ISO 8601 time, with a
        time zone (`2026-10-18T00:00:00Z`), of any age, instead of those of the last 24 hours;
        given, they are listed with or without `include_ended`.
    sort
        `created` (when submitted) or `status`, in one order for every state; without `sort`
        and `order`, the list's own order.
    order
        `asc` or `desc`; by default `desc` for `created`, `asc` for `status`.

    Returns
    -------
    QueryFilters
        What the client asked for, its lists of values flattened.
    """
    return QueryFilters(
        include_ended=include_ended,
        status=split_values(status),
        submitter=submitter,
        origin=split_values(origin),
        since=since,
        sort=sort,
        order=order,
    )


def _query_page(
    environment: str | None,
    filters: QueryFilters,
    paging: Paging,
    principal: PrincipalRef,
    queries: QueryService,
) -> QueryListPageOut:
    """Answer one page of queries: of one environment, or of every one the caller may read.

    Parameters
    ----------
    environment
        Only this environment, refused when the caller may not read it; `None` for every one.
    filters
        The filters and the sort.
    paging
        The page size, and where in the list the page starts.
    principal
        The authenticated caller.
    queries
        The query service.

    Returns
    -------
    QueryListPageOut
        The rows and the cursor of the next page.
    """
    items, next_cursor = queries.list_all_queries_page(
        principal,
        environment=environment,
        limit=paging.limit,
        cursor=paging.cursor,
        include_ended=filters.include_ended,
        status=filters.status,
        submitter=filters.submitter,
        origin=filters.origin,
        since=filters.since,
        sort=filters.sort,
        order=filters.order,
    )
    return QueryListPageOut(
        items=[_list_out(item) for item in items], next_cursor=paging.next(next_cursor)
    )


@router.get("", response_model=QueryListPageOut, responses=errors(403, 404, 503))
def list_queries(
    env: str,
    filters: QueryFilters = Depends(get_query_filters),
    paging: Paging = Depends(get_paging),
    principal: PrincipalRef = Depends(get_principal),
    queries: QueryService = Depends(get_query_service),
) -> QueryListPageOut:
    """List the queries of an environment.

    Lists running queries first, then queued ones, then, when asked, ended ones. Needs
    `SUBMIT_QUERY` on the environment, or `MANAGE_ENVIRONMENT`. A holder of `MANAGE_ENVIRONMENT`
    sees every query of the environment; everyone else sees the queries they submitted. The list
    never shows SQL text, error messages or results. `next_cursor` is the `cursor` of the next page
    and `null` on the last; send the same filters with every page. Answers 404 when the environment
    does not exist, and 422 for an unknown status or origin, a `since` without a time zone, an
    unknown `sort` or `order`, or a cursor of another order. Answers 503 when a manager's page shows
    someone else's queries and the audit entry for that could not be written; nothing is listed
    then.

    Parameters
    ----------
    env
        Environment name.
    filters
        The filters and the sort, the same for one environment and for every one.
    paging
        The page size, and where in the list the page starts.
    principal
        The authenticated caller.
    queries
        The query service for this request.

    Returns
    -------
    QueryListPageOut
        Running first (longest running first), then queued in the order they will be taken,
        then ended ones, newest first.

    Raises
    ------
    lakana_core.errors.PermissionDenied
        Mapped to 403, if the caller may not read queries in this environment (as the status
        read).
    lakana_core.errors.NotFoundError
        Mapped to 404, if the environment does not exist.
    lakana_core.errors.AuditUnavailableError
        Mapped to 503 with `Retry-After`, if a manager's page shows or targets someone else's
        queries and its `ACTIVITY_VIEWED` audit row could not be written; nothing is listed.
    """
    return _query_page(env, filters, paging, principal, queries)


def _list_out(item: QueryListItem) -> QueryListOut:
    """Build one row of a query list.

    Parameters
    ----------
    item
        The row `QueryService` listed.

    Returns
    -------
    QueryListOut
        The row as the routes answer it.
    """
    return QueryListOut(
        id=str(item.id),
        environment=item.environment,
        origin=item.origin,
        submitter=item.submitter,
        kind=item.kind,
        target=item.target,
        status=item.status,
        created_at=item.created_at,
        started_at=item.started_at,
        finished_at=item.finished_at,
        error_cause=item.error_cause,
        waiting_for=None if item.waiting_for is None else item.waiting_for.to_json(),
    )


@all_router.get("", response_model=QueryListPageOut, responses=errors(403, 404, 503))
def list_all_queries(
    environment: str | None = Query(default=None, max_length=255),
    filters: QueryFilters = Depends(get_query_filters),
    paging: Paging = Depends(get_paging),
    principal: PrincipalRef = Depends(get_principal),
    queries: QueryService = Depends(get_query_service),
) -> QueryListPageOut:
    """List the queries of every environment you may query.

    Without `environment`, lists the queries of every environment where you hold
    `SUBMIT_QUERY` or `MANAGE_ENVIRONMENT`, in the order of the list of one environment:
    running, then queued, then (when asked) ended. Where you hold `MANAGE_ENVIRONMENT` you see
    everyone's queries, elsewhere your own; a task's token sees its own. An environment where
    you hold neither is left out, so this is never a 403 or a 404. With `environment`, it
    answers exactly what `GET /api/v1/environments/{env}/queries` answers, with its 403 and
    404, in this body. Each row names its `environment`. Send `next_cursor` back as `cursor`
    with the same filters for the next page; a cursor of the list of one environment is
    refused with 422 here.

    Parameters
    ----------
    environment
        Only this environment.
    filters
        The filters and the sort, the same for one environment and for every one.
    paging
        The page size, and where in the list the page starts.
    principal
        The authenticated caller.
    queries
        The query service for this request.

    Returns
    -------
    QueryListPageOut
        The rows and the cursor of the next page (`null` on the last).

    Raises
    ------
    lakana_core.errors.PermissionDenied
        Mapped to 403, with `environment` only, as the list of one environment.
    lakana_core.errors.NotFoundError
        Mapped to 404, with `environment` only, if it does not exist.
    lakana_core.errors.AuditUnavailableError
        Mapped to 503 with `Retry-After`, if a manager's page shows or targets someone else's
        queries and its `ACTIVITY_VIEWED` audit row could not be written; nothing is listed.
    """
    return _query_page(environment, filters, paging, principal, queries)


@all_router.get("/environments", response_model=Page[QueryEnvironmentOut])
def list_query_environments(
    paging: Paging = Depends(get_paging),
    principal: PrincipalRef = Depends(get_principal),
    queries: QueryService = Depends(get_query_service),
) -> Page[QueryEnvironmentOut]:
    """List the environments where you may submit a query.

    Every environment where you hold `SUBMIT_QUERY`, sorted by name, and whether it is
    protected. Empty when there is none; never a 403.

    Parameters
    ----------
    paging
        The page size, and where in the list the page starts.
    principal
        The authenticated caller.
    queries
        The query service for this request.

    Returns
    -------
    Page of QueryEnvironmentOut
        The environments.
    """
    page = paging.cut(queries.query_environments(principal), lambda env: (env.name,))
    return Page(
        items=[QueryEnvironmentOut(name=env.name, protected=env.protected) for env in page.items],
        next_cursor=page.next_cursor,
    )


@router.post("", response_model=QuerySubmitOut, status_code=202, responses=errors(403, 404))
def submit_query(
    env: str,
    body: QuerySubmit,
    request: Request,
    principal: PrincipalRef = Depends(get_principal),
    queries: QueryService = Depends(get_query_service),
) -> QuerySubmitOut:
    """Submit a query.

    Queues SQL for a worker to run and answers 202 with the query's id; poll its status,
    then fetch its result. Needs `SUBMIT_QUERY` on the environment. Answers 404 when the
    environment does not exist and 422 when the SQL is longer than the server's statement
    limit. A token bound to a task attempt may set `batch_rows` on a read to have the result
    stored in parts; from anyone else, or with a `target`, it is refused with 422.

    Parameters
    ----------
    env
        Environment name.
    body
        The query to submit. A body with `target` enqueues a write run
        .
    request
        The request, used to reach the statement length limit.
    principal
        The authenticated caller.
    queries
        The query service for this request.

    Returns
    -------
    QuerySubmitOut
        The submitted query's id.

    Raises
    ------
    lakana_core.errors.NotFoundError
        Mapped to 404 by `install_exception_handlers`.
    lakana_core.errors.ValidationError
        Mapped to 422: the SQL is longer than `LAKANA_QUERY_LIMITS__MAX_STATEMENT_CHARS`, or
        `batch_rows` comes from anyone but a token bound to a task attempt, is outside 1,000 to
        1,000,000, or comes with a `target`.
    """
    check_statement(request, body.sql)
    if body.target is None:
        run = queries.submit_query(principal, env, body.sql, batch_rows=body.batch_rows)
    else:
        refuse_batch_rows(principal, body.batch_rows, write=True)
        run = queries.submit_write(
            with_break_glass(principal, body.break_glass_reason),
            env,
            body.sql,
            WriteTarget(
                table=body.target.table,
                mode=WriteMode(body.target.mode),
                incremental_key=body.target.incremental_key,
                evolve_schema=body.target.evolve_schema,
            ),
        )
    return QuerySubmitOut(query_id=str(run.id))


@router.get("/{query_id}", response_model=QueryStatusOut, responses=errors(403, 404))
def get_query_status(
    env: str,
    query_id: uuid.UUID,
    principal: PrincipalRef = Depends(get_principal),
    queries: QueryService = Depends(get_query_service),
) -> QueryStatusOut:
    """Show a query's status.

    Needs `SUBMIT_QUERY` on the environment. Only the principal that submitted the query can
    see it; for anyone else the answer is 404, as for a query that does not exist. Besides the
    status, it names the run's `origin`, its times, the size of a stored result and the
    position of a syntax error. It gives back the run's `sql` for `written` and `write` runs
    only; for a preview, a check, maintenance or a task's query it is `null`.

    Parameters
    ----------
    env
        Environment name.
    query_id
        The query's id.
    principal
        The authenticated caller.
    queries
        The query service for this request.

    Returns
    -------
    QueryStatusOut
        The query's status, and its error or lineage once finished.

    Raises
    ------
    lakana_core.errors.NotFoundError
        Mapped to 404 by `install_exception_handlers`, if the query does not
        exist or was submitted by another principal.
    """
    run = queries.get_query_run(principal, env, query_id)
    return _status_out(run, queries.waiting_for(run))


@router.post("/{query_id}/cancel", response_model=QueryStatusOut, responses=errors(403, 404, 409))
def cancel_query(
    env: str,
    query_id: uuid.UUID,
    principal: PrincipalRef = Depends(get_principal),
    queries: QueryService = Depends(get_query_service),
) -> QueryStatusOut:
    """Cancel a query.

    A queued query becomes `CANCELLED` at once. A running one is asked to stop: the answer
    is `RUNNING` and the worker ends it within a few seconds. A query that has already ended
    is answered with its status, which is not an error. The submitter and a holder of
    `MANAGE_ENVIRONMENT` may cancel; anyone else gets 404, and a caller with neither
    `SUBMIT_QUERY` nor `MANAGE_ENVIRONMENT` gets 403. For somebody else's query the answer holds
    what the list of the environment's queries shows, and every other field is null. Answers
    422 for the write of a pipeline task (cancel the run instead) and for a maintenance run that
    has started, and 409 when a worker is starting or finishing the query at that moment: ask for
    the status and cancel again if it still runs.

    Parameters
    ----------
    env
        Environment name.
    query_id
        The query's id.
    principal
        The authenticated caller.
    queries
        The query service for this request.

    Returns
    -------
    QueryStatusOut
        The query's status after the request.

    Raises
    ------
    lakana_core.errors.NotFoundError
        Mapped to 404 by `install_exception_handlers`, exactly as for the status read: if
        the query does not exist, or the caller neither submitted it nor may manage the
        environment.
    lakana_core.errors.PermissionDenied
        Mapped to 403, if the caller may not read queries in this environment.
    lakana_core.errors.ValidationError
        Mapped to 422: the query is the write of a pipeline task (cancel the run), or a
        maintenance run that has started.
    lakana_core.errors.ConflictError
        Mapped to 409: a worker is starting the query or finishing it at this moment, so the
        cancel found its row locked and changed nothing; ask for the status and cancel again
        if it is still running.
    """
    run = queries.cancel_query(principal, env, query_id)
    if run.principal_id != principal.id:
        return _status_for_others(run)
    return _status_out(run, queries.waiting_for(run))


#: What a succeeded run without a result did instead, by write mode (`None` is a read); a verb
#: phrase that follows "Query ID". A test checks that every write mode has one.
_NO_RESULT_CLAUSES: dict[WriteMode | None, str] = {
    None: "has no stored result",
    WriteMode.CREATE: "wrote to a table",
    WriteMode.REPLACE: "wrote to a table",
    WriteMode.APPEND: "wrote to a table",
    WriteMode.MERGE: "wrote to a table",
    WriteMode.HISTORY: "wrote to a table",
    WriteMode.VIEW: "created a view",
    WriteMode.MAINTAIN: "was a maintenance run",
}


ARROW_MEDIA_TYPE = "application/vnd.apache.arrow.file"
"""The media type of the result as an Arrow IPC file."""

_RESULT_CONTENT: dict[int | str, dict[str, Any]] = {
    200: {
        "model": ResultPageOut,
        "description": (
            "The whole result as an Arrow IPC file (`format=arrow`, the default), as CSV "
            "(`format=csv`) or as a spreadsheet (`format=xlsx`), or one page of it as JSON "
            "(`format=json`)."
        ),
        "content": {ARROW_MEDIA_TYPE: {}, CSV_MEDIA_TYPE: {}, XLSX_MEDIA_TYPE: {}},
    }
}
"""The four media types of a result, for the OpenAPI document; JSON is `ResultPageOut`."""

WHOLE_RESULT_TAKES_NO_PAGING = (
    "limit and offset apply to format=json; arrow, csv and xlsx are always the whole result."
)
"""The 422 for `limit` or `offset` with a whole-result format."""

PREVIEW_PAGE_TOO_LONG = (
    f"A preview shows at most {PREVIEW_ROW_LIMIT} rows; ask with limit={PREVIEW_ROW_LIMIT} or less."
)
"""The 422 for a page of a preview with `limit` over the preview's rows."""

_OWN_PAGE_BUSY = "You already have a result page being prepared; wait for it, then try again."
_ALL_PAGES_BUSY = "The server is preparing other result pages; try again in a moment."
_OWN_FILE_BUSY = "You already have a result file being prepared; wait for it, then try again."
_ALL_FILES_BUSY = "The server is preparing other result files; try again in a moment."
_OPEN_FILES_HELD = (
    f"You already have {OPEN_RESULT_FILES_PER_PRINCIPAL} result files being downloaded; finish "
    "or cancel one, then try again."
)


RESULT_IN_PARTS = (
    "This result is stored in {parts} parts; read each with part=0 to part={last} "
    "(`QueryRun.result_part`)."
)
"""The 409 for a whole result, a JSON page, CSV or xlsx of a result stored in parts."""

NOT_IN_PARTS = "This result is one file; read it without part."
"""The 409 for `part` on a result stored whole."""

PART_OUT_OF_RANGE = (
    "This result has {parts} parts, numbered 0 to {last}; part {part} does not exist."
)
"""The 404 for a part number past the last part."""

PART_IS_ARROW = "A part is read whole as an Arrow file; leave format, limit and offset out."
"""The 422 for `part` with another format than Arrow, or with paging."""

PARTS_REMOVED = (
    "The parts of this result were removed when its task ended; run the task again to read them."
)
"""The 410 for a result in parts after `sweep_task_result_parts` removed it."""

RESULT_EXPIRED = (
    "The result of this query has expired: Lakana deletes stored results some time after the query "
    "ended, 30 days unless the operator changed it. Run the query again to get its rows."
)
"""The 410 for a read whose result `sweep_query_results` deleted."""

_RESULT_GONE: dict[int | str, dict[str, Any]] = {
    410: {
        "model": ErrorOut,
        "description": (
            "The result has expired, or it was a task's result in parts and the task has ended."
        ),
    }
}
"""The 410 of the result route, for the OpenAPI document."""


def _part(
    run: QueryRun,
    part: int,
    *,
    storage: Storage,
) -> ResultFileResponse:
    """Stream one part of a result stored in parts, as it is stored.

    Parameters
    ----------
    run
        The succeeded read with `result_parts`, which the caller may read in parts.
    part
        The part's number, from 0.
    storage
        The environment's storage.

    Returns
    -------
    ResultFileResponse
        The part's Arrow IPC file, named ``query-ID-part-NNNNNN.arrow``. It takes no file slot
        and is not recorded as an export: only the task's own token reads it.

    Raises
    ------
    NotFoundError
        If `part` is past the last part (`PART_OUT_OF_RANGE`).
    """
    parts = run.result_parts
    location = run.result_location
    assert parts is not None and location is not None  # nosec B101 -- checked by the route
    if part >= parts:
        raise NotFoundError(PART_OUT_OF_RANGE.format(parts=parts, last=parts - 1, part=part))
    return ResultFileResponse(
        storage.read_chunks(result_part_location(location, part)),
        media_type=ARROW_MEDIA_TYPE,
        file_name=f"query-{run.id}-part-{part:06d}.arrow",
        rows=None,
        arrow_bytes=None,
        close=_nothing,
    )


def _duration_ms(run: QueryRun) -> int | None:
    """Say how long a run ran, in whole milliseconds.

    Parameters
    ----------
    run
        The query run.

    Returns
    -------
    int or None
        `finished_at` minus `started_at`, or `None` when either is not recorded.
    """
    if run.started_at is None or run.finished_at is None:
        return None
    return (run.finished_at - run.started_at) // timedelta(milliseconds=1)


@contextlib.contextmanager
def _expired_when_missing(storage: Storage, run: QueryRun) -> Generator[None]:
    """Answer that a result has expired when its file is gone but the run still names it.

    `sweep_query_results` deletes the file before it clears the run, and may be stopped between.

    Parameters
    ----------
    storage
        The environment's storage.
    run
        The run.

    Yields
    ------
    None
        For the read of the file.

    Raises
    ------
    lakana_core.errors.ResultGoneError
        If the file is missing, the sweep takes such results, and the storage itself is there.
    lakana_core.errors.NotFoundError
        If the file is missing otherwise.
    """
    try:
        yield
    except NotFoundError as exc:
        if result_can_expire(run) and stored_results_are_there(storage):
            raise ResultGoneError(RESULT_EXPIRED) from exc
        raise


def _stored_file(storage: Storage, run: QueryRun, *, environment: str) -> bytes:
    """Read the stored Arrow file of a result, refusing one by its end before the rest is read.

    Parameters
    ----------
    storage
        The environment's storage.
    run
        The run, with a `result_location`.
    environment
        The environment's name, for the refusal's Arrow command.

    Returns
    -------
    bytes
        The whole file.

    Raises
    ------
    lakana_server.result_files.ResultFileRefused
        If the result's column names and types pass `MAX_SCHEMA_BYTES`.
    """
    location = run.result_location
    assert location is not None  # nosec B101 -- the route answered 409 for a run without one
    # A smaller file cannot hold a schema over the limit, so it is not read twice.
    with _expired_when_missing(storage, run):
        if run.result_bytes is None or run.result_bytes > MAX_SCHEMA_BYTES:
            end = storage.read_end(location, FILE_END_BYTES)
            refuse_large_schema(
                end, run.result_bytes, query_id=str(run.id), environment=environment
            )
        return storage.read(location)


def _json_result(
    content: bytes,
    run: QueryRun,
    *,
    environment: str,
    offset: int,
    limit: int,
    preview: str | None,
) -> bytes:
    """Convert one page of a stored Arrow result to bounded JSON.

    Parameters
    ----------
    content
        The stored Arrow IPC file.
    run
        The run it belongs to.
    environment
        The environment's name.
    offset
        The first row of the page.
    limit
        The most rows of the page.
    preview
        The previewed table's dotted name, or `None` for any other run.

    Returns
    -------
    bytes
        The page, as `json_page` writes it.
    """
    result = read_result(content, query_id=str(run.id), environment=environment)
    return json_page(
        result,
        offset=offset,
        limit=limit,
        row_cap=None if preview is None else PREVIEW_ROW_LIMIT,
        duration_ms=_duration_ms(run),
        masked_columns=run.masked_columns,
        preview_table=preview,
    )


def _nothing() -> None:
    """Do nothing: the Arrow result takes no file slot and has nothing of its own to close."""


def _closer(
    target: IO[bytes], open_files: ThreadSafeConcurrencyLimiter, key: uuid.UUID
) -> Callable[[], None]:
    """Make the one function that closes a prepared result file and stops counting it as open.

    Parameters
    ----------
    target
        The temporary file.
    open_files
        The open result files, per principal.
    key
        The principal the file counts against.

    Returns
    -------
    callable
        Closes `target`, then gives back its place in `open_files`. `ResultFileResponse` calls
        it exactly once, when the body ends, fails or is never sent.
    """

    def close() -> None:
        try:
            target.close()
        finally:
            open_files.release(key)

    return close


def _whole_result(
    run: QueryRun,
    env: str,
    result_format: Literal["arrow", "csv", "xlsx"],
    *,
    storage: Storage,
    limiter: ThreadSafeConcurrencyLimiter,
    open_files: ThreadSafeConcurrencyLimiter,
    principal: PrincipalRef,
    queries: QueryService,
    max_result_bytes: int,
) -> ResultFileResponse:
    """Prepare the whole result as a file, record the export, and stream it.

    Every refusal is decided before the export is recorded, and the export is committed before
    the first byte. The Arrow file is streamed from storage as it is stored and takes no file
    slot. CSV and xlsx read the stored file whole, as a JSON page does (the worker bounds its
    size), and are written slice by slice into a temporary file, whose size `max_result_bytes`
    bounds, while they hold one of the caller's file slots; the slot is given back once the file
    is written, and the finished file is then sent from disk in pieces without one. Each such
    file also counts as one of the caller's open result files
    (`OPEN_RESULT_FILES_PER_PRINCIPAL`), from before it is read until the temporary file is
    closed: when the body ends, fails or is never sent, or when preparing it fails. That bounds
    what one person keeps in TMPDIR.

    Parameters
    ----------
    run
        The succeeded read, which the caller may read.
    env
        Its environment.
    result_format
        ``arrow``, ``csv`` or ``xlsx``.
    storage
        The environment's storage.
    limiter
        The file slots.
    open_files
        The open result files per principal.
    principal
        The caller.
    queries
        Records the export.
    max_result_bytes
        `LAKANA_QUERY_LIMITS__MAX_RESULT_BYTES`; a CSV or xlsx file holds at most
        `lakana_server.result_files.FILE_SIZE_FACTOR` times as much.

    Returns
    -------
    ResultFileResponse
        The file, with `Content-Disposition` and the sizes the run recorded.

    Raises
    ------
    ResultFileLimitError
        If the caller already holds `OPEN_RESULT_FILES_PER_PRINCIPAL` open result files, or
        already has a file being prepared, or every slot is taken; before any read or audit.
    lakana_server.result_files.XlsxRefused
        If one sheet cannot hold the result whole.
    lakana_server.result_files.ResultFileRefused
        If a column has a type no CSV or spreadsheet file holds, or the file or one row would
        pass its size limit.
    """
    location = run.result_location
    assert location is not None  # nosec B101 -- the route answered 409 for a run without one
    query_id = str(run.id)
    name = result_file_name(query_id, result_format)
    if result_format == "arrow":
        with _expired_when_missing(storage, run):
            chunks = storage.read_chunks(location)
        try:
            queries.record_export(
                principal, env, run, "arrow", rows=run.result_rows, size_bytes=run.result_bytes
            )
        except BaseException:
            close = getattr(chunks, "close", None)
            if close is not None:
                close()
            raise
        return ResultFileResponse(
            chunks,
            media_type=ARROW_MEDIA_TYPE,
            file_name=name,
            rows=run.result_rows,
            arrow_bytes=run.result_bytes,
            close=_nothing,
        )
    if open_files.try_acquire(principal.id) is not None:
        raise ResultFileLimitError(_OPEN_FILES_HELD, own=True)
    busy = limiter.try_acquire(principal.id)
    if busy is not None:
        open_files.release(principal.id)
        own = busy == "own"
        raise ResultFileLimitError(_OWN_FILE_BUSY if own else _ALL_FILES_BUSY, own=own)
    target = None
    try:
        content = _stored_file(storage, run, environment=env)
        table = read_result(content, query_id=query_id, environment=env)
        refuse_unwritable(table, result_format, query_id=query_id, environment=env)
        # A route defined with `def` already runs in the threadpool, so the file is written
        # off the event loop; the temporary file follows TMPDIR.
        target = tempfile.TemporaryFile()  # ruff: ignore[open-file-without-context-manager] -- the response closes it
        if result_format == "csv":
            write_csv(
                table,
                target,
                query_id=query_id,
                environment=env,
                max_result_bytes=max_result_bytes,
            )
            media_type = CSV_MEDIA_TYPE
        else:
            write_xlsx(
                table,
                target,
                query_id=query_id,
                environment=env,
                max_result_bytes=max_result_bytes,
            )
            media_type = XLSX_MEDIA_TYPE
        queries.record_export(
            principal,
            env,
            run,
            result_format,
            rows=table.num_rows if run.result_rows is None else run.result_rows,
            size_bytes=len(content) if run.result_bytes is None else run.result_bytes,
        )
    except BaseException:
        try:
            if target is not None:
                target.close()
        finally:
            open_files.release(principal.id)
        raise
    finally:
        # The slot bounds the memory of preparing a file; a finished file is sent from disk
        # without one, so a client that reads slowly holds none of the process's slots.
        limiter.release(principal.id)
    return ResultFileResponse(
        file_pieces(target),
        media_type=media_type,
        file_name=name,
        rows=run.result_rows,
        arrow_bytes=run.result_bytes,
        close=_closer(target, open_files, principal.id),
    )


@router.get(
    "/{query_id}/result",
    responses={**_RESULT_CONTENT, **errors(403, 404, 409, 503), **_RESULT_GONE},
)
def get_query_result(
    env: str,
    query_id: uuid.UUID,
    request: Request,
    result_format: Literal["arrow", "json", "csv", "xlsx"] = Query(
        "arrow",
        alias="format",
        description=(
            "`arrow` for the whole result as an Arrow IPC file, `csv` or `xlsx` for the whole "
            "result as CSV or a spreadsheet, `json` for one page."
        ),
    ),
    limit: int | None = Query(
        None,
        ge=1,
        le=MAX_PAGE_ROWS,
        description=(
            f"Rows of a JSON page, 1 to {MAX_PAGE_ROWS} ({PREVIEW_ROW_LIMIT} at most for a "
            f"preview); {DEFAULT_PAGE_ROWS} when left out. Only with `format=json`."
        ),
    ),
    offset: int | None = Query(
        None,
        ge=0,
        description="The first row of a JSON page, 0 or more; 0 when left out. Only with "
        "`format=json`.",
    ),
    part: int | None = Query(
        None,
        ge=0,
        description=(
            "One part, from 0, of a result a task's read stored in parts (`batch_rows`), as an "
            "Arrow IPC file. Only for such a result, and only for the task's own token."
        ),
    ),
    principal: PrincipalRef = Depends(get_principal),
    queries: QueryService = Depends(get_query_service),
    session: Session = Depends(get_session),
    key_provider: KeyProvider = Depends(get_key_provider),
) -> Response:
    """Fetch a query's result.

    Returns the rows of a finished read as a whole file: an Arrow IPC file (the default), CSV
    (`format=csv`: RFC 4180, UTF-8 without a byte-order mark, values verbatim) or a spreadsheet
    (`format=xlsx`: one sheet below a header row; numbers a spreadsheet would round, NaN and
    infinity are text, a timestamp with a time zone is in UTC). A file is always the whole result,
    never a page; it is streamed, so no `Content-Length` is promised. It names itself in
    `Content-Disposition` (`query-ID.arrow`, `.csv`, `.xlsx`) and carries the run's row count and
    Arrow size as `X-Result-Rows` and `X-Result-Arrow-Bytes` when the run recorded them. Each
    download of a file is audited as `QUERY_RESULT_EXPORTED`, except an Arrow download by a token
    bound to a task attempt. With `format=json` it returns one page as JSON: at most `limit` rows (1
    to 1,000, 100 by default) from `offset`, and for a preview at most its 100 rows. The JSON page
    is bounded: at most 4 MiB, each cell at most 64 KiB, with cut values marked; it names the
    columns masked for you and, for a preview, the table; it is not audited as an export. Needs
    `SUBMIT_QUERY` on the environment. Only the submitter can fetch the result; for anyone else the
    answer is 404. Answers 409 unless the query has succeeded, or when it succeeded without being a
    read (it wrote to a table, created a view or was maintenance): only a read has result rows.
    Answers 422 for `limit` or `offset` with a file, for a preview's page longer than 100 rows, and
    for a spreadsheet of more than 1,048,575 rows or 16,384 columns or with a value longer than
    32,767 characters, naming the CSV download instead, and for a CSV or spreadsheet of a column
    whose type no file holds, of more than 8 times `LAKANA_QUERY_LIMITS__MAX_RESULT_BYTES`, or with
    a row that takes more than 64 MiB of memory to write, naming the Arrow download, and for a
    page or a file of columns whose names and types take more than 64 MiB. A result a task's read
    stored in parts (`batch_rows`) is read one part at a time with `part` (from 0), each an Arrow
    IPC file, only by the task's own token bound to its attempt (anyone else gets 404); without
    `part` it answers 409 naming the parts, a part past the last 404, and once the task ended and
    its parts were removed, 410. A part is not audited as an export. Answers 429 with `Retry-After:
    1` while you already have a JSON page or a CSV or spreadsheet file being prepared or 2 of your
    CSV or spreadsheet files are still being downloaded, and 503 while the server is preparing as
    many as it allows at once.

    Parameters
    ----------
    env
        Environment name.
    query_id
        The query's id.
    request
        The request, used to reach the JSON page and result file limiters.
    result_format
        ``arrow`` (the default), ``csv``, ``xlsx`` or ``json``, from the `format` query
        parameter.
    limit
        The rows of a JSON page; `DEFAULT_PAGE_ROWS` when not given.
    offset
        The first row of a JSON page; 0 when not given.
    part
        One part of a result stored in parts, from 0; `None` for a result stored whole.
    principal
        The authenticated caller.
    queries
        The query service for this request.
    session
        The current request's database session, used to resolve the
        environment's storage the same way `get_catalog` does — this
        endpoint reads through `Storage.read`, never a raw filesystem path,
        because the worker writes the result through `Storage.write` and
        `run.result_location` is a root-relative path, not an absolute one
        (it must work identically for a local or an S3 environment).
    key_provider
        Decrypts the environment's storage credentials if it is a
        secret-backed environment — the query's own execution already
        used the same credentials, so its result lives behind them too.

    Returns
    -------
    Response
        The whole result as a streamed file (`ResultFileResponse`), or one page of it as
        UTF-8 JSON (`ResultPageOut`).

    Raises
    ------
    lakana_core.errors.NotFoundError
        Mapped to 404 by `install_exception_handlers`, if the query does not
        exist or was submitted by another principal; nothing is audited as an export. Also
        for a result in parts read by anything but a token bound to a task attempt, and for a
        part past the last (`PART_OUT_OF_RANGE`).
    lakana_core.errors.ConflictError
        Mapped to 409, if the query has not finished yet, or if it succeeded but is not a
        read (it wrote to a table, created a view or was a maintenance run): only a read has
        result rows, and the message names ``lakana query status ID --env ENV`` to see what
        it did. Also for a result in parts read without `part` (`RESULT_IN_PARTS`), and for
        `part` on a result stored whole (`NOT_IN_PARTS`).
    lakana_core.errors.ResultGoneError
        Mapped to 410: the result was deleted after its kept period (`RESULT_EXPIRED`), or its
        parts were removed when its task ended (`PARTS_REMOVED`).
    lakana_core.errors.ValidationError
        Mapped to 422: `limit` or `offset` with a whole-result format
        (`WHOLE_RESULT_TAKES_NO_PAGING`), a preview's page longer than its rows
        (`PREVIEW_PAGE_TOO_LONG`), or `part` with another format than Arrow or with paging
        (`PART_IS_ARROW`).
    lakana_server.result_files.XlsxRefused
        Mapped to 422, before the first byte and with no export recorded: the result has more
        rows or columns than one sheet holds, or a value longer than a cell. The message names
        ``lakana query result ID --env ENV --format csv --output-file query-ID.csv`` instead.
    lakana_server.result_files.ResultFileRefused
        Mapped to 422, before the first byte and with no export recorded: a column has a type
        that neither CSV nor a spreadsheet holds, or the file or one row would pass its size
        limit. The message names the Arrow download instead.
    lakana_server.errors.ResultPageLimitError
        With `Retry-After: 1`: 429 when the caller already has a JSON page being prepared, 503
        when every slot of this process is taken. The slot is given back once the
        page's bytes are built, before they are sent.
    lakana_server.errors.ResultFileLimitError
        With `Retry-After: 1`, before any read or audit: 429 when the caller already has a CSV
        or spreadsheet file being prepared (one at a time), 503 when this process prepares two
        already. The slot is held while the file is written to a temporary file and given back
        before its first byte is sent, so a slow reader holds none. Also 429 when the caller
        already holds 2 prepared files whose responses have not closed them yet (being
        downloaded, or not yet started), which bounds the temporary files one person keeps.
    """
    run = queries.get_query_run(principal, env, query_id)
    if run.batch_rows is not None and (
        principal.task_scope is None or principal.task_scope.bound is None
    ):
        # Parts are for the task attempt that asked for them, from submission on (also while
        # it runs or after it failed); to anyone else, even the same person with another
        # token, the run is not there.
        raise NotFoundError(f"No query run {query_id} in {env!r}.")
    if run.status != QueryRunStatus.SUCCEEDED:
        raise ConflictError(f"Query {query_id} has not succeeded yet (status: {run.status.value}).")
    if run.result_parts is not None:
        if run.result_location is None:
            raise ResultGoneError(PARTS_REMOVED)
        if part is None:
            raise ConflictError(
                RESULT_IN_PARTS.format(parts=run.result_parts, last=run.result_parts - 1)
            )
        if result_format != "arrow" or limit is not None or offset is not None:
            raise ValidationError(PART_IS_ARROW)
        return _part(
            run, part, storage=StorageResolver(session, key_provider).for_environment(env).storage
        )
    if part is not None:
        raise ConflictError(NOT_IN_PARTS)
    if run.result_location is None:
        if result_can_expire(run):
            raise ResultGoneError(RESULT_EXPIRED)
        # A succeeded write, view or maintenance run (also one the scheduler's sweep ended) and
        # the count query of a check never have one.
        raise ConflictError(
            f"Query {query_id} {_NO_RESULT_CLAUSES[run.write_mode]}, so it has no result rows to "
            "download. "
            f"See what it did with: lakana query status {query_id} --env "
            f"{command_word(shown(env))}"
        )
    if result_format != "json":
        if limit is not None or offset is not None:
            raise ValidationError(WHOLE_RESULT_TAKES_NO_PAGING)
        return _whole_result(
            run,
            env,
            result_format,
            storage=StorageResolver(session, key_provider).for_environment(env).storage,
            limiter=request.app.state.result_file_limiter,
            open_files=request.app.state.open_result_file_limiter,
            principal=principal,
            queries=queries,
            max_result_bytes=request.app.state.settings.query_limits.max_result_bytes,
        )
    preview = previewed_table(run)
    if preview is not None and limit is not None and limit > PREVIEW_ROW_LIMIT:
        raise ValidationError(PREVIEW_PAGE_TOO_LONG)
    limiter: ThreadSafeConcurrencyLimiter = request.app.state.json_page_limiter
    busy = limiter.try_acquire(principal.id)
    if busy is not None:
        own = busy == "own"
        raise ResultPageLimitError(_OWN_PAGE_BUSY if own else _ALL_PAGES_BUSY, own=own)
    try:
        resolved = StorageResolver(session, key_provider).for_environment(env)
        body = _json_result(
            _stored_file(resolved.storage, run, environment=env),
            run,
            environment=env,
            offset=0 if offset is None else offset,
            limit=DEFAULT_PAGE_ROWS if limit is None else limit,
            preview=preview,
        )
    finally:
        limiter.release(principal.id)
    return Response(content=body, media_type="application/json")
