r"""The whole result of a query as a file: CSV or a spreadsheet, every value exact.

A download is always the whole result, never a page, and it never holds fewer rows or other
values than the result. Both formats are written from the same flattened table
(`file_cells`), made and written one slice of rows at a time: a nested value becomes its
compact JSON text, a binary value ``\x`` and two lower-case hex digits per byte, a UUID its
canonical text, a date or timestamp column with a value Python has no date for (DuckDB's
``infinity``, a year after 9999) the text DuckDB prints, and SQL NULL an empty field or an
empty cell.

- **CSV** (`csv_pieces`, `write_csv`) is RFC 4180 in UTF-8 without a byte-order mark,
  written by pyarrow in pieces of 10,000 rows. Values are verbatim: a text starting with
  ``=`` is not escaped, since a spreadsheet user takes xlsx.
- **xlsx** (`write_xlsx`) keeps a number a number only where a spreadsheet holds it
  exactly; a larger integer, a long decimal, NaN and infinity are text, and a float32 is
  the number its shortest text names. What a sheet
  cannot hold at all (too many rows or columns, a value longer than a cell) is refused
  with `XlsxRefused` before a byte is written, naming the CSV command instead.

Both are bounded by `LAKANA_QUERY_LIMITS__MAX_RESULT_BYTES` (`_Bounds`): a file or a single row
that would grow far past it is refused with `ResultFileRefused`, never cut.
"""

from __future__ import annotations

import io
import json
import math
import os
import shlex
import struct
import tempfile
from collections.abc import AsyncIterator, Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal
from typing import IO, BinaryIO, NoReturn, cast

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.csv as pa_csv
import xlsxwriter
from starlette.concurrency import run_in_threadpool
from starlette.responses import StreamingResponse
from starlette.types import Receive, Scope, Send
from xlsxwriter.format import Format
from xlsxwriter.worksheet import Worksheet

from lakana_core.errors import ValidationError
from lakana_core.identifiers import shown
from lakana_core.result_size import MAX_SCHEMA_BYTES, Weights, decoded_size

XLSX_MAX_ROWS = 1_048_575
"""The most rows of one sheet below its header row."""

XLSX_MAX_COLUMNS = 16_384
"""The most columns of one sheet."""

XLSX_MAX_CELL_CHARS = 32_767
"""The most characters one cell holds."""

CSV_MEDIA_TYPE = "text/csv; charset=utf-8"
"""The media type of a CSV result."""

XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
"""The media type of a spreadsheet result."""

CSV_BATCH_ROWS = 10_000
"""The most rows flattened and written at a time: one CSV piece."""

SLICE_BYTES = 32 * 1024 * 1024
"""The bytes flattened and written at a time, counted with `TEXT_WEIGHTS`; a single row may take
up to `ROW_BYTES`."""

TEXT_WEIGHTS = Weights(value=32, struct=200, binary=2, nested_text=3)
"""What a value counts in a slice besides its own bytes. `value` is about its text or its Python
object, `struct` about a Python dictionary; a byte of a binary value is four characters of text,
and a character inside a nested value up to six."""

ROW_BYTES = 64 * 1024 * 1024
"""The most bytes one row may count with `TEXT_WEIGHTS`."""

CELL_BYTES = 22
"""The fewest bytes a value takes in a sheet: its cell's tags, reference and one character."""

FILE_SIZE_FACTOR = 8
"""A file holds at most this many times `LAKANA_QUERY_LIMITS__MAX_RESULT_BYTES`: text takes more
room than Arrow, up to about five times for numbers, dates and binary values."""

FILE_END_BYTES = 10
"""The end of an Arrow file that `refuse_large_schema` reads: the length of the footer in four
bytes, and ``ARROW1``."""

MAX_FOOTER_BYTES = MAX_SCHEMA_BYTES + 1024 * 1024
"""The most bytes the footer of a stored result may take: a schema at its limit, and 24 bytes for
each of up to 43,690 batches."""

FILE_PIECE_BYTES = 1024 * 1024
"""The bytes of one piece of a finished CSV or spreadsheet file sent to the client."""

EXACT_INTEGER = 2**53 - 1
"""The largest integer a spreadsheet's number holds exactly, either sign."""

EXACT_DIGITS = 15
"""The most significant digits of a decimal that a spreadsheet's number shows exactly."""

NUMBER_DIGITS_FORMAT = ".16G"
"""How XlsxWriter writes a number into the sheet; a float this does not hold exactly is text."""

FLOAT32_DIGITS = 9
"""The significant digits that always read back as the same float32."""

_EXTENSIONS = {"arrow": "arrow", "csv": "csv", "xlsx": "xlsx"}
_EXCEL_FIRST_DAY = date(1900, 1, 1)
_DATE_FORMAT = "yyyy-mm-dd"
_TIMESTAMP_FORMAT = "yyyy-mm-dd hh:mm:ss"
_UTC_FORMAT = 'yyyy-mm-dd hh:mm:ss "UTC"'


class XlsxRefused(ValidationError):
    """A result a spreadsheet cannot hold without losing rows, columns or characters.

    Raised before the first byte of the file is written; mapped to 422. The message names
    the command that downloads the result as CSV instead.
    """


def result_file_name(query_id: str, result_format: str) -> str:
    """Name the file of a downloaded result.

    Parameters
    ----------
    query_id
        The query's id.
    result_format
        ``arrow``, ``csv`` or ``xlsx``.

    Returns
    -------
    str
        ``query-{id}.{extension}``.
    """
    return f"query-{query_id}.{_EXTENSIONS[result_format]}"


# --- The flattened cells -----------------------------------------------------------------------


def _is_binary(kind: pa.DataType) -> bool:
    """Say whether a type holds raw bytes.

    Parameters
    ----------
    kind : pyarrow.DataType
        Any type.

    Returns
    -------
    bool
        True for binary, large binary, binary view and fixed-size binary.
    """
    return (
        pa.types.is_binary(kind)
        or pa.types.is_large_binary(kind)
        or pa.types.is_binary_view(kind)
        or pa.types.is_fixed_size_binary(kind)
    )


def _is_nested(kind: pa.DataType) -> bool:
    """Say whether a type is a list, struct, map or union.

    Parameters
    ----------
    kind : pyarrow.DataType
        Any type.

    Returns
    -------
    bool
        True for every type whose value is made of other values.
    """
    return (
        pa.types.is_list(kind)
        or pa.types.is_large_list(kind)
        or pa.types.is_fixed_size_list(kind)
        or pa.types.is_list_view(kind)
        or pa.types.is_large_list_view(kind)
        or pa.types.is_struct(kind)
        or pa.types.is_map(kind)
        or pa.types.is_union(kind)
    )


def _hex(value: bytes) -> str:
    r"""Write bytes as DuckDB prints a blob, every byte escaped.

    Parameters
    ----------
    value
        The bytes.

    Returns
    -------
    str
        ``\x`` and two lower-case hex digits per byte; empty for no bytes.
    """
    if not value:
        return ""
    return "\\x" + value.hex("\\").replace("\\", "\\x")


def _plain(value: object) -> object:
    """Turn one value inside a nested value into what its JSON text holds exactly.

    Parameters
    ----------
    value
        A value `pyarrow` made; a map arrives as a list of key and value pairs.

    Returns
    -------
    object
        A JSON value: bytes as `_hex` text, NaN and infinities as text, and a decimal,
        date, time, UUID or interval as its text.
    """
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        if math.isnan(value):
            return "NaN"
        if math.isinf(value):
            return "Infinity" if value > 0 else "-Infinity"
        return value
    if isinstance(value, bytes):
        return _hex(value)
    if isinstance(value, dict):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return str(value)


def _nested_plain(value: object, kind: pa.DataType) -> object:
    """Turn a nested value into JSON values, following its type for maps.

    Parameters
    ----------
    value
        The value `pyarrow` made of one cell.
    kind : pyarrow.DataType
        Its type.

    Returns
    -------
    object
        As `_plain`, with each map entry an object of ``key`` and ``value``.
    """
    if value is None:
        return None
    if pa.types.is_dictionary(kind):
        return _nested_plain(value, kind.value_type)
    if pa.types.is_map(kind):
        pairs = value if isinstance(value, list) else []
        return [
            {
                "key": _nested_plain(key, kind.key_type),
                "value": _nested_plain(item, kind.item_type),
            }
            for key, item in pairs
        ]
    if pa.types.is_struct(kind) and isinstance(value, dict):
        return {field.name: _nested_plain(value.get(field.name), field.type) for field in kind}
    if _is_nested(kind) and not pa.types.is_union(kind) and isinstance(value, list):
        return [_nested_plain(item, kind.value_type) for item in value]
    return _plain(value)


def _as_text(column: pa.ChunkedArray, text: Callable[[object], str]) -> pa.ChunkedArray:
    """Write every value of a column as text, keeping NULL.

    Parameters
    ----------
    column : pyarrow.ChunkedArray
        The column.
    text
        Writes one valid value.

    Returns
    -------
    pyarrow.ChunkedArray
        A large string column.
    """
    return pa.chunked_array(
        [
            pa.array(
                [None if value is None else text(value) for value in chunk.to_pylist()],
                pa.large_string(),
            )
            for chunk in column.chunks
        ],
        pa.large_string(),
    )


def _cell_column(column: pa.ChunkedArray, moments_as_text: bool) -> pa.ChunkedArray:
    """Flatten one column into what a file cell holds.

    Parameters
    ----------
    column : pyarrow.ChunkedArray
        A column of the result, or a slice of it.
    moments_as_text
        Whether a date or timestamp column is written as the text DuckDB prints
        (`_moments_as_text` of the whole column).

    Returns
    -------
    pyarrow.ChunkedArray
        The column itself when a file writes it as it is, otherwise its text.
    """
    kind = column.type
    if pa.types.is_dictionary(kind):
        return _cell_column(column.cast(kind.value_type), moments_as_text)
    if isinstance(kind, pa.UuidType):
        return _as_text(column, str)
    if isinstance(kind, pa.BaseExtensionType):
        # Any other extension (DuckDB's opaque bignum, JSON, bool8 …) is its storage, written
        # by the rules of the storage's own type.
        storage = [chunk.storage for chunk in column.chunks]
        return _cell_column(pa.chunked_array(storage, kind.storage_type), moments_as_text)
    if pa.types.is_run_end_encoded(kind):
        decoded = [pc.call_function("run_end_decode", [chunk]) for chunk in column.chunks]
        return _cell_column(pa.chunked_array(decoded, kind.value_type), moments_as_text)
    if _is_binary(kind):
        return _as_text(column, lambda value: _hex(value) if isinstance(value, bytes) else "")
    if _is_nested(kind):
        return _as_text(column, lambda value: _json_text(_nested_plain(value, kind)))
    if pa.types.is_string_view(kind):
        return column.cast(pa.large_string())
    if pa.types.is_time(kind):
        return column.cast(pa.string())
    if pa.types.is_interval(kind):
        return _as_text(column, _interval_text)
    if moments_as_text and (pa.types.is_date(kind) or pa.types.is_timestamp(kind)):
        return _duckdb_moments(column)
    return column


def _stored_values(column: pa.ChunkedArray) -> pa.ChunkedArray:
    """List the values a column holds, each value of a dictionary or a run once.

    Parameters
    ----------
    column : pyarrow.ChunkedArray
        A column of the result.

    Returns
    -------
    pyarrow.ChunkedArray
        The values without their dictionary, run-end encoding or extension type (a UUID keeps
        its own); not one per row, so only their type and extremes say something of the column.
    """
    kind = column.type
    if pa.types.is_dictionary(kind):
        named = [chunk.dictionary.take(chunk.indices.unique()) for chunk in column.chunks]
        return _stored_values(pa.chunked_array(named, kind.value_type))
    if isinstance(kind, pa.BaseExtensionType) and not isinstance(kind, pa.UuidType):
        storage = [chunk.storage for chunk in column.chunks]
        return _stored_values(pa.chunked_array(storage, kind.storage_type))
    if pa.types.is_run_end_encoded(kind):
        runs = [chunk.values for chunk in column.chunks]
        return _stored_values(pa.chunked_array(runs, kind.value_type))
    return column


def _moments_as_text(column: pa.ChunkedArray) -> bool:
    """Say whether a date or timestamp column is written as the text DuckDB prints.

    Parameters
    ----------
    column : pyarrow.ChunkedArray
        A whole column of the result: one value Python has no date for makes every row text.

    Returns
    -------
    bool
        False for a column of any other type.
    """
    kind = _stored_values(column.slice(0, 0)).type
    is_moment = pa.types.is_date(kind) or pa.types.is_timestamp(kind)
    return is_moment and _outside_python(_stored_values(column))


_INFINITY = {32: 2**31 - 1, 64: 2**63 - 1}
"""DuckDB's ``infinity`` of a date (32 bits) or a timestamp (64 bits); minus it is ``-infinity``."""

_PER_SECOND = {"s": 1, "ms": 1_000, "us": 1_000_000, "ns": 1_000_000_000}
"""The units of a timestamp in one second."""

_EPOCH = date(1970, 1, 1)
_FIRST_PYTHON_DAY = (date.min - _EPOCH).days
_LAST_PYTHON_DAY = (date.max - _EPOCH).days


def _moment_unit(kind: pa.DataType) -> tuple[pa.DataType, int, int]:
    """Say how a date or timestamp is stored.

    Parameters
    ----------
    kind : pyarrow.DataType
        A date or timestamp type.

    Returns
    -------
    tuple
        The integer type it is stored as, its units in one day (1 for a 32-bit date) and its
        units in one second (0 for a 32-bit date).
    """
    if pa.types.is_date32(kind):
        return pa.int32(), 1, 0
    per_second = 1_000 if pa.types.is_date64(kind) else _PER_SECOND[kind.unit]
    return pa.int64(), 86_400 * per_second, per_second


def _outside_python(column: pa.ChunkedArray) -> bool:
    """Say whether a date or timestamp column holds a value Python has no date for.

    DuckDB's ``infinity`` and ``-infinity``, a year after 9999 and a year before 1 are such
    values; `pyarrow` cannot turn them into Python objects, and its own text says they are out
    of range.

    Parameters
    ----------
    column : pyarrow.ChunkedArray
        A date or timestamp column.

    Returns
    -------
    bool
        True when one value lies outside 0001-01-01 to 9999-12-31.
    """
    storage, per_day, _ = _moment_unit(column.type)
    bounds = pc.call_function("min_max", [column.cast(storage)]).as_py()
    if bounds["min"] is None:
        return False
    first = _FIRST_PYTHON_DAY * per_day
    last = (_LAST_PYTHON_DAY + 1) * per_day - 1
    return bounds["min"] < first or bounds["max"] > last


def _civil_day(days: int) -> tuple[int, int, int]:
    """Turn days since 1970-01-01 into a proleptic Gregorian year, month and day of any size.

    Parameters
    ----------
    days
        Days since 1970-01-01; negative before it.

    Returns
    -------
    tuple of int
        The year (0 is 1 BC), the month and the day.
    """
    # Howard Hinnant's civil_from_days, on Python's unbounded integers.
    shifted = days + 719_468
    era = shifted // 146_097
    day_of_era = shifted - era * 146_097
    year_of_era = (
        day_of_era - day_of_era // 1_460 + day_of_era // 36_524 - day_of_era // 146_096
    ) // 365
    day_of_year = day_of_era - (365 * year_of_era + year_of_era // 4 - year_of_era // 100)
    month_index = (5 * day_of_year + 2) // 153
    day = day_of_year - (153 * month_index + 2) // 5 + 1
    month = month_index + 3 if month_index < 10 else month_index - 9
    year = year_of_era + era * 400 + (1 if month <= 2 else 0)
    return year, month, day


def _duckdb_moment(value: int, kind: pa.DataType) -> str:
    """Write one stored date or timestamp as DuckDB prints it.

    Parameters
    ----------
    value
        The stored integer.
    kind : pyarrow.DataType
        Its date or timestamp type; a timestamp with a time zone is written in UTC.

    Returns
    -------
    str
        ``infinity``, ``-infinity``, or ``YYYY-MM-DD`` with as many year digits as it needs,
        `` (BC)`` for a year before 1, and for a timestamp the time of day, its fraction
        without trailing zeros, and ``+00`` when it has a time zone.
    """
    storage, per_day, per_second = _moment_unit(kind)
    infinity = _INFINITY[storage.bit_width]
    if abs(value) == infinity:
        return "infinity" if value > 0 else "-infinity"
    days, rest = divmod(value, per_day)
    year, month, day = _civil_day(days)
    text = f"{year if year >= 1 else 1 - year:04d}-{month:02d}-{day:02d}"
    if year < 1:
        text += " (BC)"
    if not pa.types.is_timestamp(kind):
        return text
    seconds, fraction = divmod(rest, per_second)
    hours, seconds = divmod(seconds, 3_600)
    minutes, seconds = divmod(seconds, 60)
    text += f" {hours:02d}:{minutes:02d}:{seconds:02d}"
    if fraction:
        digits = len(str(per_second)) - 1
        text += "." + f"{fraction:0{digits}d}".rstrip("0")
    return text + ("" if kind.tz is None else "+00")


def _duckdb_moments(column: pa.ChunkedArray) -> pa.ChunkedArray:
    """Write a date or timestamp column as DuckDB prints it (Ruling V).

    Parameters
    ----------
    column : pyarrow.ChunkedArray
        A date or timestamp column with a value Python has no date for.

    Returns
    -------
    pyarrow.ChunkedArray
        A large string column, NULL kept.
    """
    kind = column.type
    storage, _, _ = _moment_unit(kind)
    stored = pa.chunked_array([chunk.cast(storage) for chunk in column.chunks], storage)
    return _as_text(stored, lambda value: _duckdb_moment(cast(int, value), kind))


def _json_text(value: object) -> str:
    """Write a JSON value compactly, in UTF-8 rather than ASCII escapes.

    Parameters
    ----------
    value
        A value `_plain` made.

    Returns
    -------
    str
        The JSON text.
    """
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _interval_text(value: object) -> str:
    """Write a month, day and nanosecond interval as a JSON object of its parts.

    Parameters
    ----------
    value
        The interval `pyarrow` made.

    Returns
    -------
    str
        ``{"months":…,"days":…,"nanoseconds":…}``.
    """
    parts = ("months", "days", "nanoseconds")
    return _json_text({part: getattr(value, part, None) for part in parts})


def file_cells(table: pa.Table, moments_as_text: Sequence[bool] | None = None) -> pa.Table:
    """Flatten a result into the cells of a CSV or spreadsheet file (R4).

    Parameters
    ----------
    table : pyarrow.Table
        The result, or a slice of it.
    moments_as_text
        For a slice, `_moments_as_text` of each whole column; read from `table` when `None`.

    Returns
    -------
    pyarrow.Table
        The same rows and column names. A nested value is its compact JSON text (UTF-8, not
        ASCII-escaped, a map's entries as objects of ``key`` and ``value``), a binary value
        `_hex` text, a UUID its canonical text, a dictionary its values, a time its text and
        an interval a JSON object of its parts. A date or timestamp column with a value Python
        has no date for is the text DuckDB prints (`_duckdb_moment`). Any other extension type
        is its storage, and a run-end encoded column its values, each flattened by these same
        rules; every other column is unchanged.
    """
    if moments_as_text is None:
        moments_as_text = [_moments_as_text(column) for column in table.columns]
    return pa.Table.from_arrays(
        [
            _cell_column(column, as_text)
            for column, as_text in zip(table.columns, moments_as_text, strict=True)
        ],
        names=table.column_names,
    )


# --- The bounds --------------------------------------------------------------------------------


class ResultFileRefused(ValidationError):
    """A result that a CSV or spreadsheet file cannot hold, even as text.

    It has a column of a type no file holds, or the file or one row of it would pass the size
    limit (`_Bounds`); or, for a JSON page too, its column names and types pass theirs
    (`read_result`). Raised before the export is recorded and before the first byte is sent;
    mapped to 422. The message names the command that downloads the result as Arrow instead.
    """


def _arrow_instead(query_id: str, environment: str) -> str:
    """Name the command that downloads a refused result as Arrow.

    Parameters
    ----------
    query_id
        The query's id.
    environment
        The environment's name; quoted for a shell.

    Returns
    -------
    str
        ``lakana query result … --format arrow --output-file …``.
    """
    return (
        f"lakana query result {query_id} --env {shlex.quote(environment)} --format arrow "
        f"--output-file {result_file_name(query_id, 'arrow')}"
    )


def refuse_large_schema(end: bytes, size: int | None, *, query_id: str, environment: str) -> None:
    """Refuse a stored result whose column names and types pass `MAX_SCHEMA_BYTES`.

    Parameters
    ----------
    end
        The last `FILE_END_BYTES` of the stored Arrow IPC file, or more of it. An end that is
        not one of an Arrow file is left to the reader of the file, which says so.
    size
        The size of the file, `None` when it is not known.
    query_id
        The query's id, for the refusal's Arrow command.
    environment
        The environment's name, for the refusal's Arrow command.

    Raises
    ------
    ResultFileRefused
        If the footer of the file, which holds the schema, is over the limit.
    """
    footer = int.from_bytes(end[-FILE_END_BYTES:-6], "little", signed=True)
    if not end.endswith(b"ARROW1") or (size is not None and footer > size):
        return
    if footer > MAX_FOOTER_BYTES:
        raise ResultFileRefused(
            f"The names and types of this result's columns take {footer:,} bytes; a page, a CSV or "
            f"an xlsx file is made of a result with at most {MAX_SCHEMA_BYTES:,}. Select fewer "
            "columns or give them and the fields inside them shorter names, or download it as "
            f"Arrow instead: {_arrow_instead(query_id, environment)}"
        )


def read_result(content: bytes, *, query_id: str, environment: str) -> pa.Table:
    """Decode a stored result, whose column names and types take at most `MAX_SCHEMA_BYTES`.

    Parameters
    ----------
    content
        The stored Arrow IPC file.
    query_id
        The query's id, for the refusal's Arrow command.
    environment
        The environment's name, for the refusal's Arrow command.

    Returns
    -------
    pyarrow.Table
        The whole result; its columns are views of `content`.

    Raises
    ------
    ResultFileRefused
        If the footer of the file, which holds the schema, is over the limit; nothing is decoded.
    """
    refuse_large_schema(content, len(content), query_id=query_id, environment=environment)
    return pa.ipc.open_file(pa.BufferReader(content)).read_all()


@dataclass(frozen=True)
class _Bounds:
    """How large a file, and one row of it, may get, with the refusals.

    Parameters
    ----------
    result_format
        ``CSV`` or ``xlsx``, for the messages.
    query_id
        The query's id, for the Arrow command.
    environment
        The environment's name, for the Arrow command.
    max_result_bytes
        `LAKANA_QUERY_LIMITS__MAX_RESULT_BYTES`.
    """

    result_format: str
    query_id: str
    environment: str
    max_result_bytes: int

    def check_file(self, size: int) -> None:
        """Refuse a file past `FILE_SIZE_FACTOR` times the limit of a result.

        Parameters
        ----------
        size
            The bytes of the file so far, or of the values it has to hold.

        Raises
        ------
        ResultFileRefused
            When `size` is over the limit.
        """
        most = FILE_SIZE_FACTOR * self.max_result_bytes
        if size > most:
            self._refuse(
                f"The file would take more than {most:,} bytes, {FILE_SIZE_FACTOR} times "
                f"LAKANA_QUERY_LIMITS__MAX_RESULT_BYTES ({self.max_result_bytes:,})."
            )

    def check_row(self, size: int) -> None:
        """Refuse a row past `ROW_BYTES`, before its text is made.

        Parameters
        ----------
        size
            What the row counts with `TEXT_WEIGHTS`.

        Raises
        ------
        ResultFileRefused
            When `size` is over the limit.
        """
        if size > ROW_BYTES:
            self._refuse(f"One row would take more than {ROW_BYTES:,} bytes of memory to write.")

    def _refuse(self, why: str) -> NoReturn:
        """Refuse the file.

        Parameters
        ----------
        why
            The sentence that names the limit.

        Raises
        ------
        ResultFileRefused
            Always.
        """
        raise ResultFileRefused(
            f"This result is too large for one {self.result_format} file. {why} Select fewer "
            "columns or rows, or download it as Arrow instead: "
            f"{_arrow_instead(self.query_id, self.environment)}"
        )


def _slices(table: pa.Table, bounds: _Bounds) -> Iterator[pa.Table]:
    """Cut a result into slices that are small once decoded.

    Parameters
    ----------
    table : pyarrow.Table
        The result.
    bounds
        Refuses a row that is too large on its own.

    Yields
    ------
    pyarrow.Table
        The next rows: at most `CSV_BATCH_ROWS`, and `SLICE_BYTES` unless it is one row.
    """
    # A value of a primitive type takes the same room in every row, so only the others are measured.
    kinds = table.schema.types
    fixed = sum(
        TEXT_WEIGHTS.value + kind.bit_width // 8 for kind in kinds if pa.types.is_primitive(kind)
    )
    varying = table.select([i for i, kind in enumerate(kinds) if not pa.types.is_primitive(kind)])

    def size_of(start: int, rows: int) -> int:
        """Measure some rows.

        Parameters
        ----------
        start
            The first row.
        rows
            How many.

        Returns
        -------
        int
            Their decoded size with `TEXT_WEIGHTS`.
        """
        return fixed * rows + decoded_size(varying.slice(start, rows), TEXT_WEIGHTS)

    start, rows = 0, CSV_BATCH_ROWS
    while start < table.num_rows:
        rows = min(rows, table.num_rows - start)
        while (size := size_of(start, rows)) > SLICE_BYTES and rows > 1:
            rows //= 2
        if rows == 1:
            bounds.check_row(size)
        yield table.slice(start, rows)
        start += rows
        rows = min(CSV_BATCH_ROWS, 2 * rows)


# --- CSV ---------------------------------------------------------------------------------------


_CSV_OPTIONS = pa_csv.WriteOptions(include_header=True, eol="\r\n", quoting_style="needed")


def csv_pieces(
    table: pa.Table, *, query_id: str, environment: str, max_result_bytes: int
) -> Iterator[bytes]:
    """Write a result as CSV, one piece at a time (R6).

    The writer is built and the header row written before this returns: a column the writer
    cannot hold fails here, before a caller records the export or sends a byte. A column's type
    is decided over all its rows (a date column with one value Python has no date for is text
    in every row); its values are flattened piece by piece.

    Parameters
    ----------
    table : pyarrow.Table
        The result.
    query_id
        The query's id, for a refusal's Arrow command.
    environment
        The environment's name, for a refusal's Arrow command.
    max_result_bytes
        `LAKANA_QUERY_LIMITS__MAX_RESULT_BYTES`, which bounds the file (`_Bounds`).

    Returns
    -------
    Iterator of bytes
        The header row first, then one piece per slice of at most `CSV_BATCH_ROWS` rows: RFC
        4180 with CRLF row ends, UTF-8 without a byte-order mark, NULL as an empty field, values
        verbatim. It raises `ResultFileRefused` where the file or a row passes its limit.
    """
    bounds = _Bounds("CSV", query_id, environment, max_result_bytes)
    bounds.check_file(decoded_size(table))
    as_text = [_moments_as_text(column) for column in table.columns]
    sink = io.BytesIO()
    schema = file_cells(table.slice(0, 0), as_text).schema
    writer = pa_csv.CSVWriter(sink, schema, write_options=_CSV_OPTIONS)
    return _csv_rows(table, as_text, bounds, writer, sink, _drain(sink))


def _csv_rows(
    table: pa.Table,
    moments_as_text: Sequence[bool],
    bounds: _Bounds,
    writer: pa_csv.CSVWriter,
    sink: io.BytesIO,
    header: bytes,
) -> Iterator[bytes]:
    """Yield the header made already, then the rows, closing the writer on every exit.

    Parameters
    ----------
    table : pyarrow.Table
        The result.
    moments_as_text
        `_moments_as_text` of each column.
    bounds
        The limits of the file.
    writer : pyarrow.csv.CSVWriter
        The writer, which has written the header into `sink`.
    sink
        Its buffer.
    header
        The header row.

    Yields
    ------
    bytes
        The header, then one piece per slice of rows.
    """
    written = len(header)
    with writer:
        yield header
        for part in _slices(table, bounds):
            writer.write_table(file_cells(part, moments_as_text))
            piece = _drain(sink)
            written += len(piece)
            bounds.check_file(written)
            yield piece


def write_csv(
    table: pa.Table, target: BinaryIO, *, query_id: str, environment: str, max_result_bytes: int
) -> None:
    """Write a result as one CSV file (R6), as `csv_pieces` makes it.

    Parameters
    ----------
    table : pyarrow.Table
        The result.
    target
        A binary file the CSV is written to; incomplete when a limit refuses the result.
    query_id
        As for `csv_pieces`.
    environment
        As for `csv_pieces`.
    max_result_bytes
        As for `csv_pieces`.
    """
    for piece in csv_pieces(
        table, query_id=query_id, environment=environment, max_result_bytes=max_result_bytes
    ):
        target.write(piece)


def refuse_unwritable(
    table: pa.Table, result_format: str, *, query_id: str, environment: str
) -> None:
    """Refuse a result whose flattened columns the CSV writer cannot write.

    `file_cells` turns every type Lakana knows into one a file holds; this is the guard for
    one it does not. A spreadsheet is refused for the same columns: it has no better form
    for a value CSV cannot hold.

    Parameters
    ----------
    table : pyarrow.Table
        The result.
    result_format
        ``csv`` or ``xlsx``, for the message.
    query_id
        The query's id, for the Arrow command.
    environment
        The environment's name, for the Arrow command.

    Raises
    ------
    ResultFileRefused
        Naming the first such column and its type.
    """
    for field in file_cells(table.slice(0, 0)).schema:
        try:
            pa_csv.CSVWriter(io.BytesIO(), pa.schema([field]), write_options=_CSV_OPTIONS).close()
        except (pa.ArrowInvalid, pa.ArrowNotImplementedError):
            raise ResultFileRefused(
                f"Column {shown(field.name)!r} has the type {shown(str(field.type))}, which a "
                f"{result_format} file cannot hold. Download it as Arrow instead: "
                f"{_arrow_instead(query_id, environment)}"
            ) from None


def _drain(sink: io.BytesIO) -> bytes:
    """Take what a writer put into a buffer so far, and empty it.

    Parameters
    ----------
    sink
        The buffer.

    Returns
    -------
    bytes
        Its contents.
    """
    piece = sink.getvalue()
    sink.seek(0)
    sink.truncate()
    return piece


# --- xlsx --------------------------------------------------------------------------------------


def _instead(query_id: str, environment: str) -> str:
    """Name the command that downloads a refused result as CSV.

    Parameters
    ----------
    query_id
        The query's id.
    environment
        The environment's name; quoted for a shell.

    Returns
    -------
    str
        The sentence's end, ``Download it as CSV instead: …``.
    """
    return (
        f"Download it as CSV instead: lakana query result {query_id} "
        f"--env {shlex.quote(environment)} --format csv "
        f"--output-file {result_file_name(query_id, 'csv')}"
    )


def _nested_texts(
    column: pa.ChunkedArray, name: str, bounds: _Bounds, written: int
) -> tuple[pa.ChunkedArray | None, int, int]:
    """Write a nested column as text to measure it, and keep the text when it is small.

    Parameters
    ----------
    column : pyarrow.ChunkedArray
        A list, struct, map or union column.
    name
        Its name, for the refusal.
    bounds
        The limits of the file.
    written
        The bytes of the nested values' texts in the columns before this one; this column's
        count against the file's limit with them, as they are made.

    Returns
    -------
    tuple
        The column as text (`None` when the texts so far take more than `SLICE_BYTES`), the
        characters of its longest value, and `written` with this column's texts.
    """
    longest = 0
    texts: list[pa.Array] | None = []
    for part in _slices(pa.table([column], names=[""]), bounds):
        values = part.column(0)
        if len(values) == 1:
            _refuse_long_cell(_fewest_characters(values), name, bounds, at_least=True)
        text = _cell_column(values, moments_as_text=False)
        longest = max(longest, _most(pc.call_function("utf8_length", [text])))
        written += text.nbytes
        bounds.check_file(written)
        if texts is not None:
            texts = None if written > SLICE_BYTES else [*texts, *text.chunks]
    kept = None if texts is None else pa.chunked_array(texts, pa.large_string())
    return kept, longest, written


def _fewest_characters(values: pa.ChunkedArray | pa.Array) -> int:
    """Count characters that the text of nested values has at least, without making it.

    Parameters
    ----------
    values : pyarrow.ChunkedArray or pyarrow.Array
        The values, or the elements inside them.

    Returns
    -------
    int
        The characters of the texts, and one for each other value that is not null.
    """
    if isinstance(values, pa.ChunkedArray):
        return sum(_fewest_characters(chunk) for chunk in values.chunks)
    kind = values.type
    if pa.types.is_struct(kind):
        return sum(_fewest_characters(field) for field in values.flatten())
    if pa.types.is_map(kind):
        return _fewest_characters(values.keys) + _fewest_characters(values.items)
    if pa.types.is_list(kind) or pa.types.is_large_list(kind) or pa.types.is_fixed_size_list(kind):
        return _fewest_characters(values.flatten())
    if pa.types.is_string(kind) or pa.types.is_large_string(kind):
        return pc.call_function("sum", [pc.call_function("utf8_length", [values])]).as_py() or 0
    return len(values) - values.null_count


def _refuse_long_cell(
    characters: int, name: str, bounds: _Bounds, *, at_least: bool = False
) -> None:
    """Refuse a value longer than a cell.

    Parameters
    ----------
    characters
        The characters of the value.
    name
        Its column.
    bounds
        The query's id and the environment, for the CSV command.
    at_least
        Whether the value may have more characters than that.

    Raises
    ------
    XlsxRefused
        For more characters than `XLSX_MAX_CELL_CHARS`.
    """
    if characters > XLSX_MAX_CELL_CHARS:
        raise XlsxRefused(
            f"A value in column {shown(name)!r} is {'at least ' if at_least else ''}"
            f"{characters:,} characters long; a spreadsheet cell holds at most "
            f"{XLSX_MAX_CELL_CHARS:,}. {_instead(bounds.query_id, bounds.environment)}"
        )


def _longest_plain(column: pa.ChunkedArray) -> int:
    """Measure the longest text of the cells of a column that is not nested.

    Parameters
    ----------
    column : pyarrow.ChunkedArray
        The column's `_stored_values`.

    Returns
    -------
    int
        Its characters; 0 for a column of a type whose text always fits a cell.
    """
    if pa.types.is_binary_view(column.type):
        column = column.cast(pa.large_binary())
    if _is_binary(column.type):
        return len(_hex(b"0")) * _most(pc.call_function("binary_length", [column]))
    if pa.types.is_string_view(column.type):
        column = column.cast(pa.large_string())
    if pa.types.is_string(column.type) or pa.types.is_large_string(column.type):
        return _most(pc.call_function("utf8_length", [column]))
    return 0


def _most(lengths: pa.ChunkedArray) -> int:
    """Return the largest of some lengths.

    Parameters
    ----------
    lengths : pyarrow.ChunkedArray
        The lengths; null for SQL NULL.

    Returns
    -------
    int
        The largest, 0 when there is none.
    """
    return pc.call_function("max", [lengths]).as_py() or 0


def _refuse_what_a_sheet_cannot_hold(table: pa.Table, bounds: _Bounds) -> pa.Table:
    """Refuse a result one sheet cannot hold whole (R5).

    Parameters
    ----------
    table : pyarrow.Table
        The result.
    bounds
        The limits of the file, with the query's id and the environment for the CSV command.

    Returns
    -------
    pyarrow.Table
        The result, with the nested columns that were written as text to measure them as that
        text where it is small.

    Raises
    ------
    XlsxRefused
        For more rows than `XLSX_MAX_ROWS`, more columns than `XLSX_MAX_COLUMNS`, or a value
        longer than `XLSX_MAX_CELL_CHARS`.
    """
    instead = _instead(bounds.query_id, bounds.environment)
    if table.num_rows > XLSX_MAX_ROWS:
        raise XlsxRefused(
            f"This result has {table.num_rows:,} rows; a spreadsheet holds at most "
            f"{XLSX_MAX_ROWS:,} below its header row. {instead}"
        )
    if table.num_columns > XLSX_MAX_COLUMNS:
        raise XlsxRefused(
            f"This result has {table.num_columns:,} columns; a spreadsheet holds at most "
            f"{XLSX_MAX_COLUMNS:,}. {instead}"
        )
    values = sum(len(column) - column.null_count for column in table.columns)
    bounds.check_file(max(CELL_BYTES * values, decoded_size(table)))
    written = 0
    for i, (name, column) in enumerate(zip(table.column_names, table.columns, strict=True)):
        stored = _stored_values(column)
        if _is_nested(stored.type):
            text, longest, written = _nested_texts(stored, name, bounds, written)
            if text is not None and stored is column:
                table = table.set_column(i, name, text)
        else:
            longest = _longest_plain(stored)
        _refuse_long_cell(max(longest, len(name)), name, bounds)
    return table


_Put = Callable[[Worksheet, int, int, object], object]
"""Writes one valid value into a cell: the sheet, row, column and value."""


def _put_text(sheet: Worksheet, row: int, col: int, value: object) -> object:
    """Write a value as text, never as a formula.

    Parameters
    ----------
    sheet
        The sheet.
    row
        The row, from 0.
    col
        The column, from 0.
    value
        The value; its `str` is written.

    Returns
    -------
    object
        What `write_string` returns.
    """
    return sheet.write_string(row, col, value if isinstance(value, str) else str(value))


def _put_integer(sheet: Worksheet, row: int, col: int, value: object) -> object:
    """Write an integer as a number when a sheet holds it exactly, otherwise as text.

    Parameters
    ----------
    sheet
        The sheet.
    row
        The row, from 0.
    col
        The column, from 0.
    value
        The integer.

    Returns
    -------
    object
        What the write returns.
    """
    number = cast(int, value)
    if -EXACT_INTEGER <= number <= EXACT_INTEGER:
        return sheet.write_number(row, col, number)
    return sheet.write_string(row, col, str(number))


def _put_float(sheet: Worksheet, row: int, col: int, value: object) -> object:
    """Write a float as a number when the sheet holds it exactly, otherwise as its text.

    NaN and the infinities are text, and so is a double whose 16 significant digits
    (`NUMBER_DIGITS_FORMAT`) do not read back as the same double.

    Parameters
    ----------
    sheet
        The sheet.
    row
        The row, from 0.
    col
        The column, from 0.
    value
        The float.

    Returns
    -------
    object
        What the write returns.
    """
    number = cast(float, value)
    if math.isnan(number):
        return sheet.write_string(row, col, "NaN")
    if math.isinf(number):
        return sheet.write_string(row, col, "Infinity" if number > 0 else "-Infinity")
    written = float(format(number, NUMBER_DIGITS_FORMAT))
    if written != number:
        # XlsxWriter writes a number's 16 significant digits; this double needs 17.
        return sheet.write_string(row, col, repr(number))
    return sheet.write_number(row, col, number)


def _float32_text(value: float) -> str:
    """Write a float32 in the fewest significant digits that read back as the same float32.

    Parameters
    ----------
    value
        A finite float32, widened to a Python float.

    Returns
    -------
    str
        Its shortest text: ``0.1`` for the float32 nearest 0.1, never more than 9 digits.
    """
    for digits in range(1, FLOAT32_DIGITS):
        text = f"{value:.{digits}g}"
        try:
            read_back = struct.unpack("f", struct.pack("f", float(text)))[0]
        except OverflowError:  # a short text near the largest float32 rounds past it
            continue
        if read_back == value:
            return text
    return f"{value:.{FLOAT32_DIGITS}g}"


def _put_float32(sheet: Worksheet, row: int, col: int, value: object) -> object:
    """Write a float32 as the number its shortest text names, as CSV writes it.

    Widened to a double, the float32 nearest 0.1 is 0.10000000149011612, which needs 17
    digits; its own shortest text, ``0.1``, names the same float32.

    Parameters
    ----------
    sheet
        The sheet.
    row
        The row, from 0.
    col
        The column, from 0.
    value
        The float32, widened to a Python float.

    Returns
    -------
    object
        What the write returns.
    """
    number = cast(float, value)
    if not math.isfinite(number):
        return _put_float(sheet, row, col, number)
    return _put_float(sheet, row, col, float(_float32_text(number)))


def _put_decimal(sheet: Worksheet, row: int, col: int, value: object) -> object:
    """Write a decimal as a number up to 15 significant digits, otherwise as its text.

    Parameters
    ----------
    sheet
        The sheet.
    row
        The row, from 0.
    col
        The column, from 0.
    value
        The `Decimal`.

    Returns
    -------
    object
        What the write returns.
    """
    number = cast(Decimal, value)
    if len(number.normalize().as_tuple().digits) > EXACT_DIGITS:
        return sheet.write_string(row, col, str(number))
    return sheet.write_number(row, col, float(number))


def _put_moment(number_format: Format) -> _Put:
    """Make a writer of dates or timestamps in a number format.

    A value before 1900, which a spreadsheet has no date for, is written as ISO text.

    Parameters
    ----------
    number_format
        The workbook's format for the column.

    Returns
    -------
    callable
        Writes one `date` or naive `datetime`.
    """

    def put(sheet: Worksheet, row: int, col: int, value: object) -> object:
        """Write one date or timestamp.

        Parameters
        ----------
        sheet
            The sheet.
        row
            The row, from 0.
        col
            The column, from 0.
        value
            A `date` or a naive `datetime` (in UTC for a column with a time zone).

        Returns
        -------
        object
            What the write returns.
        """
        when = cast(date, value)
        day = when.date() if isinstance(when, datetime) else when
        if day < _EXCEL_FIRST_DAY:
            text = when.isoformat(sep=" ") if isinstance(when, datetime) else when.isoformat()
            return sheet.write_string(row, col, text)
        moment = when if isinstance(when, datetime) else datetime.combine(when, time())
        return sheet.write_datetime(row, col, moment, number_format)

    return put


def _put_boolean(sheet: Worksheet, row: int, col: int, value: object) -> object:
    """Write a boolean.

    Parameters
    ----------
    sheet
        The sheet.
    row
        The row, from 0.
    col
        The column, from 0.
    value
        The boolean.

    Returns
    -------
    object
        What `write_boolean` returns.
    """
    return sheet.write_boolean(row, col, bool(value))


def _sheet_column(
    column: pa.ChunkedArray, kind: pa.DataType, formats: dict[str, Format]
) -> tuple[pa.DataType, _Put]:
    """Choose how a flattened column is written into a sheet.

    Parameters
    ----------
    column : pyarrow.ChunkedArray
        The whole column of the result.
    kind : pyarrow.DataType
        Its type once flattened (`file_cells`).
    formats
        The workbook's number formats, by name: ``date``, ``timestamp`` and ``utc``.

    Returns
    -------
    tuple
        The type the flattened values are read as, and the writer of one of them. A timestamp
        with a time zone is read in UTC; one in nanoseconds that a microsecond cannot hold is
        written as its text, and so is any type without a writer of its own.
    """
    if pa.types.is_integer(kind):
        return kind, _put_integer
    if pa.types.is_float32(kind):
        return kind, _put_float32
    if pa.types.is_floating(kind):
        return pa.float64(), _put_float
    if pa.types.is_decimal(kind):
        return kind, _put_decimal
    if pa.types.is_boolean(kind):
        return kind, _put_boolean
    if pa.types.is_date(kind):
        return kind, _put_moment(formats["date"])
    if pa.types.is_timestamp(kind):
        micro = pa.timestamp("us")
        try:
            _stored_values(column).cast(micro, safe=True)
        except pa.ArrowInvalid:
            return pa.string(), _put_text
        return micro, _put_moment(formats["timestamp" if kind.tz is None else "utc"])
    if pa.types.is_duration(kind):
        return pa.int64(), _put_integer
    return kind, _put_text


def write_xlsx(
    table: pa.Table, target: BinaryIO, *, query_id: str, environment: str, max_result_bytes: int
) -> None:
    """Write a result as one spreadsheet, or refuse it before writing anything (R4, R5).

    The workbook is built with XlsxWriter's constant memory mode, one row at a time; its
    temporary files are in a folder of their own in `TMPDIR`. The header row holds the column names.

    Parameters
    ----------
    table : pyarrow.Table
        The result.
    target
        A seekable binary file the finished workbook is written to.
    query_id
        The query's id, for the refusal's CSV command.
    environment
        The environment's name, for the refusal's CSV command.
    max_result_bytes
        `LAKANA_QUERY_LIMITS__MAX_RESULT_BYTES`, which bounds the file (`_Bounds`): a result
        past it is refused with `ResultFileRefused`, also before anything is written.

    Raises
    ------
    XlsxRefused
        If one sheet cannot hold the result whole; nothing is written to `target`.
    """
    bounds = _Bounds("xlsx", query_id, environment, max_result_bytes)
    table = _refuse_what_a_sheet_cannot_hold(table, bounds)
    as_text = [_moments_as_text(column) for column in table.columns]
    kinds = file_cells(table.slice(0, 0), as_text).schema.types
    parts = list(_slices(table, bounds))
    with tempfile.TemporaryDirectory(prefix="lakana-xlsx-") as folder:
        workbook = xlsxwriter.Workbook(target, {"constant_memory": True, "tmpdir": folder})
        sheet = workbook.add_worksheet()
        written = cast(IO[str], sheet.row_data_fh)  # the rows of the sheet so far
        try:
            formats: dict[str, Format] = {
                "date": workbook.add_format({"num_format": _DATE_FORMAT}),
                "timestamp": workbook.add_format({"num_format": _TIMESTAMP_FORMAT}),
                "utc": workbook.add_format({"num_format": _UTC_FORMAT}),
            }
            columns = [
                _sheet_column(column, kind, formats)
                for column, kind in zip(table.columns, kinds, strict=True)
            ]
            for col, name in enumerate(table.column_names):
                sheet.write_string(0, col, name)
            puts = [put for _, put in columns]
            row = 1
            for part in parts:
                cells = file_cells(part, as_text)
                values = [
                    column.cast(read_as).to_pylist()
                    for column, (read_as, _) in zip(cells.columns, columns, strict=True)
                ]
                for offset in range(len(values[0]) if values else 0):
                    for col, put in enumerate(puts):
                        value = values[col][offset]
                        if value is not None:
                            put(sheet, row, col, value)
                    row += 1
                written.flush()
                bounds.check_file(os.fstat(written.fileno()).st_size)
            workbook.close()
        finally:
            written.close()  # still open when the result was refused


# --- The response ------------------------------------------------------------------------------


def file_pieces(target: BinaryIO) -> Iterator[bytes]:
    """Read a finished file from its start in pieces of `FILE_PIECE_BYTES`.

    Parameters
    ----------
    target
        The file `write_csv` or `write_xlsx` wrote.

    Yields
    ------
    bytes
        The next piece; never empty.
    """
    target.seek(0)
    while piece := target.read(FILE_PIECE_BYTES):
        yield piece


def _next_piece(pieces: Iterator[bytes]) -> bytes | None:
    """Make the next piece of a file, on a worker thread.

    Parameters
    ----------
    pieces
        The file's pieces.

    Returns
    -------
    bytes or None
        The piece, or `None` at the end.
    """
    return next(pieces, None)


async def _body(pieces: Iterator[bytes]) -> AsyncIterator[bytes]:
    """Send a file's pieces, each made in the threadpool.

    Parameters
    ----------
    pieces
        The file's pieces; reading, converting or writing one may take a while.

    Yields
    ------
    bytes
        The next piece.
    """
    while (piece := await run_in_threadpool(_next_piece, pieces)) is not None:
        yield piece


class ResultFileResponse(StreamingResponse):
    """A whole query result as a file, streamed, with what it is and how big the run said it was.

    No `Content-Length` is promised: an Arrow file is read from storage while it is sent, and
    the route does not count the bytes of a CSV or spreadsheet file it prepared. The response
    takes no file slot: the route gives it back once the file is prepared. It closes what it
    read from exactly once, when the body ends, fails, or is never sent because the client
    went away; for a prepared file, `close` also stops counting it as one of the caller's open
    result files.

    Parameters
    ----------
    pieces
        The file's pieces.
    media_type
        Its media type.
    file_name
        The name `Content-Disposition` offers.
    rows
        The run's `result_rows`; the `X-Result-Rows` header is left out when `None`.
    arrow_bytes
        The run's `result_bytes`; the `X-Result-Arrow-Bytes` header is left out when `None`.
    close
        Closes what the pieces are read from (a storage iterator, a temporary file).
    """

    def __init__(
        self,
        pieces: Iterator[bytes],
        *,
        media_type: str,
        file_name: str,
        rows: int | None,
        arrow_bytes: int | None,
        close: Callable[[], object],
    ) -> None:
        headers = {"Content-Disposition": f'attachment; filename="{file_name}"'}
        if rows is not None:
            headers["X-Result-Rows"] = str(rows)
        if arrow_bytes is not None:
            headers["X-Result-Arrow-Bytes"] = str(arrow_bytes)
        super().__init__(_body(pieces), media_type=media_type, headers=headers)
        self._pieces = pieces
        self._close = close

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Send the response, then close its source.

        Parameters
        ----------
        scope
            The ASGI scope.
        receive
            The ASGI receive channel.
        send
            The ASGI send channel.
        """
        try:
            await super().__call__(scope, receive, send)
        finally:
            try:
                close = getattr(self._pieces, "close", None)
                if close is not None:
                    close()
            finally:
                self._close()
