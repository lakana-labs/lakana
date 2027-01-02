"""History: keep every version of a dimension's rows (SCD type 2), in one governed commit.

A history write receives the current state of every row of a dimension (the batch) and compares
it with the table's open versions, the rows whose `is_current` is true. A key the table has no
open version of opens one; a key whose values changed closes its open version (`valid_to` set,
`is_current` false) and opens a new one; a key whose values are the same is left alone; with
`close_missing` a key the batch lacks has its open version closed at the run clock. Nothing is
deleted. Each version carries `valid_from`, `valid_to`, `is_current` and a surrogate key,
`<table>_key`, a hash of the natural key and `valid_from` that stays the same across releases.

The comparison and the hash run in this process with pyarrow; `stage_history` stages the closed
and the opened rows on a `StaticTable` and folds pyiceberg's snapshots into one with merge's fold,
so `CatalogService.history` commits one snapshot through the governed compare-and-swap.
"""

from __future__ import annotations

import decimal
import functools
import hashlib
import json
import uuid
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from datetime import UTC, datetime
from typing import Any, Literal

import pyarrow as pa
import pyarrow.compute as _compute
from pyiceberg.expressions import And, EqualTo, GreaterThan, In, Or
from pyiceberg.io import FileIO
from pyiceberg.io.pyarrow import ArrowScan, _read_all_delete_files, schema_to_pyarrow
from pyiceberg.manifest import DataFileContent, ManifestEntry
from pyiceberg.schema import Schema
from pyiceberg.table import DataScan
from pyiceberg.table.metadata import TableMetadata
from pyiceberg.table.snapshots import Snapshot
from pyiceberg.table.update import AddSnapshotUpdate, TableRequirement, TableUpdate
from pyiceberg.types import BooleanType, NestedField, StringType, TimestamptzType
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from lakana_core.auth import RunContext
from lakana_core.catalog.append import validate_arrow_schema
from lakana_core.catalog.attempt_stamp import TASK_RUN_PROPERTY
from lakana_core.catalog.compaction import last_data_snapshot
from lakana_core.catalog.datafiles import CheckedManifests, manifest_entries
from lakana_core.catalog.keep_values import naming_table, refuse_same_names
from lakana_core.catalog.merge import (
    MAX_OPEN_BYTES_SETTING,
    SDK_ADVICE,
    MergeAdvice,
    _delete_snapshot_files,
    _delete_staged,
    _mib,
    _shown,
    _static,
    check_merge_batch,
    fold_snapshots,
)
from lakana_core.catalog.schema_compat import (
    SchemaDiff,
    arrow_to_iceberg_schema,
    arrow_to_iceberg_type,
)
from lakana_core.catalog.writes import max_rows_message
from lakana_core.errors import UnsupportedTableError, ValidationError
from lakana_core.identifiers import command_word
from lakana_core.models import Run, TaskRun
from lakana_core.projects.history_columns import (
    IS_CURRENT,
    VALID_FROM,
    VALID_TO,
    added_columns,
    reserved_name_message,
    surrogate_column,
    valid_from_column_message,
    valid_from_key_message,
)
from lakana_core.stored_names import HISTORY_KEY

pc: Any = _compute
# pyarrow ships no stubs; its compute functions are registered at import time, which ty cannot see.
# One alias for the ~30 calls here is a deliberate departure from the per-line ty-ignore
# precedent (unresolved-attribute) in `lakana/cli/load.py` and `lakana/cli/_files.py`: it reads
# better, at the price of unchecked arguments to `pc` functions.

HISTORY_KEY_PROPERTY = HISTORY_KEY.name
"""The table property a history table's create sets: its key columns, as a JSON list."""

UTC_MICROS = pa.timestamp("us", tz="UTC")
"""The Arrow type of `valid_from` and `valid_to`: Iceberg's `timestamptz`."""

EARLIEST_START = datetime(1, 1, 1, tzinfo=UTC)
"""Where a key's first version starts, with the run clock and with `valid_from:` (decision Q7).

A key the table has never held gets a first version that reaches back to the earliest time, so
every fact row finds a version once its key exists; only later versions (a change, or a key that
comes back after it was closed) start at the run clock or the `valid_from:` value.
"""

KEY_TYPE_MESSAGE = (
    "key column `{column}` has type {type}; a history key must be a string, an integer, a "
    "decimal, a date, a timestamp, a boolean or binary. Cast it in the SELECT, for example "
    "{cast}."
)
"""A natural key column the surrogate key cannot encode; `{cast}` is the cast to write."""

RUN_WROTE_MESSAGE = (
    "This run already wrote this table's history (the current snapshot of {table} is its write), "
    "and a run opens at most one version per key. Start a new run to record the newer values."
)
"""A second history write of one run that would change the table again (decision 15)."""

_KEY_PREFIX = b"lakana-history-key-v1\x00"
"""The bytes every surrogate key's input starts with; `v1` names the encoding."""

_ROW = "__lakana_row"
"""The batch's row number in the diff's join (made unique among the key columns by `_unused`)."""

_OPEN = "__lakana_open"
"""The open version's row number in the diff's join (made unique by `_unused`)."""

_END = "__lakana_end"
"""A returning key's last `valid_to` in its join (made unique by `_unused`)."""


def shown_type(kind: pa.DataType) -> str:
    """Name an Arrow type the way the catalog names the column's type.

    Parameters
    ----------
    kind
        The type.

    Returns
    -------
    str
        The Iceberg name (``double``, ``string``, ``decimal(10, 2)``), ``list<…>``, ``map<…>`` or
        ``struct<…>`` for a nested type, or Arrow's own name for a type a table cannot store.
    """
    if pa.types.is_list(kind) or pa.types.is_large_list(kind):
        return f"list<{shown_type(kind.value_type)}>"
    if pa.types.is_map(kind):
        return f"map<{shown_type(kind.key_type)}, {shown_type(kind.item_type)}>"
    if pa.types.is_struct(kind):
        return "struct<" + ", ".join(f"{f.name}: {shown_type(f.type)}" for f in kind) + ">"
    try:
        return str(arrow_to_iceberg_type(kind, ""))
    except ValidationError:
        return str(kind)


def shown_clock(clock: datetime) -> str:
    """Write the run clock the way the messages show it.

    Parameters
    ----------
    clock
        The run clock, UTC.

    Returns
    -------
    str
        ``2026-10-31T06:00:00Z``.
    """
    return clock.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _rows(count: int) -> str:
    """Say a count of rows, singular for one.

    Parameters
    ----------
    count
        The number of rows.

    Returns
    -------
    str
        ``1 row`` or ``3 rows``.
    """
    return f"{count} row" if count == 1 else f"{count} rows"


def _plain(column: pa.Array) -> pa.Array:
    """Drop an extension type (a uuid) to its storage, which pyarrow compares and joins.

    Parameters
    ----------
    column
        One column, contiguous.

    Returns
    -------
    pa.Array
        The column, or its storage.
    """
    return column.storage if isinstance(column, pa.ExtensionArray) else column


def _unused(name: str, taken: Collection[str]) -> str:
    """Pick a name for an internal column that no key column carries.

    Parameters
    ----------
    name
        The preferred name.
    taken
        The names of the columns it joins.

    Returns
    -------
    str
        `name`, with underscores put in front until it is not in `taken`.
    """
    while name in taken:
        name = f"_{name}"
    return name


def _decimal_text(value: decimal.Decimal, scale: int) -> bytes:
    """Write a decimal as plain ASCII digits with exactly its column's scale.

    The text is made from the unscaled integer, never from pyarrow's formatting (which switches
    to an exponent for small values). A negative scale has no fractional digits: the value is
    written as the integer it stands for (`12300` in `decimal(5, -2)`).

    Parameters
    ----------
    value
        The value, as pyarrow reads it from the column.
    scale
        The column's scale.

    Returns
    -------
    bytes
        ``-12.5000000000`` for -12.5 at scale 10; ``0.0000000001`` for 1E-10 at scale 10; ``0``
        for zero at scale 0.
    """
    sign, digits, exponent = value.as_tuple()
    unscaled = int("".join(map(str, digits))) * 10 ** max(int(exponent) + scale, 0)
    if scale <= 0:
        text = str(unscaled * 10 ** (-scale))
    else:
        whole, fraction = divmod(unscaled, 10**scale)
        text = f"{whole}.{fraction:0{scale}d}"
    return (("-" if sign and unscaled else "") + text).encode("ascii")


def _payloads(column: pa.Array, name: str) -> tuple[bytes, list[bytes]]:
    """Encode a natural key column's values as the surrogate key's parts take them.

    Parameters
    ----------
    column
        The column, contiguous, never null (checked before).
    name
        Its name, for the message.

    Returns
    -------
    tuple
        The tag byte and each row's payload.

    Raises
    ------
    ValidationError
        For a type the encoding has no tag for (`KEY_TYPE_MESSAGE`).
    """
    kind = column.type
    if kind == pa.uuid():
        return b"u", _plain(column).to_pylist()
    if pa.types.is_string(kind) or pa.types.is_large_string(kind) or pa.types.is_string_view(kind):
        return b"s", [value.encode("utf-8") for value in column.to_pylist()]
    if pa.types.is_decimal(kind):
        return b"n", [_decimal_text(value, kind.scale) for value in column.to_pylist()]
    for tag, matches in (
        (b"i", pa.types.is_integer),
        (b"d", pa.types.is_date),
        (b"b", pa.types.is_boolean),
    ):
        if matches(kind):
            # pyarrow writes integers without leading zeros, a date as YYYY-MM-DD and a boolean
            # as true or false.
            as_text = pc.cast(column, pa.string()).to_pylist()
            return tag, [value.encode("ascii") for value in as_text]
    if pa.types.is_timestamp(kind):
        # Whatever the column's unit, the payload is microseconds since the epoch (UTC; a
        # timestamp without zone is read as UTC), so one instant gives one key.
        try:
            micros = column.cast(pa.timestamp("us", tz=kind.tz)).cast(pa.int64()).to_pylist()
        except pa.ArrowInvalid:
            raise ValidationError(
                f"key column `{name}` has timestamps finer than microseconds, which a key cannot "
                f"hold; cast it in the SELECT, for example `CAST({name} AS TIMESTAMP)`."
            ) from None
        return b"t", [str(value).encode("ascii") for value in micros]
    if pa.types.is_binary(kind) or pa.types.is_large_binary(kind):
        return b"x", column.to_pylist()
    if pa.types.is_fixed_size_binary(kind):
        return b"x", column.to_pylist()
    if pa.types.is_floating(kind):
        cast = (
            f"`CAST({name} AS DECIMAL(18, 2))` (with the scale its values need) or "
            f"`CAST({name} AS VARCHAR)`"
        )
    else:
        cast = f"`CAST({name} AS VARCHAR)`"
    raise ValidationError(KEY_TYPE_MESSAGE.format(column=name, type=shown_type(kind), cast=cast))


def surrogate_keys(data: pa.Table, key: Sequence[str], starts: pa.Array) -> pa.Array:
    """Compute each row's surrogate key from its natural key and its `valid_from`.

    The input is `_KEY_PREFIX`, then one part per key column in `key` order, then one part for
    `valid_from`; a part is a tag byte, the payload's length as 4 bytes big-endian, and the
    payload. The key is the first 16 bytes of the input's SHA-256, as 32 lowercase hex
    characters.

    Parameters
    ----------
    data
        The rows; carries every key column, none null.
    key
        The natural key's columns.
    starts
        Each row's `valid_from`, `UTC_MICROS`.

    Returns
    -------
    pa.Array
        One string per row.

    Raises
    ------
    ValidationError
        For a key column of a type the encoding has no tag for.
    """
    parts = [_payloads(data.column(column).combine_chunks(), column) for column in key]
    micros = [str(value).encode("ascii") for value in pc.cast(starts, pa.int64()).to_pylist()]
    keys: list[str] = []
    for row, start in enumerate(micros):
        digest = hashlib.sha256(_KEY_PREFIX)
        for tag, values in parts:
            payload = values[row]
            digest.update(tag + len(payload).to_bytes(4, "big") + payload)
        digest.update(b"t" + len(start).to_bytes(4, "big") + start)
        keys.append(digest.hexdigest()[:32])
    return pa.array(keys, pa.string())


def unchanged_rows(new: pa.Table, old: pa.Table, columns: Sequence[str]) -> pa.Array:
    """Say, row by row, whether two tables of the same types hold the same values.

    NULL equals NULL and differs from any value; a float's NaN equals NaN and `-0.0` equals `0.0`;
    every other type compares by value as stored (a decimal at its scale, a string byte for
    byte).

    Parameters
    ----------
    new
        The batch's rows, cast to the table's types.
    old
        The open versions they are compared with, row for row.
    columns
        The columns to compare.

    Returns
    -------
    pa.Array
        One boolean per row, never null; true where every column is the same.
    """
    same = pa.repeat(pa.scalar(True), new.num_rows)
    for column in columns:
        same = pc.and_(same, _same_values(new.column(column), old.column(column)))
    return same


def _same_values(new: pa.ChunkedArray, old: pa.ChunkedArray) -> pa.Array:
    """Say, value by value, whether two columns of one type hold the same values.

    Parameters
    ----------
    new
        The batch's values.
    old
        The open versions' values, row for row.

    Returns
    -------
    pa.Array
        One boolean per value, never null, as `unchanged_rows` compares.
    """
    ours = _plain(new.combine_chunks())
    theirs = _plain(old.combine_chunks())
    equal = pc.or_(
        pc.fill_null(pc.equal(ours, theirs), False),
        pc.and_(pc.is_null(ours), pc.is_null(theirs)),
    )
    if pa.types.is_floating(ours.type):
        both_nan = pc.fill_null(pc.and_(pc.is_nan(ours), pc.is_nan(theirs)), False)
        equal = pc.or_(equal, both_nan)
    return equal


def check_history_batch(
    data: pa.Table,
    key: Sequence[str],
    *,
    table: str,
    valid_from: str | None,
    close_missing: bool,
    advice: MergeAdvice = SDK_ADVICE,
) -> None:
    """Refuse a batch a history write cannot apply, before anything is read; counts, never values.

    Parameters
    ----------
    data
        The asset's result, metadata stripped, with its `valid_from:` column if it has one.
    key
        The natural key's columns.
    table
        The table's dotted name, for the messages.
    valid_from
        The `valid_from:` column, or `None` for the run clock.
    close_missing
        Whether keys the batch lacks are closed.
    advice
        How a repeated key and an empty batch with `close_missing` are explained (`SQL_ADVICE`
        for a SQL asset's run).

    Raises
    ------
    ValidationError
        For an empty batch with `close_missing`; a column named like an added column (in any
        case); a `valid_from` column that is missing or a key column; a column a table cannot
        store; a key column that is missing, nested, null, repeated, a uuid or of a type the
        surrogate key cannot encode; or a nested column.
    """
    if close_missing and data.num_rows == 0:
        raise ValidationError(advice.empty_close.format(table=table))
    reserved = {name.casefold() for name in added_columns(table)}
    for name in data.column_names:
        if name.casefold() in reserved:
            raise ValidationError(reserved_name_message(name, table, valid_from=valid_from))
    if valid_from is not None:
        if valid_from in key:
            raise ValidationError(valid_from_key_message(valid_from))
        if valid_from not in data.column_names:
            spelled = next(
                (n for n in data.column_names if n.casefold() == valid_from.casefold()), None
            )
            raise ValidationError(valid_from_column_message(valid_from, table, spelled=spelled))
    for field in data.schema:
        if pa.types.is_nested(field.type):
            raise ValidationError(
                f"Column `{field.name}` has type {shown_type(field.type)}; a history write "
                "compares every column and cannot compare this type. Turn it into a string in "
                f"the SELECT, for example with `to_json({field.name})`."
            )
    stored = data.drop_columns([valid_from]) if valid_from is not None else data
    arrow_to_iceberg_schema(stored.schema)
    check_merge_batch(
        data,
        key,
        table_columns=data.column_names,
        table_name=table,
        advice=advice,
        composite_cap=False,
        write="history",
    )
    for column in key:
        _payloads(data.column(column).combine_chunks().slice(0, 0), column)


def version_starts(data: pa.Table, valid_from: str | None, clock: datetime) -> pa.Array:
    """Compute when each row's new version would start.

    Parameters
    ----------
    data
        The batch, with its `valid_from:` column if it has one.
    valid_from
        That column, or `None` for the run clock.
    clock
        The run clock.

    Returns
    -------
    pa.Array
        One `UTC_MICROS` value per row: the column's value (a date at midnight UTC, a timestamp
        without zone read as UTC), or the clock.

    Raises
    ------
    ValidationError
        For a column that is neither a date nor a timestamp, or holds a timestamp finer than
        microseconds.
    """
    if valid_from is None:
        return pa.repeat(pa.scalar(clock, UTC_MICROS), data.num_rows)
    column = data.column(valid_from).combine_chunks()
    if not (pa.types.is_date(column.type) or pa.types.is_timestamp(column.type)):
        raise ValidationError(
            f"valid_from column `{valid_from}` has type {shown_type(column.type)}; it must be a "
            "date or a timestamp"
        )
    try:
        return pc.cast(column, UTC_MICROS)
    except pa.ArrowInvalid:
        raise ValidationError(
            f"valid_from column `{valid_from}` has timestamps finer than microseconds, which a "
            f"version cannot start at; cast it in the SELECT, for example "
            f"`CAST({valid_from} AS TIMESTAMP)`."
        ) from None


def first_versions(data: pa.Table, *, key: Sequence[str], table: str, starts: pa.Array) -> pa.Table:
    """Turn a batch into a new history table's rows: every row an open version.

    Parameters
    ----------
    data
        The batch without its `valid_from:` column.
    key
        The natural key's columns.
    table
        The table's dotted name.
    starts
        Each row's `valid_from`.

    Returns
    -------
    pa.Table
        The batch's columns, then the surrogate key (required), `valid_from` (required),
        `valid_to` (NULL) and `is_current` (required, true).
    """
    count = data.num_rows
    added = pa.schema(
        [
            pa.field(surrogate_column(table), pa.string(), nullable=False),
            pa.field(VALID_FROM, UTC_MICROS, nullable=False),
            pa.field(VALID_TO, UTC_MICROS),
            pa.field(IS_CURRENT, pa.bool_(), nullable=False),
        ]
    )
    columns = [
        surrogate_keys(data, key, starts),
        starts,
        pa.nulls(count, UTC_MICROS),
        pa.repeat(pa.scalar(True), count),
    ]
    schema = pa.schema([*data.schema, *added])
    return pa.Table.from_arrays([*data.columns, *columns], schema=schema)


def run_clock(session: Session, context: RunContext | None) -> datetime:
    """Read the time a history write opens and closes versions at.

    Parameters
    ----------
    session
        Database session; only reads.
    context
        The acting principal's run context (set by authentication or the worker, never from a
        request), or `None`.

    Returns
    -------
    datetime
        The `started_at` of the run the context's task run belongs to: one clock for every task
        and attempt of a run. The server's UTC time when there is no context, or the run has no
        start recorded.
    """
    if context is not None:
        started = session.execute(
            select(Run.started_at)
            .join(TaskRun, TaskRun.run_id == Run.id)
            .where(TaskRun.id == context.task_run_id)
        ).scalar_one_or_none()
        if started is not None:
            return started.astimezone(UTC)
    return datetime.now(UTC)


@dataclass(frozen=True)
class HistoryPlan:
    """What a history write changes, as rows ready to stage.

    Parameters
    ----------
    closed
        The open versions it closes, with `valid_to` set and `is_current` false, in the table's
        Arrow schema.
    opened
        The versions it opens, with their surrogate keys, in the table's Arrow schema.
    closed_missing
        How many of `closed` are keys the batch no longer returns.
    filled
        The open versions that stay open and take the first value of a column added after
        they were opened (#426), in the table's Arrow schema; rewritten in place.
    """

    closed: pa.Table
    opened: pa.Table
    closed_missing: int
    filled: pa.Table

    @property
    def versions_filled(self) -> int:
        """Count the open versions filled in place.

        Returns
        -------
        int
            The rows of `filled`.
        """
        return self.filled.num_rows

    @property
    def versions_opened(self) -> int:
        """Count the versions opened.

        Returns
        -------
        int
            The rows of `opened`.
        """
        return self.opened.num_rows

    @property
    def versions_closed(self) -> int:
        """Count the versions closed.

        Returns
        -------
        int
            The rows of `closed`.
        """
        return self.closed.num_rows

    @property
    def changed(self) -> bool:
        """Say whether the write changes anything.

        Returns
        -------
        bool
            False when it opens, closes and fills nothing: no snapshot is committed then.
        """
        return bool(self.versions_opened or self.versions_closed or self.versions_filled)


def _numbered(data: pa.Table, key: Sequence[str], name: str) -> pa.Table:
    """Keep a table's key columns and number its rows, for a join.

    Parameters
    ----------
    data
        The table.
    key
        Its key columns.
    name
        The row number column's name.

    Returns
    -------
    pa.Table
        The key columns (extension types as their storage) and the row numbers.
    """
    columns = {column: _plain(data.column(column).combine_chunks()) for column in key}
    return pa.table({**columns, name: pa.array(range(data.num_rows), pa.int64())})


def _count(mask: pa.Array) -> int:
    """Count the true values of a boolean array.

    Parameters
    ----------
    mask
        The array; null counts as false.

    Returns
    -------
    int
        The count.
    """
    return int(pc.sum(pc.cast(pc.fill_null(mask, False), pa.int64())).as_py() or 0)


def check_starts(starts: pa.Array, clock: datetime, valid_from: str | None) -> None:
    """Refuse new versions without a start or with a start after the run clock.

    Parameters
    ----------
    starts
        The `valid_from` of every version the write would open.
    clock
        The run clock.
    valid_from
        The `valid_from:` column; nothing to check for the run clock.

    Raises
    ------
    ValidationError
        For a null start, or one later than the clock.
    """
    if valid_from is None:
        return
    if starts.null_count:
        raise ValidationError(
            f"valid_from column `{valid_from}` is null in {_rows(starts.null_count)}; every "
            "version needs a start"
        )
    future = _count(pc.greater(starts, pa.scalar(clock, UTC_MICROS)))
    if future:
        raise ValidationError(
            f"valid_from column `{valid_from}` is later than the run's start time "
            f"({shown_clock(clock)}) in {_rows(future)}; a version cannot start in the future."
        )


def _check_returning(
    data: pa.Table,
    new_rows: pa.Array,
    starts: pa.Array,
    key: Sequence[str],
    valid_from: str | None,
    last_ends: Callable[[pa.Table, datetime], pa.Table],
    *,
    table: str,
    clock: datetime,
) -> pa.Array:
    """Find the keys that come back, and refuse one with a start before its last version ended.

    Parameters
    ----------
    data
        The batch.
    new_rows
        The batch rows whose key has no open version.
    starts
        Every batch row's new `valid_from`.
    key
        The natural key's columns.
    valid_from
        The `valid_from:` column, or `None` when every start is the run clock; for the message.
    last_ends
        Reads the key columns and `valid_to` of the closed versions of the keys it is given (first
        argument) whose `valid_to` is after the lower bound it is given (second argument; an end
        at or before it cannot conflict, so the read may leave those out), and of each such key's
        closed first version (`valid_from` at `EARLIEST_START`), whatever its end: a key the table
        held and closed always has one, so a key the read does not return was never held. The
        bound is the earliest start among the rows without an open version: the run clock, or
        the smallest declared `valid_from`.
    table
        The table's dotted name, for the message.
    clock
        The run clock, for the message.

    Returns
    -------
    pa.Array
        One boolean per row of `new_rows`: whether its key comes back (the table held it).

    Raises
    ------
    ValidationError
        If a returning key's start is before the latest `valid_to` of its closed versions. With
        the run clock as the start, that means a newer run closed the key.
    """
    wanted = data.select(list(key)).take(new_rows)
    earliest = pc.min(starts.take(new_rows)).as_py()
    ends = last_ends(wanted, earliest)
    if ends.num_rows == 0:
        return pa.repeat(pa.scalar(False), len(new_rows))
    latest = ends.group_by(list(key)).aggregate([(VALID_TO, "max")])
    row_name = _unused(_ROW, key)
    end_name = _unused(_END, [*key, row_name])
    met = _numbered(wanted, key, row_name).join(
        pa.table(
            {
                **{column: _plain(latest.column(column).combine_chunks()) for column in key},
                end_name: latest.column(f"{VALID_TO}_max"),
            }
        ),
        keys=list(key),
        join_type="inner",
    )
    held = pc.is_in(
        pa.array(range(len(new_rows)), pa.int64()), value_set=met.column(row_name).combine_chunks()
    )
    returning = starts.take(new_rows).take(met.column(row_name).combine_chunks())
    overlap = _count(pc.less(returning, met.column(end_name).combine_chunks()))
    if overlap and valid_from is None:
        opens = "row that opens" if overlap == 1 else "rows that open"
        raise ValidationError(
            f"{overlap} {opens} a key again would start at this run's start time "
            f"({shown_clock(clock)}), before the end of the key's last version; a newer run "
            f"already changed {table}. Start a new run."
        )
    if overlap:
        opens = "row that opens" if overlap == 1 else "rows that open"
        raise ValidationError(
            f"valid_from column `{valid_from}` is before the end of the key's last version in "
            f"{overlap} {opens} a key again; versions of one key must not overlap."
        )
    return held


def plan_history(
    data: pa.Table,
    open_versions: pa.Table,
    *,
    key: Sequence[str],
    table: str,
    schema: pa.Schema,
    starts: pa.Array,
    clock: datetime,
    valid_from: str | None,
    close_missing: bool,
    last_ends: Callable[[pa.Table, datetime], pa.Table],
    environment: str,
    waiting: Mapping[str, pa.Array] | None = None,
) -> HistoryPlan:
    """Diff a batch against the open versions and build the rows to close, open and fill.

    A batch row whose key has no open version opens one; one whose values (every column but
    the key) differ from its open version closes it at the new start and opens a new version;
    one whose values are the same is dropped before its start is looked at. With
    `close_missing`, an open version whose key the batch lacks is closed at `clock`. A key the
    table never held opens its first version at `EARLIEST_START`; its declared start is checked
    all the same.

    A cell in `waiting` is a column added after its open version was opened that has had no
    value yet (#426): it matches any value, so it never changes a key. An open version that
    stays open and gets a value for such a cell is filled in place (`HistoryPlan.filled`); one
    that closes for a change in another column keeps NULL there, and its new version has the
    value.

    Parameters
    ----------
    data
        The batch without its `valid_from:` column, cast to the table's types.
    open_versions
        The table's open versions, every column, in `schema`.
    key
        The natural key's columns.
    table
        The table's dotted name.
    schema
        The table's Arrow schema.
    starts
        Each batch row's new `valid_from` (`version_starts`).
    clock
        The run clock.
    valid_from
        The `valid_from:` column, or `None` for the run clock.
    close_missing
        Whether keys the batch lacks are closed.
    last_ends
        Reads the closed versions of keys that come back, as `_check_returning` documents
        (the keys, and the earliest start among them as a lower bound for `valid_to`); called
        only for batch keys without an open version.
    environment
        The table's environment, for the command in a message.
    waiting
        By column, one boolean per open version: whether its cell waits for a first value.

    Returns
    -------
    HistoryPlan
        The rows to close, to open and to fill.

    Raises
    ------
    ValidationError
        For an opened version without a start or starting after `clock` (with `valid_from:`),
        a changed key whose new start is at or before its open version's, an open version that
        `clock` would close or replace although it starts at or after it, and a returning key
        that would start before its last version ended (with the run clock too: a newer run
        closed it), and a key with more than one open version.
    """
    values = [column for column in data.column_names if column not in key]
    row_name = _unused(_ROW, key)
    open_name = _unused(_OPEN, [*key, row_name])
    numbered_open = _numbered(open_versions, key, open_name)
    repeated = numbered_open.group_by(list(key)).aggregate([(open_name, "count")])
    twice = _count(pc.greater(repeated.column(f"{open_name}_count"), 1))
    if twice:
        keys = "key of" if twice == 1 else "keys of"
        have = "has" if twice == 1 else "have"
        raise ValidationError(
            f"{twice} {keys} {table} {have} more than one open version; there must be one per "
            f"key, so nothing was written. {recreate_hint(table, environment)}"
        )
    joined = _numbered(data, key, row_name).join(
        numbered_open,
        keys=list(key),
        join_type="full outer" if close_missing else "left outer",
    )
    rows = joined.column(row_name).combine_chunks()
    opens = joined.column(open_name).combine_chunks()
    both = pc.and_(pc.is_valid(rows), pc.is_valid(opens))
    new_rows = pc.filter(rows, pc.and_(pc.is_valid(rows), pc.is_null(opens)))
    pair_rows, pair_opens = pc.filter(rows, both), pc.filter(opens, both)
    same = pa.repeat(pa.scalar(True), len(pair_rows))
    waiting = dict(waiting or {})
    for column in values:  # one column at a time: the surrogate and added columns are never copied
        alike = _same_values(
            data.column(column).take(pair_rows), open_versions.column(column).take(pair_opens)
        )
        if column in waiting:
            alike = pc.or_(alike, waiting[column].take(pair_opens))
        same = pc.and_(same, alike)
    changed_rows, changed_opens = (
        pc.filter(pair_rows, pc.invert(same)),
        pc.filter(pair_opens, pc.invert(same)),
    )
    missing = pc.filter(opens, pc.is_null(rows)) if close_missing else pa.array([], pa.int64())
    opening = pa.concat_arrays([new_rows, changed_rows])
    check_starts(starts.take(opening), clock, valid_from)
    old_starts = open_versions.column(VALID_FROM).combine_chunks()
    at_clock = pa.scalar(clock, UTC_MICROS)
    if valid_from is not None:
        early = _count(pc.less_equal(starts.take(changed_rows), old_starts.take(changed_opens)))
        if early:
            raise ValidationError(
                f"valid_from column `{valid_from}` is at or before the open version's valid_from "
                f"in {_rows(early)} whose values changed; a new version must start after the one "
                "it closes. Fix the times in the source, or leave `valid_from:` out to use the "
                "run's start time."
            )
        replaced = missing
    else:
        replaced = pa.concat_arrays([changed_opens, missing])
    late = _count(pc.greater_equal(old_starts.take(replaced), at_clock))
    if late:
        versions, start, them = (
            ("open version", "starts", "it") if late == 1 else ("open versions", "start", "them")
        )
        raise ValidationError(
            f"{late} {versions} of {table} {start} at or after this run's start time "
            f"({shown_clock(clock)}); a run that started earlier cannot replace or close {them}. "
            "Start a new run."
        )
    held = pa.array([], pa.bool_())
    if len(new_rows):
        held = _check_returning(
            data, new_rows, starts, key, valid_from, last_ends, table=table, clock=clock
        )
    first = pa.concat_arrays([pc.invert(held), pa.repeat(pa.scalar(False), len(changed_rows))])
    opened_starts = pc.if_else(first, pa.scalar(EARLIEST_START, UTC_MICROS), starts.take(opening))
    opened = first_versions(data.take(opening), key=key, table=table, starts=opened_starts)
    closing = pa.concat_arrays([changed_opens, missing])
    ends = pa.concat_arrays(
        [starts.take(changed_rows), pa.repeat(pa.scalar(clock, UTC_MICROS), len(missing))]
    )
    closed = open_versions.take(closing)
    closed = closed.set_column(closed.schema.get_field_index(VALID_TO), VALID_TO, ends)
    closed = closed.set_column(
        closed.schema.get_field_index(IS_CURRENT),
        IS_CURRENT,
        pa.repeat(pa.scalar(False), len(closing)),
    )
    kept_rows, kept_opens = pc.filter(pair_rows, same), pc.filter(pair_opens, same)
    filled = _filled(data, open_versions, kept_rows, kept_opens, waiting)
    return HistoryPlan(
        closed=closed.select(schema.names).cast(schema),
        opened=opened.select(schema.names).cast(schema),
        closed_missing=len(missing),
        filled=filled.select(schema.names).cast(schema),
    )


def _filled(
    data: pa.Table,
    open_versions: pa.Table,
    rows: pa.Array,
    opens: pa.Array,
    waiting: Mapping[str, pa.Array],
) -> pa.Table:
    """Build the open versions that take a first value of a waiting column, and keep the rest.

    Parameters
    ----------
    data
        The batch.
    open_versions
        The open versions.
    rows
        The batch rows of the keys whose values did not change.
    opens
        Their open versions, pair by pair.
    waiting
        By column, one boolean per open version: whether its cell waits for a first value.

    Returns
    -------
    pa.Table
        The open versions with a waiting cell that the batch gives a value, that value set in
        each such cell; empty when there is none.
    """
    fills = pa.repeat(pa.scalar(False), len(rows))
    for column, cells in waiting.items():
        fills = pc.or_(
            fills, pc.and_(cells.take(opens), pc.is_valid(data.column(column).take(rows)))
        )
    rows, opens = pc.filter(rows, fills), pc.filter(opens, fills)
    filled = open_versions.take(opens)
    for column, cells in waiting.items():
        value = pc.if_else(
            cells.take(opens),
            data.column(column).take(rows).combine_chunks(),
            filled.column(column).combine_chunks(),
        )
        filled = filled.set_column(filled.schema.get_field_index(column), column, value)
    return filled


def recreate_hint(table: str, environment: str) -> str:
    """Tell how to start a history table again: rebuild it from git.

    Parameters
    ----------
    table
        The table's dotted name.
    environment
        Its environment.

    Returns
    -------
    str
        The next step, with the command and what it costs.
    """
    return (
        f"Build it again from git: `lakana table rebuild {command_word(table)} --env "
        f"{command_word(environment)} "
        '--reason "…"` (it drops the table and queues the run that creates it; its history '
        "starts again with that run)."
    )


MAX_OPEN_VERSIONS_SETTING = "LAKANA_RUN__MAX_HISTORY_OPEN_VERSIONS"
"""The setting that caps the open versions of a history write (`RunConfig`)."""

OpenVersionsState = Literal["create", "open", "result", "after"]
"""What `too_many_open_versions_message` counted."""


def too_many_open_versions_message(
    table: str,
    count: int,
    cap: int,
    *,
    state: OpenVersionsState,
    holder: Literal["worker", "server"] = "worker",
) -> str:
    """Refuse a history write that would hold more open versions than the setting allows.

    Parameters
    ----------
    table
        The table's dotted name.
    count
        The open versions (or result rows) counted; more than `cap`, so at least 2.
    cap
        `LAKANA_RUN__MAX_HISTORY_OPEN_VERSIONS`.
    state
        What was counted: ``"create"`` the rows a first run would create the table with,
        ``"open"`` the table's open versions, ``"result"`` the rows of a later run's result (each
        can open a version), ``"after"`` the open versions the planned write would leave.
    holder
        The process that holds the versions: ``"worker"`` (a SQL asset's run) or ``"server"``
        (a write over the REST API).

    Returns
    -------
    str
        The message, naming the count, the setting, the memory it stands for and the fix.
    """
    setting = MAX_OPEN_VERSIONS_SETTING
    head = {
        "create": f"{table} would start with {count} open versions, more than",
        "open": f"{table} has {count} open versions, more than",
        "result": (
            f"The asset's result for {table} has {count} rows, and each can open a version: "
            "more than"
        ),
        "after": f"{table} would have {count} open versions after this write, more than",
    }[state]
    done = "written" if state == "after" else "read or written"
    memory = (
        "the worker's memory limit (LAKANA_WORKER__MEMORY_LIMIT)"
        if holder == "worker"
        else "the memory the server has"
    )
    return (
        f"{head} {setting} ({cap}) allows. A history write holds every open version in the "
        f"{holder}'s memory, roughly 2 GiB per million open versions of 8 columns and more for "
        f"wider rows, so nothing was {done}. Ask an operator to raise {setting} together with "
        f"{memory}."
    )


@dataclass(frozen=True)
class ByteCap:
    """A cap on the bytes of Arrow data a read may hold, with its refusal.

    Parameters
    ----------
    cap
        Most bytes (`RunConfig.max_history_open_bytes`).
    message
        Builds the refusal from the bytes held and `cap`.
    """

    cap: int
    message: Callable[[int, int], str]


def too_many_open_bytes_message(
    table: str,
    read: int,
    cap: int,
    *,
    holder: Literal["worker", "server"],
    what: Literal["open", "ends"] = "open",
) -> str:
    """Refuse a history write whose versions passed the byte cap while being read.

    Parameters
    ----------
    table
        The table's dotted name.
    read
        The bytes of Arrow data held so far; more than `cap`.
    cap
        `LAKANA_RUN__MAX_HISTORY_OPEN_BYTES`.
    holder
        The process that holds the versions: ``"worker"`` (a SQL asset's run) or ``"server"``
        (a write over the REST API).
    what
        What was read: ``"open"`` the open versions, ``"ends"`` the latest end of each key that
        returns (`read_last_ends`).

    Returns
    -------
    str
        The message, naming the bytes, the setting, the process and the two next steps.
    """
    setting = MAX_OPEN_BYTES_SETTING
    memory = (
        "the worker's memory limit (LAKANA_WORKER__MEMORY_LIMIT)"
        if holder == "worker"
        else "the memory the server has"
    )
    shown_cap = _mib(cap).replace(" (", ", ").rstrip(")")
    stopped = (
        f"passed {_mib(read)} of Arrow data, more than {setting} ({shown_cap}) allows, so the read "
        "stopped and nothing was written."
    )
    if what == "ends":
        # Only the key columns and `valid_to` are read, one row per returning key once folded:
        # the dimension's other columns do not count, so narrowing them would not help.
        return (
            f"Reading the closed versions of the keys that return to {table} {stopped} A history "
            f"write holds the key and the latest end of each key that returns in the {holder}'s "
            f"memory. Ask an operator to raise {setting} if {memory} allows it, or write fewer "
            "returning keys at once."
        )
    return (
        f"Reading the open versions of {table} {stopped} A history write holds every open "
        f"version in the {holder}'s memory. Ask an operator to raise {setting} if {memory} "
        "allows it, or narrow the dimension's columns: keep wide text such as descriptions in a "
        "table of its own and join it by the key."
    )


def _live_entries(snapshot: Snapshot, file_io: FileIO) -> Iterator[ManifestEntry]:
    """List the live data and delete file entries of a snapshot's manifests.

    Parameters
    ----------
    snapshot
        The snapshot.
    file_io
        The environment's `FileIO`.

    Yields
    ------
    ManifestEntry
        Each live entry; only manifests are read, never a data file.
    """
    for manifest in snapshot.manifests(file_io):
        yield from manifest_entries(manifest, file_io)


_TRUE = b"\x01"
"""A boolean bound of true, as Iceberg stores it: one byte."""

_FALSE = b"\x00"
"""A boolean bound of false."""


def count_open_versions(
    metadata: TableMetadata, file_io: FileIO, *, table: str, environment: str
) -> int:
    """Count a history table's open versions without reading them.

    The manifests carry each data file's row count and the bounds of `is_current`: a file whose
    lower bound is true holds only open versions, one whose upper bound is false only closed
    ones. A history write never mixes them in one file, so the count usually comes from the
    manifests alone. Only when some file mixes them, or has no bounds (a file another writer
    added), the `is_current` column alone is scanned and its true values counted.

    Parameters
    ----------
    metadata
        The table's current metadata.
    file_io
        The environment's `FileIO`.
    table
        The table's dotted name, for the message.
    environment
        Its environment, for the command in the message.

    Returns
    -------
    int
        The open versions.

    Raises
    ------
    UnsupportedTableError
        If the current snapshot has a live row-level delete file (an Iceberg writer outside
        Lakana): its rows' versions cannot be kept right.
    """
    snapshot = metadata.current_snapshot()
    if snapshot is None:
        return 0
    field_id = metadata.schema().find_field(IS_CURRENT).field_id
    count, mixed = 0, False
    for entry in _live_entries(snapshot, file_io):
        data_file = entry.data_file
        if data_file.content != DataFileContent.DATA:
            raise UnsupportedTableError(
                f"{table} has row-level delete files, which an Iceberg writer outside Lakana "
                "added; a history write cannot keep its versions right with them, so nothing was "
                "read or written. Compact the table with that writer so that no delete files "
                "remain, or build it again from git "
                f"(`lakana table rebuild {command_word(table)} --env {command_word(environment)} "
                '--reason "…"`, which drops '
                "the table and queues the run that creates it; its history starts again with "
                "that run)."
            )
        if (data_file.lower_bounds or {}).get(field_id) == _TRUE:
            count += data_file.record_count
        elif (data_file.upper_bounds or {}).get(field_id) != _FALSE:
            mixed = True
    if not mixed:
        return count
    scan = DataScan(
        table_metadata=metadata,
        io=CheckedManifests(file_io, metadata),
        row_filter=EqualTo(term=IS_CURRENT, value=True),
        selected_fields=(IS_CURRENT,),
    )
    return sum(batch.num_rows for batch in scan.to_arrow_batch_reader())


def not_history_message(table: str, environment: str) -> str:
    """Refuse a history write into a table its first history run did not create.

    Parameters
    ----------
    table
        The table's dotted name.
    environment
        The environment, for the command.

    Returns
    -------
    str
        The message, naming the command that rebuilds the table.
    """
    return (
        f"{table} exists without the columns `write: history` adds; a history table is created "
        f"by its first history run. Build it again from git: "
        f"`lakana table rebuild {command_word(table)} --env {command_word(environment)} --reason "
        '"…"` (it drops the table '
        "and queues the run that creates it, with every row as an open version), or build the "
        "history into a new asset."
    )


def key_changed_message(table: str, stored: Sequence[str], declared: Sequence[str]) -> str:
    """Refuse a history write whose key is not the key the table was built with.

    Parameters
    ----------
    table
        The table's dotted name.
    stored
        The key in the table's `lakana.history-key` property.
    declared
        The key the asset declares now.

    Returns
    -------
    str
        The message.
    """
    return (
        f"{table} keeps its history by {_shown(stored)}, and the asset now declares `key: "
        f"[{', '.join(declared)}]`; a history table keeps its key. Declare the old key again, or "
        "build the new key into a new asset (its history starts with its first run)."
    )


_ADDED_TYPES = {
    VALID_FROM: (TimestamptzType, True),
    VALID_TO: (TimestamptzType, False),
    IS_CURRENT: (BooleanType, True),
}
"""The type and requiredness of the added columns besides the surrogate key (a required string)."""


def check_history_table(
    schema: Schema,
    properties: Mapping[str, str],
    *,
    key: Sequence[str],
    table: str,
    environment: str,
) -> None:
    """Refuse a history write into a table that is not a history table of this key.

    Parameters
    ----------
    schema
        The table's current schema.
    properties
        The table's properties.
    key
        The key the asset declares.
    table
        The table's dotted name.
    environment
        The environment, for the command in the message.

    Raises
    ------
    ValidationError
        If an added column is missing or has another type or requiredness, the key property is
        missing or unreadable (`not_history_message`), or it names another key.
    """
    fields = {field.name: field for field in schema.fields}
    wanted = {surrogate_column(table): (StringType, True), **_ADDED_TYPES}
    for name, (kind, required) in wanted.items():
        field = fields.get(name)
        if field is None or not isinstance(field.field_type, kind) or field.required != required:
            raise ValidationError(not_history_message(table, environment))
    try:
        stored = json.loads(properties.get(HISTORY_KEY_PROPERTY, ""))
    except ValueError:
        stored = None
    if not isinstance(stored, list) or not stored or not all(isinstance(c, str) for c in stored):
        raise ValidationError(not_history_message(table, environment))
    if stored != list(key):
        raise ValidationError(key_changed_message(table, stored, key))


def conform_batch(schema: Schema, data: pa.Table, *, table: str) -> pa.Table:
    """Check a batch against a history table's columns and cast it to their types.

    A column the table lacks is kept, at the end, in its own type: the write adds it
    (`added_schema`, #426). A column the table has but the batch lacks, or one whose type does
    not fit, is refused: a history table keeps its columns.

    Parameters
    ----------
    schema
        The table's current schema.
    data
        The batch without its `valid_from:` column.
    table
        The table's dotted name.

    Returns
    -------
    pa.Table
        The batch in the table's column order and Arrow types (the added columns left out),
        then the columns the table lacks, as they came.

    Raises
    ------
    ValidationError
        If the batch lacks a column the table has (named), or a type does not fit
        (`validate_arrow_schema`'s texts).
    """
    added = set(added_columns(table))
    stored = Schema(*[field for field in schema.fields if field.name not in added])
    names = set(stored.column_names)
    gone = [name for name in stored.column_names if name not in data.column_names]
    if gone:
        changes = ", ".join(f"removed {n}" for n in gone)
        raise ValidationError(
            f"The result does not match {table}'s columns ({changes}); a history table keeps "
            f"its columns: a run may add a column, never remove one. Make the SELECT (or the "
            f"Python asset's result) return every column {table} has, in its type; to drop a "
            "column, build a new history asset (its history starts with its first run)."
        )
    extra = [name for name in data.column_names if name not in names]
    validate_arrow_schema(stored, data.select(stored.column_names))
    target = stored.as_arrow()
    conformed = data.select(target.names).cast(target)
    for name in extra:
        conformed = conformed.append_column(data.schema.field(name), data.column(name))
    return conformed


def added_schema(metadata: TableMetadata, data: pa.Table) -> Schema | None:
    """Build the schema a history write gives its table when the batch adds columns (#426).

    The new columns go after the table's own, optional, with field ids after the table's last
    one, so a dropped column's id is never reused.

    Parameters
    ----------
    metadata
        The table's current metadata.
    data
        The conformed batch (`conform_batch`).

    Returns
    -------
    Schema or None
        The new schema, with the next schema id; `None` when the batch adds no column.

    Raises
    ------
    ValidationError
        If an added column's type has no Iceberg type (`arrow_to_iceberg_type`), an untyped
        `NULL` among them.
    """
    current = metadata.schema()
    names = set(current.column_names)
    extra = [data.schema.field(name) for name in data.column_names if name not in names]
    if not extra:
        return None
    fields = list(current.fields)
    for number, field in enumerate(extra, start=metadata.last_column_id + 1):
        kind = arrow_to_iceberg_type(field.type, field.name)
        fields.append(NestedField(number, field.name, kind, required=False))
    return Schema(
        *fields,
        schema_id=max(s.schema_id for s in metadata.schemas) + 1,
        identifier_field_ids=list(current.identifier_field_ids),
    )


def _stream_batches(scan: DataScan) -> Iterator[pa.RecordBatch]:
    """Read a scan's batches lazily, one data file after another, in the scan's Arrow schema.

    `DataScan.to_arrow_batch_reader` hands every planned file to pyiceberg's thread pool at once,
    and each thread reads its whole file into a list: whatever its consumer keeps, the whole
    scan is read into memory, and a cap counted while consuming bounds nothing. Here a file is
    read only once the batches of the one before it are consumed, and each file batch by batch
    (as pyarrow's scanner gives them), so a reader that stops has read at most one batch more,
    and what the scanner read ahead within the same file.
    It goes through pyiceberg's `ArrowScan` internals (pinned below 0.13; a test counts what is
    read), which apply the row filter, the projection and any delete files as the public reader
    does.

    Parameters
    ----------
    scan
        The scan.

    Yields
    ------
    pa.RecordBatch
        The scan's batches, cast to its projected Arrow schema.
    """
    projected = scan.projection()
    target = schema_to_pyarrow(projected)
    arrow = ArrowScan(scan.table_metadata, scan.io, projected, scan.row_filter, scan.case_sensitive)
    for task in scan.plan_files():
        deletes = _read_all_delete_files(scan.io, [task])
        for batch in arrow._record_batches_from_scan_tasks_and_deletes([task], deletes):
            yield batch.cast(target)


def _read_capped(
    scan: DataScan,
    max_rows: int | None,
    message: Callable[[int], str],
    keep: Callable[[pa.Table], pa.Table] | None = None,
    *,
    byte_cap: ByteCap | None = None,
    fold: Callable[[pa.Table], pa.Table] | None = None,
) -> pa.Table:
    """Read a scan batch by batch, refusing as soon as it passes a row or byte limit.

    Parameters
    ----------
    scan
        The scan.
    max_rows
        Most rows to keep, or `None`; counted before `fold`.
    message
        Builds the refusal from `max_rows`.
    keep
        Picks the rows of each batch that are kept and counted, or `None` for every row.
    byte_cap
        Most bytes of Arrow data (`nbytes`) to hold, with its refusal, or `None`.
    fold
        Reduces what is held to its result, or `None` to hold every row kept. It is applied to
        the folded rows and the batches after them once those batches hold more rows than the
        folded result (so the work stays proportional to the rows read, #433; an empty batch
        never folds), before the byte cap refuses, and at the end: at most about twice the
        folded result and one batch is held.

    Returns
    -------
    pa.Table
        The rows kept (folded, with `fold`).

    Raises
    ------
    ValidationError
        For more rows kept than `max_rows`, with `message`'s text, or more bytes held than
        `byte_cap` allows, with its message, before the rest is read.
    """
    empty = schema_to_pyarrow(scan.projection()).empty_table()
    held = empty if keep is None else keep(empty)  # gives the result its schema
    parts = [held]
    rows = 0
    size = 0
    folded = 0  # the rows of `parts[0]`, the folded result, when `fold` is given
    for batch in _stream_batches(scan):
        part = pa.Table.from_batches([batch])
        if keep is not None:
            part = keep(part)
        rows += part.num_rows
        if max_rows is not None and rows > max_rows:
            raise ValidationError(message(max_rows))
        if part.num_rows == 0:
            continue
        parts.append(part)
        size += part.nbytes
        if fold is not None and (
            _rows_after(parts) > folded or (byte_cap is not None and size > byte_cap.cap)
        ):
            parts = [fold(pa.concat_tables(parts))]
            folded, size = parts[0].num_rows, parts[0].nbytes
        if byte_cap is not None and size > byte_cap.cap:
            raise ValidationError(byte_cap.message(size, byte_cap.cap))
    if fold is not None and len(parts) > 1:
        parts = [fold(pa.concat_tables(parts))]
    return pa.concat_tables(parts)


def _rows_after(parts: Sequence[pa.Table]) -> int:
    """Count the rows held past the first part (`_read_capped`'s batches not folded yet).

    Parameters
    ----------
    parts
        The folded result, then the batches read after it.

    Returns
    -------
    int
        Their rows.
    """
    return sum(part.num_rows for part in parts[1:])


def read_open_versions(
    metadata: TableMetadata,
    file_io: FileIO,
    *,
    max_rows: int | None,
    max_bytes: int | None,
    table: str,
    holder: Literal["worker", "server"],
) -> pa.Table:
    """Read a history table's open versions, every column.

    One scan filtered on `is_current`: a data file whose rows are all closed has `false` as
    both bounds of the column and is skipped, so a long history costs nothing here. The bytes
    read are counted batch by batch, and the read stops as soon as they pass `max_bytes`, so
    at most that and one batch is held. Nothing else is checked here: `plan_history` refuses a
    key with two open versions, and `stage_history` a surrogate key shared by two (the rows a
    write removes and adds must match its plan).

    Parameters
    ----------
    metadata
        The table's current metadata.
    file_io
        The environment's `FileIO`.
    max_rows
        Most open versions to read (`QueryLimitsConfig.max_write_rows`), or `None`.
    max_bytes
        Most bytes of Arrow data to read them into (`RunConfig.max_history_open_bytes`), or
        `None`.
    table
        The table's dotted name, for the message.
    holder
        The process that holds the versions, for the message: ``"worker"`` or ``"server"``.

    Returns
    -------
    pa.Table
        The open versions, in the table's Arrow schema.

    Raises
    ------
    ValidationError
        For more open versions than `max_rows` (`max_rows_message`) or more bytes than
        `max_bytes` (`too_many_open_bytes_message`), refused while reading.
    UnsupportedTableError
        If a data file that is read has a field elsewhere (`keep_values`).
    """
    schema = metadata.schema().as_arrow()
    if metadata.current_snapshot_id is None:
        return schema.empty_table()
    scan = DataScan(
        table_metadata=metadata,
        io=CheckedManifests(file_io, metadata),
        row_filter=EqualTo(term=IS_CURRENT, value=True),
    )
    byte_cap = None
    if max_bytes is not None:
        byte_cap = ByteCap(
            max_bytes,
            lambda read, cap: too_many_open_bytes_message(table, read, cap, holder=holder),
        )
    with naming_table(table):
        return _read_capped(scan, max_rows, max_rows_message, byte_cap=byte_cap).cast(schema)


IN_LIMIT = 10_000
"""Most distinct keys `read_last_ends` narrows its scan with an `In` for.

pyiceberg builds one literal object per value (about 420 MiB per million); above this the
files left by the cheap filter are read whole and joined with the keys.
"""


def read_last_ends(
    metadata: TableMetadata,
    file_io: FileIO,
    wanted: pa.Table,
    after: datetime,
    *,
    key: Sequence[str],
    table: str,
    max_rows: int | None,
    max_bytes: int | None = None,
    holder: Literal["worker", "server"] = "worker",
) -> pa.Table:
    """Read the latest end of some keys among their closed first versions and late ends.

    Two kinds of closed version are read: the first version of each key (`valid_from` at
    `EARLIEST_START`, at most one per key), which tells a key that comes back from one the table
    never held, and the versions that end after `after`. An earlier or equal end cannot overlap
    a version starting at or after `after`, so a long history of a returning key costs no more
    than its first and its recent versions (files whose `valid_from` and `valid_to` bounds
    match neither are skipped). The files are planned with that filter alone first: when none
    is left, as for a table that has closed nothing yet, nothing is read and no key filter is
    built. Otherwise an `In` per key column narrows the scan for at most `IN_LIMIT` keys, and
    each batch is joined with the exact keys before it counts against `max_rows`. Only each
    key's latest `valid_to` is kept: every batch is folded into one row per key as it is read,
    so what is held is bounded by the wanted keys, not by how many versions they have (an old
    `valid_from` matches every closed version). A key the read returns was held by the table
    (its closed first version is always read), one it does not return never was.

    Parameters
    ----------
    metadata
        The table's current metadata.
    file_io
        The environment's `FileIO`.
    wanted
        The keys, one column per key column.
    after
        The earliest start among the rows that open these keys again (`plan_history`'s lower
        bound): the run clock, or the smallest declared `valid_from`.
    key
        The natural key's columns.
    table
        The table's dotted name, for the message.
    max_rows
        Most closed versions to read (`QueryLimitsConfig.max_write_rows`), or `None`.
    max_bytes
        Most bytes of Arrow data to hold (`RunConfig.max_history_open_bytes`), or `None`; a
        backstop, since one row per wanted key is held.
    holder
        The process that holds them, for the message: ``"worker"`` or ``"server"``.

    Returns
    -------
    pa.Table
        The key columns and the latest `valid_to`, one row per wanted key whose closed
        versions include a first version or one that ends after `after`.

    Raises
    ------
    ValidationError
        For more such closed versions than `max_rows` in total, or more bytes held than
        `max_bytes`, refused while reading.
    UnsupportedTableError
        If a data file that is read has a field elsewhere (`keep_values`).
    """
    columns = (*key, VALID_TO)
    target = metadata.schema().select(*columns).as_arrow()
    if metadata.current_snapshot_id is None or wanted.num_rows == 0:
        return target.empty_table()
    late = And(
        EqualTo(term=IS_CURRENT, value=False),
        Or(EqualTo(term=VALID_FROM, value=EARLIEST_START), GreaterThan(term=VALID_TO, value=after)),
    )
    checked = CheckedManifests(file_io, metadata)
    planned = DataScan(table_metadata=metadata, io=checked, row_filter=late).plan_files()
    if next(iter(planned), None) is None:
        return target.empty_table()
    keys = wanted.select(list(key)).group_by(list(key)).aggregate([]).select(list(key))
    keys = keys.cast(pa.schema([target.field(column) for column in key]))
    row_filter = late
    if keys.num_rows <= IN_LIMIT:
        terms = [In(term=column, literals=keys.column(column).to_pylist()) for column in key]
        row_filter = functools.reduce(And, terms, late)
    scan = DataScan(
        table_metadata=metadata, io=checked, row_filter=row_filter, selected_fields=columns
    )
    byte_cap = None
    if max_bytes is not None:
        byte_cap = ByteCap(
            max_bytes,
            lambda read, cap: too_many_open_bytes_message(
                table, read, cap, holder=holder, what="ends"
            ),
        )
    with naming_table(table):
        return _read_capped(
            scan,
            max_rows,
            lambda cap: _too_many_ends(cap, table, after),
            keep=lambda part: part.cast(target).join(keys, keys=list(key), join_type="left semi"),
            byte_cap=byte_cap,
            fold=lambda held: _latest_ends(held, key, target),
        )


def _latest_ends(ends: pa.Table, key: Sequence[str], target: pa.Schema) -> pa.Table:
    """Keep each key's latest `valid_to`.

    Parameters
    ----------
    ends
        Key columns and `valid_to`, any number of rows per key.
    key
        The natural key's columns.
    target
        The result's schema: the key columns, then `valid_to`.

    Returns
    -------
    pa.Table
        One row per key, with its largest `valid_to`.
    """
    latest = ends.group_by(list(key)).aggregate([(VALID_TO, "max")])
    columns = {column: latest.column(column) for column in key}
    return pa.table({**columns, VALID_TO: latest.column(f"{VALID_TO}_max")}).cast(target)


def _too_many_ends(cap: int, table: str, after: datetime) -> str:
    """Say that the keys a run opens again have more closed versions than one write reads.

    Parameters
    ----------
    cap
        The limit (`QueryLimitsConfig.max_write_rows`).
    table
        The table's dotted name.
    after
        The earliest start among the returning rows.

    Returns
    -------
    str
        The refusal, its counts agreeing in number, naming the setting and the two ways out.
    """
    versions = "closed version" if cap == 1 else "closed versions"
    return (
        f"Together, the keys this run opens again have more than {cap} {versions} in {table} "
        "to read (their first versions, and the versions that end after "
        f"{shown_clock(after)}). That is more rows than one write may read (the "
        "max_write_rows setting, a total for all keys), so nothing was committed. Start the "
        "returning versions later (a later `valid_from`), or ask an operator to raise "
        "max_write_rows."
    )


def written_by_run(metadata: TableMetadata, context: RunContext | None) -> bool:
    """Tell whether the table's current snapshot is a write of the acting principal's run.

    The catalog stamps every snapshot a run context commits with its task run, in the claim form
    (a Python task's bound token) and in the query-run form (a SQL task's write run)
    (`attempt_stamp.stamp_snapshots`); no client can set the stamp.

    Parameters
    ----------
    metadata
        The table's current metadata.
    context
        The acting principal's run context, or `None` (no stamp to find).

    Returns
    -------
    bool
        Whether the current snapshot, or the one below the compactions on top of it, carries
        `context`'s task run as `lakana.task-run-id`.
    """
    if context is None or metadata.current_snapshot_id is None:
        return False
    snapshot = last_data_snapshot(metadata)
    summary = snapshot.summary if snapshot is not None else None
    return summary is not None and summary.get(TASK_RUN_PROPERTY) == str(context.task_run_id)


def newest_run_start(session: Session, metadata: TableMetadata) -> datetime | None:
    """Find the latest start among the runs whose tasks wrote the table's snapshots.

    Parameters
    ----------
    session
        Database session; only reads.
    metadata
        The table's current metadata: every snapshot it keeps is looked at, so a compaction on
        top of a run's write does not hide the run.

    Returns
    -------
    datetime or None
        The latest `started_at` of the runs whose task runs stamped a snapshot
        (`TASK_RUN_PROPERTY`, set by the catalog only); `None` when no stamped snapshot belongs
        to a run with a start.
    """
    ids: set[uuid.UUID] = set()
    for snapshot in metadata.snapshots:
        stamp = snapshot.summary.get(TASK_RUN_PROPERTY) if snapshot.summary is not None else None
        try:
            ids.add(uuid.UUID(str(stamp)))
        except ValueError:
            continue
    if not ids:
        return None
    started = session.execute(
        select(func.max(Run.started_at))
        .join(TaskRun, TaskRun.run_id == Run.id)
        .where(TaskRun.id.in_(ids))
    ).scalar_one_or_none()
    return None if started is None else started.astimezone(UTC)


def check_first_versions_order(
    plan: HistoryPlan,
    clock: datetime,
    newest: Callable[[], datetime | None],
    *,
    table: str,
) -> None:
    """Refuse a run that would replace or close first versions a run that started later wrote.

    A first version starts at `EARLIEST_START`, not at the clock of the run that opened it, so
    the rule "a run cannot replace or close a version starting at or after its clock" does not
    see it; this rule asks the runs that wrote the table instead.

    Parameters
    ----------
    plan
        The write's plan.
    clock
        The run clock.
    newest
        Reads the latest start among the runs that wrote the table (`newest_run_start`); called
        only when the plan closes a first version.
    table
        The table's dotted name, for the message.

    Raises
    ------
    ValidationError
        If the plan closes a first version and a run that started after `clock` wrote the table.
    """
    firsts = _count(pc.equal(plan.closed.column(VALID_FROM), pa.scalar(EARLIEST_START, UTC_MICROS)))
    if not firsts:
        return
    later = newest()
    if later is None or later <= clock:
        return
    versions = "first version" if firsts == 1 else "first versions"
    raise ValidationError(
        f"A run that started after this one ({shown_clock(later)}) already wrote {table}, and "
        f"this run ({shown_clock(clock)}) would replace or close {firsts} {versions} that it may "
        "have opened with newer values, so nothing was written. Start a new run."
    )


@dataclass(frozen=True)
class StagedHistory:
    """A history write staged against a table, ready for `CatalogService.commit_table`.

    Parameters
    ----------
    requirements
        What must still hold at the commit.
    updates
        One `AddSnapshotUpdate` and the move of `main` to it.
    discarded
        Files pyiceberg wrote for the snapshots that were folded into one; deleted whether or
        not the commit lands.
    """

    requirements: Sequence[TableRequirement]
    updates: Sequence[TableUpdate]
    discarded: Sequence[str] = ()


def stage_history(
    metadata: TableMetadata,
    metadata_location: str,
    file_io: FileIO,
    plan: HistoryPlan,
    *,
    table: str,
    environment: str,
) -> StagedHistory:
    """Stage a history write as one snapshot, without a catalog behind it.

    The open versions to close or to fill are rewritten copy-on-write with an overwrite whose
    filter matches exactly them (open, and one of their surrogate keys), which adds them back
    closed or filled; then the new versions are appended. pyiceberg stages up to three
    snapshots; `fold_snapshots` turns them into one on the table's current snapshot. Each closed
    or filled row replaces its open self one for one, so the staged snapshot must add exactly
    `versions_opened` rows net; any other count means the filter matched an open version the
    plan did not rewrite (two open versions sharing a surrogate key), and the write is refused
    with every staged file deleted.

    Parameters
    ----------
    metadata
        The table's current metadata, with the write's added columns when it adds some.
    metadata_location
        Its location; an identifier here.
    file_io
        The environment's `FileIO`.
    plan
        What the write changes; `plan.changed` is true.
    table
        The table's dotted name.
    environment
        Its environment, for the command in a message.

    Returns
    -------
    StagedHistory
        What to commit and the files to delete afterwards.

    Raises
    ------
    ValidationError
        If the staged rows do not add `versions_opened` rows net (a shared surrogate key), or
        two fields would get the same name in a data file.
    UnsupportedTableError
        If a data file that is read has a field elsewhere (`keep_values`).
    """
    refuse_same_names(metadata.schema())
    surrogate = surrogate_column(table)
    tx = _static(metadata, metadata_location, file_io).transaction()
    try:
        rewritten = plan.closed
        if plan.versions_filled:
            rewritten = pa.concat_tables([plan.closed, plan.filled])
        if rewritten.num_rows:
            closing = rewritten.column(surrogate).to_pylist()
            with naming_table(table):
                tx.overwrite(
                    rewritten,
                    overwrite_filter=And(
                        EqualTo(term=IS_CURRENT, value=True), In(term=surrogate, literals=closing)
                    ),
                )
        if plan.versions_opened:
            tx.append(plan.opened)
        requirements, updates, discarded = fold_snapshots(tx, metadata, metadata_location, file_io)
    except Exception:
        _delete_staged(tx, file_io)
        raise
    net = _net_records(updates)
    if net != plan.versions_opened:
        _delete_snapshot_files([*tx._updates, *updates], file_io)
        versions = "version" if plan.versions_opened == 1 else "versions"
        raise ValidationError(
            f"This write would change the number of rows in {table} by {net}, but it opens "
            f"{plan.versions_opened} {versions}: an open version shares its surrogate key "
            f"(`{surrogate}`) with another, so closing one would remove both. Nothing was "
            f"written. {recreate_hint(table, environment)}"
        )
    return StagedHistory(requirements=requirements, updates=updates, discarded=discarded)


def _net_records(updates: Sequence[TableUpdate]) -> int:
    """Count the rows the staged snapshots among some updates add, less the rows they remove.

    Parameters
    ----------
    updates
        The updates to commit; only the `AddSnapshotUpdate`s are looked at.

    Returns
    -------
    int
        The summaries' `added-records` less their `deleted-records`.
    """
    net = 0
    for update in updates:
        if isinstance(update, AddSnapshotUpdate):
            summary = update.snapshot.summary or {}
            net += int(summary.get("added-records") or 0) - int(summary.get("deleted-records") or 0)
    return net


def pack_waiting_keys(keys: Iterable[str]) -> bytes:
    """Store surrogate keys as 16 bytes each, for `HistoryWaitingFill.surrogate_keys`.

    Parameters
    ----------
    keys
        Surrogate keys, 32 lowercase hex characters each.

    Returns
    -------
    bytes
        The keys' bytes, sorted, one after the other.
    """
    return b"".join(sorted(bytes.fromhex(key) for key in keys))


def unpack_waiting_keys(packed: bytes) -> list[str]:
    """Read the surrogate keys `pack_waiting_keys` stored.

    Parameters
    ----------
    packed
        The stored bytes.

    Returns
    -------
    list of str
        The keys, as 32 lowercase hex characters each.
    """
    return [packed[start : start + 16].hex() for start in range(0, len(packed), 16)]


def waiting_cells(
    open_versions: pa.Table, schema: Schema, waiting: Mapping[int, bytes], *, table: str
) -> dict[str, pa.Array]:
    """Mark the cells of the open versions that wait for a first value of an added column.

    A cell waits while it is NULL and its version is stored as waiting for the column's field id:
    a version whose key the run that added the column lacked. A version opened later, or one
    the column has had a value in, does not wait: a value there is a change. The keys are
    compared as 16-byte values, the stored bytes read without a copy.

    Parameters
    ----------
    open_versions
        The open versions, in `schema`'s Arrow schema.
    schema
        The table's schema; a stored field id it no longer has is skipped.
    waiting
        The stored keys (`pack_waiting_keys`), by the added column's field id.
    table
        The table's dotted name, for the surrogate column.

    Returns
    -------
    dict
        By column name, one boolean per open version.
    """
    ids = {field.field_id: field.name for field in schema.fields}
    cells: dict[str, pa.Array] = {}
    keys: pa.Array | None = None
    for field_id, packed in waiting.items():
        name = ids.get(field_id)
        if name is None or not packed:
            continue
        if keys is None:
            keys = _key_bytes(open_versions.column(surrogate_column(table)))
        stored = pa.FixedSizeBinaryArray.from_buffers(
            _KEY_BYTES, len(packed) // 16, [None, pa.py_buffer(packed)]
        )
        held = pc.is_in(keys, value_set=stored)
        empty = pc.is_null(open_versions.column(name).combine_chunks())
        cells[name] = pc.and_(pc.fill_null(held, False), empty)
    return cells


_KEY_BYTES = pa.binary(16)
"""A surrogate key as the bytes its 32 hex characters spell."""


def _key_bytes(column: pa.ChunkedArray) -> pa.Array:
    """Turn surrogate keys into their 16 bytes.

    Parameters
    ----------
    column
        The surrogate keys, 32 lowercase hex characters each.

    Returns
    -------
    pa.Array
        One 16-byte value per key.
    """
    return pa.array([bytes.fromhex(key) for key in column.to_pylist()], _KEY_BYTES)


def too_many_waiting_bytes_message(
    table: str, read: int, cap: int, *, holder: Literal["worker", "server"]
) -> str:
    """Refuse a history write whose record of waiting versions passes the byte setting.

    Parameters
    ----------
    table
        The table's dotted name.
    read
        The bytes of the record: 16 per waiting version and added column.
    cap
        `LAKANA_RUN__MAX_HISTORY_OPEN_BYTES`.
    holder
        The process that would hold it: ``"worker"`` or ``"server"``.

    Returns
    -------
    str
        The message, with the next step.
    """
    return (
        f"The record of the open versions of {table} that wait for a first value of an added "
        f"column holds {_mib(read)}, more than LAKANA_RUN__MAX_HISTORY_OPEN_BYTES "
        f"({cap} bytes, {cap / 1024**2:.1f} MiB) allows for it and the open versions together, "
        "so no open version was read and nothing was written. Ask an operator to raise "
        f"LAKANA_RUN__MAX_HISTORY_OPEN_BYTES together with the {holder}'s memory."
    )


def keys_lacked(
    data: pa.Table, open_versions: pa.Table, plan: HistoryPlan, *, key: Sequence[str], table: str
) -> list[str]:
    """Find the open versions that stay open and whose key the batch lacks (#426).

    Only those wait for a first value of an added column: a NULL the batch gives is the value the
    key has, so a later value there is a change. A version the write closes (`close_missing`)
    does not wait.

    Parameters
    ----------
    data
        The batch.
    open_versions
        The open versions the write read.
    plan
        What the write does.
    key
        The natural key's columns.
    table
        The table's dotted name, for the surrogate column.

    Returns
    -------
    list of str
        Their surrogate keys.
    """
    surrogate = surrogate_column(table)
    lacked = pa.table(
        {
            **{c: _plain(open_versions.column(c).combine_chunks()) for c in key},
            surrogate: open_versions.column(surrogate).combine_chunks(),
        }
    ).join(
        pa.table({c: _plain(data.column(c).combine_chunks()) for c in key}),
        keys=list(key),
        join_type="left anti",
    )
    closed = set(plan.closed.column(surrogate).to_pylist())
    return [k for k in lacked.column(surrogate).to_pylist() if k not in closed]


@dataclass(frozen=True)
class HistoryResult:
    """What `CatalogService.history` committed.

    Parameters
    ----------
    snapshot_id
        The new current snapshot; `None` when nothing changed.
    versions_opened
        Versions opened: one per new key and per key whose values changed.
    versions_closed
        Open versions closed: one per key whose values changed and per missing key closed.
    closed_missing
        How many of `versions_closed` were keys the batch no longer returns.
    created
        Whether the write created the table.
    table_id
        The table's id; `None` only where a caller built the result itself.
    versions_filled
        Open versions that took the first value of an added column in place (#426).
    columns_added
        The columns the write added to the table.
    schema_diff
        The same columns with their types, as a write's run records them.
    """

    snapshot_id: int | None
    versions_opened: int
    versions_closed: int
    closed_missing: int
    created: bool = False
    table_id: uuid.UUID | None = None
    versions_filled: int = 0
    columns_added: tuple[str, ...] = ()
    schema_diff: SchemaDiff = dataclass_field(default_factory=SchemaDiff)
