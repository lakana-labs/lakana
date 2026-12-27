"""The tools that show rows: preview a table, run a query, read its result, stop it.

`QueryRun.page` brings one page of a result as JSON: at most 4 MiB, whatever the size of the
result, with each cell already spelled and cut by the server. Only what fits in one answer is
passed on. The whole result, `QueryRun.result`, is never asked for.
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Annotated, Any

from pydantic import Field

from lakana._models import MaskedColumn, QueryStatus, ResultColumn, ResultPage, WaitingFor
from lakana.errors import Conflict, LakanaError
from lakana.mcp._answers import (
    ROOM,
    Json,
    Shown,
    cursor_at,
    digest_of,
    plain,
    position_of,
    shown,
    text_of,
    weight,
)
from lakana.mcp._tool import Arguments, Call, Cursor, EnvironmentName, TableName, Tool
from lakana.resources.queries import QueryRun

logger = logging.getLogger("lakana.mcp")

MAX_ROWS = 200
"""The most rows of one answer."""

_PREVIEW_ROWS = 100
"""The most rows the API shows of a preview."""

_DEFAULT_ROWS = 50

_MOST_SECONDS = 30.0
"""How long a call waits for a query before it answers with the query's id."""

_FIRST_PAUSE = 0.25
_LONGEST_PAUSE = 2.0
"""Seconds between two looks at a query: the first pause, doubled each time up to the longest."""

_CANCEL_TRIES = 5
_CANCEL_PAUSE = 0.5
"""A query that is being started refuses to be cancelled for a moment: how often to ask, and the
seconds between."""

MAX_CELL_BYTES = 4096
"""The most bytes of one cell; a longer text is shortened, another long value left out."""

_NO_READ = frozenset({"write", "maintenance", "task"})
"""The origins of queries that do more than show somebody rows."""

_CUT: Json = {"cut": True}
"""What the API shows in place of a cell that is too long."""

_NOTE_ROOM = 16 * 1024
"""Kept free for what the note says about columns, whose names may be long."""

_NAMED_COLUMNS = 3
_NAMED_CHARS = 40
"""How many columns a note names for one reason, and the most characters of each name."""

_clock = time.monotonic
_pause = time.sleep

_SQL_HINT = "add a filter, an aggregate or fewer columns to the SQL"


@dataclass(frozen=True)
class QueryAnswer:
    """A query and a page of its rows.

    Parameters
    ----------
    query_id
        The query's id, which `get_query_result` and `cancel_query` take.
    status
        `QUEUED`, `RUNNING` or `SUCCEEDED`; from `cancel_query` also `FAILED` or `CANCELLED`.
        Any other tool answers for a query that failed or was cancelled with an error. `None`
        when the API took the query but could not be asked for its status since: `note` says so.
    waiting_for
        Why a `QUEUED` query has not started; `None` otherwise.
    columns
        The result's columns, in order; `None` until the query has succeeded.
    columns_cut
        How many further columns the result has that did not fit in the answer.
    rows
        The rows, each a list of cells in the order of `columns`, spelled as the REST API spells
        them; `None` until the query has succeeded.
    row_count
        How many rows the whole result has, at most 100 for a preview.
    masked_columns
        The columns whose values a column mask changed for you; `None` when it is not known.
    masked_columns_cut
        How many further masked columns the result has that did not fit in the answer.
    duration_ms
        How long the query ran, in milliseconds.
    """

    query_id: str
    status: str | None
    waiting_for: WaitingFor | None = None
    columns: tuple[ResultColumn, ...] | None = None
    columns_cut: int = 0
    rows: tuple[tuple[Any, ...], ...] | None = None
    row_count: int | None = None
    masked_columns: tuple[MaskedColumn, ...] | None = None
    masked_columns_cut: int = 0
    duration_ms: int | None = None


class PreviewTable(Arguments):
    """The arguments of ``preview_table``."""

    environment: EnvironmentName
    table: TableName
    limit: Annotated[
        int, Field(ge=1, le=_PREVIEW_ROWS, description="The most rows of the answer")
    ] = _DEFAULT_ROWS


class RunQuery(Arguments):
    """The arguments of ``run_query``."""

    environment: EnvironmentName
    sql: Annotated[
        str,
        Field(
            min_length=1,
            description="One SELECT in DuckDB's SQL, with tables by their dotted names, such as "
            "SELECT region, sum(net_amount) FROM gold.fact_sales GROUP BY region",
        ),
    ]
    limit: Annotated[
        int,
        Field(
            ge=1,
            le=MAX_ROWS,
            description="The most rows of the answer; it does not change what the query reads",
        ),
    ] = _DEFAULT_ROWS


class GetQueryResult(Arguments):
    """The arguments of ``get_query_result``."""

    environment: EnvironmentName
    query_id: Annotated[
        str, Field(min_length=1, description="The query_id of run_query or preview_table")
    ]
    limit: Annotated[
        int,
        Field(ge=1, le=MAX_ROWS, description="The most rows of the answer; 100 for a preview"),
    ] = _DEFAULT_ROWS
    cursor: Cursor = None


class CancelQuery(Arguments):
    """The arguments of ``cancel_query``."""

    environment: EnvironmentName
    query_id: Annotated[
        str,
        Field(
            min_length=1,
            description="The query_id of run_query or preview_table, or the id of another query "
            "of yours that reads",
        ),
    ]


class _AgentLeft(LakanaError):
    """Nobody waits for the answer any more."""


class _QueryEnded(LakanaError):
    """The query failed or was cancelled."""


def _follow(call: Call, run: QueryRun, deadline: float) -> QueryStatus:
    """Wait until a query ends, the time is over or the agent leaves.

    Parameters
    ----------
    call
        Who asks.
    run
        The query.
    deadline
        The time, by `_clock`, at which to stop waiting.

    Returns
    -------
    QueryStatus
        The last status read: `SUCCEEDED`, or `QUEUED` or `RUNNING` when the time is over.

    Raises
    ------
    _AgentLeft
        If the agent cancelled the call or left.
    _QueryEnded
        If the query failed or was cancelled, with the API's cause as the code.
    """
    pause = _FIRST_PAUSE
    while not call.left.is_set():
        status = run.status()
        if status.status in {"FAILED", "CANCELLED"}:
            default = f"The query ended without a result ({status.status})."
            cause = status.error_cause or ("cancelled" if status.status == "CANCELLED" else None)
            raise _QueryEnded(status.error_message or default, code=cause)
        left = deadline - _clock()
        if status.status == "SUCCEEDED" or left <= 0:
            return status
        with call.resting():
            call.left.wait(min(pause, left))
        pause = min(pause * 2, _LONGEST_PAUSE)
    raise _AgentLeft("The call was cancelled.")


def _stop(run: QueryRun) -> None:
    """Cancel a query whose result nobody waits for, as Ctrl-C does in ``lakana sql``.

    It asks at once, whether or not the call has a place: the process may end soon. No more calls
    than may wait for a query do so together.

    Parameters
    ----------
    run
        The query.
    """
    for _ in range(_CANCEL_TRIES):
        try:
            run.cancel()
        except Conflict:
            _pause(_CANCEL_PAUSE)
        except LakanaError as exc:
            logger.warning("Query %s could not be cancelled: %s", run.id, type(exc).__name__)
            return
        else:
            return
    logger.warning("Query %s could not be cancelled and may still be running.", run.id)


def _cell(value: object, budget: int) -> Any:  # ruff: ignore[any-type]
    """Shorten one cell, in the form the API itself gives a cell it cut.

    Parameters
    ----------
    value
        The cell as the API sent it.
    budget
        The bytes it may take.

    Returns
    -------
    Any
        The cell when it is small enough, else ``{"cut": true}``, for a text with its start.
    """
    if len(text_of(value).encode()) <= max(budget, len(text_of(_CUT))):
        return value
    if isinstance(value, dict) and set(value) == {"cut", "text"}:
        value = value["text"]
    start = value.encode()[:budget].decode("utf-8", "ignore") if isinstance(value, str) else ""
    return {**_CUT, "text": start} if start else dict(_CUT)


def _row(cells: list[Any], room: float) -> list[Any]:
    """Shorten the cells of a row, further when the row alone would not fit in an answer.

    Parameters
    ----------
    cells
        The cells as the API sent them.
    room
        The bytes the row may take.

    Returns
    -------
    list
        The cells.
    """
    budget = MAX_CELL_BYTES
    while True:
        shortened = [_cell(value, budget) for value in cells]
        if budget == 0 or weight(shortened) <= room:
            return shortened
        budget //= 4


def _fitting(entries: list[Any], room: int) -> list[Any]:
    """Take the first entries of a list that fit.

    Parameters
    ----------
    entries
        The entries.
    room
        The bytes they may take together.

    Returns
    -------
    list
        The entries that fit.
    """
    for count, entry in enumerate(entries):
        room -= weight(entry)
        if room < 0:
            return entries[:count]
    return entries


def _cut_in(value: object) -> bool:
    """Say whether the API or this server cut a cell, or something inside it.

    Parameters
    ----------
    value
        The cell.

    Returns
    -------
    bool
        True for the mark of a cut, at any depth.
    """
    if isinstance(value, dict):
        if value.get("cut") is True and set(value) <= {"cut", "text"}:
            return True
        return any(map(_cut_in, value.values()))
    return isinstance(value, list) and any(map(_cut_in, value))


def _goes_on(cell: object) -> bool:
    """Say whether a cut cell shows how its value starts, so that one can read on after that.

    Parameters
    ----------
    cell
        A cell with something cut in it.

    Returns
    -------
    bool
        True for a text with its start and for a list whose first elements are all there is.
    """
    if isinstance(cell, dict):
        return "text" in cell
    return isinstance(cell, list) and cell[-1] == _CUT and not any(map(_cut_in, cell[:-1]))


def _rest_of(kind: str, *, goes_on: bool) -> str:
    """Say how to read the rest of a cell that was cut.

    Parameters
    ----------
    kind
        The Arrow type of its column.
    goes_on
        What `_goes_on` says of every cut cell of the column.

    Returns
    -------
    str
        The advice, as SQL of DuckDB.
    """
    if kind.startswith("dictionary<values="):
        kind = kind.removeprefix("dictionary<values=")
    outer = kind.partition("<")[0]
    if "list" in outer:
        if goes_on:
            return "read on after the elements shown, such as list_slice(column, 101, 200)"
        return (
            "read a few elements at a time from the first, such as list_slice(column, 1, 5), and "
            "a long one by its position, such as column[1]"
        )
    if outer == "struct":
        return "name the field you need, such as column.field"
    if outer == "map":
        return "name the key you need, such as column['key']"
    if "string" in outer:
        if goes_on:
            return "read on after the characters shown, such as substr(column, 1001, 1000)"
        return "read it in parts from its start, such as substr(column, 1, 1000)"
    return "name fewer columns in the SELECT"


def _named(names: list[str]) -> str:
    """Name some columns in a note.

    Parameters
    ----------
    names
        Their names.

    Returns
    -------
    str
        The first names, long ones shortened, and how many more there are.
    """
    shown = [
        f"`{name if len(name) <= _NAMED_CHARS else f'{name[:_NAMED_CHARS]}...'}`"
        for name in names[:_NAMED_COLUMNS]
    ]
    more = len(names) - len(shown)
    return ", ".join(shown) + (f" and {more} more" if more else "")


def _cut_note(columns: list[Json], cut: Mapping[int, bool]) -> str:
    """Say which columns have cells that were cut, and how to read the rest of them.

    Parameters
    ----------
    columns
        The columns of the answer.
    cut
        The positions of those with a cut cell, each with what `_goes_on` says of all of them.

    Returns
    -------
    str
        One sentence for each way to read on.
    """
    ways: dict[str, list[str]] = {}
    for at in sorted(cut):
        way = _rest_of(columns[at]["type"], goes_on=cut[at])
        ways.setdefault(way, []).append(columns[at]["name"])
    return " ".join(
        f'Cells of {_named(names)} are cut and marked {{"cut": true}}: {way}.'
        for way, names in ways.items()
    )


def _digest(run: QueryRun) -> str:
    """Identify a query's result for a cursor.

    Parameters
    ----------
    run
        The query.

    Returns
    -------
    str
        The digest. A stored result never changes, so the query is enough.
    """
    return digest_of("get_query_result", run.environment, run.id)


def _rows_answer(run: QueryRun, page: ResultPage, offset: int, fields: Shown) -> Json:
    """Answer with as many rows of a page as fit.

    Parameters
    ----------
    run
        The query, which has succeeded.
    page
        The page.
    offset
        The row the page starts with.
    fields
        The fields to show.

    Returns
    -------
    dict
        The answer.
    """
    head = plain(
        QueryAnswer(
            query_id=run.id,
            status="SUCCEEDED",
            columns=page.columns,
            rows=(),
            row_count=page.row_count,
            masked_columns=page.masked_columns,
            duration_ms=page.duration_ms,
        ),
        fields,
    )
    every_column, head["columns"] = head["columns"], []
    notes: list[str] = []
    if page.masked_columns is not None:
        masked = _fitting(head["masked_columns"], ROOM // 4)
        head["masked_columns_cut"] = (
            page.masked_columns_cut + len(head["masked_columns"]) - len(masked)
        )
        head["masked_columns"] = masked
    if head["masked_columns_cut"]:
        notes.append(
            f"{head['masked_columns_cut']} further masked columns are not named: masked_columns "
            "is incomplete."
        )
    room = ROOM - _NOTE_ROOM - weight(head)
    # Half for the columns: a row of as many cells, each cut as far as it goes, takes no more.
    columns = _fitting(every_column, room // 2)
    room -= sum(map(weight, columns))
    head["columns"] = columns
    head["columns_cut"] = page.columns_cut + len(every_column) - len(columns)
    if head["columns_cut"]:
        notes.append(
            f"{head['columns_cut']} columns do not fit in the answer: name fewer in the SELECT."
        )
    types_cut = [column.name for column in page.columns[: len(columns)] if column.type_cut]
    if types_cut:
        notes.append(
            f"The type of {_named(types_cut)} is cut: typeof(column) in SQL shows more of it."
        )
    cut: dict[int, bool] = {}
    for row in page.rows:
        given = [plain(cell, {}) for cell in row[: len(columns)]]
        # The API ends a row early when it fills its own page.
        given += [dict(_CUT)] * (len(columns) - len(given))
        # A later row that does not fit starts the next answer, where it is shortened if need be.
        cells = _row(given, math.inf if head["rows"] else room)
        if weight(cells) > room and head["rows"]:
            break
        room -= weight(cells)
        head["rows"].append(cells)
        for at, cell in enumerate(cells):
            if _cut_in(cell):
                cut[at] = cut.get(at, True) and _goes_on(cell)
    if cut:
        notes.append(_cut_note(columns, cut))
    fitted = len(head["rows"])
    full = fitted < len(page.rows)
    if full:
        notes.append(f"Only {fitted} rows fit in one answer.")
    following = offset + fitted if full else page.next_offset
    if following is not None and fitted:
        notes.append(
            f"The result has {page.row_count} rows. For the rows after these pass query_id and "
            f"next_cursor, as `cursor`, to get_query_result; it is often better to {_SQL_HINT}."
        )
    return {
        **head,
        "next_cursor": cursor_at(following, _digest(run)) if following and fitted else None,
        "truncated": bool(
            cut or types_cut or full or head["columns_cut"] or head["masked_columns_cut"]
        ),
        "note": " ".join(notes) or None,
    }


def _open_answer(
    run: QueryRun, status: QueryStatus | None, note: str | None, fields: Shown
) -> Json:
    """Answer with a query's id and without rows.

    Parameters
    ----------
    run
        The query.
    status
        Its last known status; `None` when none could be read since it was submitted.
    note
        Why there are no rows, and what to do; `None` when there is nothing to say.
    fields
        The fields to show.

    Returns
    -------
    dict
        The answer.
    """
    answer = QueryAnswer(
        query_id=run.id,
        status=None if status is None else status.status,
        waiting_for=None if status is None else status.waiting_for,
    )
    return {**plain(answer, fields), "next_cursor": None, "truncated": False, "note": note}


def _result(
    call: Call, run: QueryRun, deadline: float, *, offset: int, limit: int, fields: Shown
) -> Json:
    """Wait for a query and answer with a page of its rows, or with its id when it goes on.

    Parameters
    ----------
    call
        Who asks.
    run
        The query.
    deadline
        The time, by `_clock`, at which to stop waiting.
    offset
        The first row.
    limit
        The most rows.
    fields
        The fields to show.

    Returns
    -------
    dict
        The answer.
    """
    status = _follow(call, run, deadline)
    if status.status != "SUCCEEDED":
        note = (
            f"The query is still {status.status}. Call get_query_result with query_id to go on "
            "waiting for it; do not run it again. cancel_query stops it."
        )
        return _open_answer(run, status, note, fields)
    return _rows_answer(run, run.page(limit=limit, offset=offset), offset, fields)


def _may_pass(error: LakanaError) -> bool:
    """Say whether asking again later may help.

    Parameters
    ----------
    error
        The SDK's error.

    Returns
    -------
    bool
        True when the API could not be reached, was busy or failed.
    """
    return error.status is None or error.status == 429 or error.status >= 500


def _run(call: Call, submit: Callable[[], QueryRun], limit: int, fields: Shown) -> Json:
    """Submit a query and answer with its first rows.

    Parameters
    ----------
    call
        Who asks.
    submit
        Submits it.
    limit
        The most rows.
    fields
        The fields to show.

    Returns
    -------
    dict
        The answer. It names the query even when the API cannot be asked for its result just
        then, since running it once more would cost its work again.

    Raises
    ------
    _AgentLeft
        If the agent cancelled the call or left; the query is cancelled then.
    _QueryEnded
        If the query failed or was cancelled.
    LakanaError
        If the API refuses.
    """
    deadline = _clock() + _MOST_SECONDS
    run = submit()
    try:
        return _result(call, run, deadline, offset=0, limit=limit, fields=fields)
    except _AgentLeft:
        _stop(run)
        raise
    except _QueryEnded:
        raise
    except LakanaError as exc:
        if call.left.is_set():
            _stop(run)
        if not _may_pass(exc):
            raise
        note = (
            "The query was submitted, but Lakana could not be asked for its result just now, so "
            "its status is not known. Call get_query_result with query_id in a moment; do "
            "not run it again."
        )
        return _open_answer(run, None, note, fields)


def _preview_table(call: Call, asked: PreviewTable, fields: Shown) -> Json:
    """Run ``preview_table``.

    Parameters
    ----------
    call
        Who asks.
    asked
        The arguments.
    fields
        The fields to show.

    Returns
    -------
    dict
        The answer.
    """
    return _run(
        call,
        lambda: call.client.tables.preview(asked.environment, asked.table),
        asked.limit,
        fields,
    )


def _run_query(call: Call, asked: RunQuery, fields: Shown) -> Json:
    """Run ``run_query``.

    Parameters
    ----------
    call
        Who asks.
    asked
        The arguments.
    fields
        The fields to show.

    Returns
    -------
    dict
        The answer.
    """
    return _run(
        call,
        lambda: call.client.queries.submit(asked.environment, asked.sql),
        asked.limit,
        fields,
    )


def _get_query_result(call: Call, asked: GetQueryResult, fields: Shown) -> Json:
    """Run ``get_query_result``.

    Parameters
    ----------
    call
        Who asks.
    asked
        The arguments.
    fields
        The fields to show.

    Returns
    -------
    dict
        The answer.
    """
    run = call.client.queries.get(asked.environment, asked.query_id)
    offset = 0 if asked.cursor is None else position_of(asked.cursor, _digest(run))
    deadline = _clock() + _MOST_SECONDS
    return _result(call, run, deadline, offset=offset, limit=asked.limit, fields=fields)


def _cancel_query(call: Call, asked: CancelQuery, fields: Shown) -> Json:
    """Run ``cancel_query``.

    Parameters
    ----------
    call
        Who asks.
    asked
        The arguments.
    fields
        The fields to show.

    Returns
    -------
    dict
        The answer.

    Raises
    ------
    LakanaError
        If the query is not one that only reads, with the code ``not_a_read``.
    """
    run = call.client.queries.get(asked.environment, asked.query_id)
    # The API lets an administrator cancel anybody's query, and shows a status to its submitter
    # only: reading it first keeps an agent to the queries of the person it works for.
    status = run.status()
    # The read of a task is refused as well: without it the person's run fails.
    if status.write_mode or status.maintenance or status.origin in _NO_READ:
        raise LakanaError(
            "This query writes to a table, maintains one or belongs to a run, and an agent may "
            "stop only queries that read. Tell the person you work for if it should be stopped.",
            code="not_a_read",
        )
    status = run.cancel()
    note = None
    if status.status == "RUNNING":
        note = "The query was asked to stop and ends in a moment."
    return _open_answer(run, status, note, fields)


_RESULT_FIELDS = shown(
    "query_id",
    "status",
    "waiting_for.message",
    "columns.name",
    "columns.type",
    "columns_cut",
    "rows",
    "row_count",
    "masked_columns.table",
    "masked_columns.column",
    "masked_columns_cut",
    "duration_ms",
)

_RESULT_NOTES = {
    "rows": "The rows, each a list of cells in the order of columns; null until the query has "
    "succeeded. 64-bit integers, decimals, dates and times are texts, so are NaN and Infinity; "
    'binary is an object with its length in bytes, {"binary": 12}. A cell that was cut is '
    '{"cut": true} with its start as text, or without one when there is none to show; a list that '
    'was cut ends with {"cut": true}.',
    "masked_columns_cut": "How many further masked columns are not named in masked_columns.",
    "row_count": "How many rows the whole result has, at most 100 for a preview.",
    "next_cursor": "Pass it with query_id to get_query_result, as `cursor`, for the next rows; "
    "null when none follow.",
    "waiting_for.message": "Why the query has not started, and what to do.",
    "truncated": "Whether rows, columns, a column's type, masked columns or something in a cell "
    "were cut, here or "
    "by the API. The rows follow with next_cursor; note says how to get the rest.",
    "note": "What is missing and how to get it, or what to do when the query still runs; "
    "otherwise null.",
}

DATA_TOOLS: tuple[Tool, ...] = (
    Tool(
        name="preview_table",
        title="Preview a table",
        description="Show the first rows of a table or view, to see what its values look like. "
        "It runs a query as you: row filters and column masks apply, and masked_columns names "
        "the masked columns. The rows are any 100 of the table at most, not a sample to "
        "calculate with: use run_query for that. Every call runs a query and costs computing "
        "time, for a view as much as its SQL needs.",
        arguments=PreviewTable,
        answer=QueryAnswer,
        listed=False,
        fields=_RESULT_FIELDS,
        run=_preview_table,
        notes=_RESULT_NOTES,
        data=True,
        waits=True,
    ),
    Tool(
        name="run_query",
        title="Run a query",
        description="Run one SELECT in DuckDB's SQL and show its first rows. Read describe_table "
        "first for the columns and what a row stands for, and find_join_path before you join. "
        "Write tables with their namespace, such as gold.fact_sales, without the environment. "
        "Let the query do the work: filter, aggregate and name the columns you need instead of "
        "paging through rows. It runs as you, so row filters and column masks apply. Every call "
        "runs the query and costs computing time. A statement that writes is refused. After 30 "
        "seconds the answer has the query_id and no rows: go on with get_query_result.",
        arguments=RunQuery,
        answer=QueryAnswer,
        listed=False,
        fields=_RESULT_FIELDS,
        run=_run_query,
        notes=_RESULT_NOTES,
        data=True,
        waits=True,
    ),
    Tool(
        name="get_query_result",
        title="Get a query's result",
        description="Show rows of a query that run_query or preview_table started, without "
        "running it again: the next page with cursor, or the result of a query that was still "
        "running. It waits up to 30 seconds for the query to end. Only your own queries can be "
        "read.",
        arguments=GetQueryResult,
        answer=QueryAnswer,
        listed=False,
        fields=_RESULT_FIELDS,
        run=_get_query_result,
        notes=_RESULT_NOTES,
        data=True,
        waits=True,
    ),
    Tool(
        name="cancel_query",
        title="Cancel a query",
        description="Stop a query of yours that is queued or running, when its result is no "
        "longer needed: one of run_query or preview_table, or one that the person you work for "
        "started, as in the web interface; ask before you stop such a one. Only queries that read "
        "can be stopped: one that writes, maintains a table or belongs to a run is refused. A "
        "query that has already ended stays as it is; status says how it ended.",
        arguments=CancelQuery,
        answer=QueryAnswer,
        listed=False,
        fields=shown("query_id", "status"),
        run=_cancel_query,
        read_only=False,
        destructive=True,
        idempotent=True,
        data=True,
    ),
)
"""The tools that show rows, and the one that stops a query."""
