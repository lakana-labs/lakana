"""Keep every value inside a nested column when pyiceberg converts rows.

pyiceberg converts every batch that it reads from or writes to a data file with its
`ArrowProjectionVisitor`. That class finds a field by its id, but two kinds of lists and maps lose
something there:

- A list of structs, or a map with struct values, is built anew without the marks that say which
  of them are NULL, so a NULL comes out empty.
- Every other list or map is cast as a whole, by the names of the fields inside. A field that has
  another name on the other side becomes NULL. Names differ between a table and its data files when
  the field was renamed, or when its name has a character that Avro does not allow (`my-city`
  becomes `my_x2Dcity`). A new field with the name of a dropped one gets that one's values.

`KeepsValues` is the same class, except that it builds such a list or map from its converted
elements and the marks. All others go through pyiceberg as before. `_to_requested_schema`, which
uses it, first refuses a data file that has a field inside another one than the table does, where
pyiceberg would take the values of whatever has its name at the expected place.

pyiceberg takes both from its own module, in the functions that Lakana's scans, copies of
rows and writers call, and has no parameter for others. So `install` replaces them there, for
the whole process, once, when this module is imported. The package `lakana_core.catalog` imports
it, so it is in place before any of its modules can read or write a table; no other package
converts rows with pyiceberg.

This module can go when pyiceberg keeps all of this itself: `test_keep_values.py` states what it
does today, and that test fails then.
"""

from __future__ import annotations

from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from importlib.metadata import version

import pyarrow as pa
import pyarrow.compute as pc
from pyiceberg.io import pyarrow as pyiceberg_arrow
from pyiceberg.io.pyarrow import pyarrow_to_schema
from pyiceberg.schema import Schema, make_compatible_name, prune_columns
from pyiceberg.table.metadata import TableMetadata
from pyiceberg.types import (
    IcebergType,
    ListType,
    LongType,
    MapType,
    NestedField,
    StructType,
)

from lakana_core.catalog.footers import folded, nested_in_table
from lakana_core.errors import UnsupportedTableError, ValidationError

_CHANGED = (
    f"Lakana cannot start with the installed pyiceberg {version('pyiceberg')}: it converts rows in "
    "another way than Lakana expects, so values inside a list or map could be lost. Install "
    "pyiceberg 0.12.0, which is known to work."
)
_ELSEWHERE = (
    "Nothing was written: {file} has the column `{column}`, or a field inside it, at another place "
    "than the table's schema, so a copy of its rows would mix up values. Ask the owner of the "
    "table to write all of its rows again (an overwrite)."
)
_TWICE = (
    "Nothing was written: {file} uses one field id for two fields, so a copy of its rows would mix "
    "up values. Ask the owner of the table to write all of its rows again (an overwrite)."
)
_UNREADABLE = (
    "Nothing was written: the columns of {file} cannot be read as the table's columns. Ask the "
    "owner of the table to write all of its rows again (an overwrite)."
)
_ONE_NAME = (
    "Nothing was written: the fields `{one}` and `{other}` would get the same name in a data file, "
    "where characters that Avro does not allow are replaced (`a-b` becomes `a_x2Db`) and the case "
    "of a name inside a column makes no difference. Rename one of them."
)

try:
    from pyiceberg.io.pyarrow import ArrowProjectionVisitor
    from pyiceberg.io.pyarrow import _to_requested_schema as _convert
except ImportError as error:
    raise RuntimeError(_CHANGED) from error


class _Mixed(UnsupportedTableError):
    """A data file whose rows cannot be converted by field id; the message lacks the table.

    Parameters
    ----------
    message
        The message, with a place for the file.
    column
        The column it is about.
    """

    def __init__(self, message: str, column: str = "") -> None:
        super().__init__(message.format(file="a data file", column=column))
        self.message, self.column = message, column


@contextmanager
def naming_table(table: str) -> Generator[None]:
    """Name the table when a data file with mixed up field ids is met: a conversion knows no table.

    Parameters
    ----------
    table
        Its dotted name.

    Yields
    ------
    None
        While its files are read.

    Raises
    ------
    UnsupportedTableError
        For such a file.
    """
    try:
        yield
    except _Mixed as error:
        message = error.message.format(file=f"a data file of {table!r}", column=error.column)
        raise UnsupportedTableError(message) from None


def _holders(schema: Schema) -> tuple[dict[int, int | None], int]:
    """Say what holds each field of a schema.

    Parameters
    ----------
    schema
        The schema.

    Returns
    -------
    tuple
        Field id to the id of the field around it, `None` for a column; and how many fields the
        schema has, which is more when an id is used twice.
    """
    holders: dict[int, int | None] = {column.field_id: None for column in schema.fields}
    count = len(schema.fields)
    for field_id, parent, _, _ in nested_in_table(schema.fields):
        holders[field_id] = parent
        count += 1
    return holders, count


def _to_requested_schema(
    requested_schema: Schema,
    file_schema: Schema,
    batch: pa.RecordBatch,
    *args: object,
    **others: object,
) -> pa.RecordBatch:
    """Convert a batch, unless its file has a field elsewhere.

    pyiceberg finds a field by its id only to learn its name in the file. It then takes what has
    that name at the place the field has in the requested schema, which can be another field.

    Parameters
    ----------
    requested_schema
        The schema the batch gets.
    file_schema
        The schema it has.
    batch
        The rows.
    *args
        What else pyiceberg passes.
    **others
        The same, by name.

    Returns
    -------
    pa.RecordBatch
        The converted rows.

    Raises
    ------
    _Mixed
        If the file has a field of the requested schema inside another one than that, or uses a
        field id twice.
    """
    there, count = _holders(file_schema)
    if len(there) != count:
        raise _Mixed(_TWICE)
    here, _ = _holders(requested_schema)
    for field_id, holder in here.items():
        if field_id in there and there[field_id] != holder:
            column = field_id
            while (outer := here[column]) is not None:
                column = outer
            raise _Mixed(_ELSEWHERE, requested_schema.find_field(column).name)
    return _convert(requested_schema, file_schema, batch, *args, **others)  # ty: ignore[invalid-argument-type]


def conversion(
    schema: Schema, file: pa.Schema, metadata: TableMetadata
) -> Callable[[pa.RecordBatch], pa.RecordBatch]:
    """Prepare the conversion that a scan makes of the rows of a data file.

    Parameters
    ----------
    schema
        The schema the rows get, with all columns.
    file
        The schema of the rows as they are read, with the field ids.
    metadata
        The table's metadata.

    Returns
    -------
    Callable
        Converts a batch of rows read from the file.
    """
    downcast = metadata.format_version <= 2
    wanted = {
        field_id
        for field_id in schema.field_ids
        if not isinstance(schema.find_type(field_id), (ListType, MapType))
    }
    there = prune_columns(
        pyarrow_to_schema(
            file,
            metadata.name_mapping(),
            downcast_ns_timestamp_to_us=downcast,
            format_version=metadata.format_version,
        ),
        wanted,
        select_full_types=False,
    )
    names = [column.name for column in there.columns]

    def convert(batch: pa.RecordBatch) -> pa.RecordBatch:
        return _to_requested_schema(
            schema,
            there,
            batch.select(names),
            downcast_ns_timestamp_to_us=downcast,
            allow_timestamp_tz_mismatch=True,
        )

    return convert


def refuse_unreadable(schema: Schema, file: pa.Schema, metadata: TableMetadata) -> None:
    """Refuse a data file whose rows cannot be converted, before any of them is read.

    No rows at all go through the very conversion that a scan of the file makes.

    Parameters
    ----------
    schema
        The schema the rows get, with all columns.
    file
        The schema of the file, from its footer.
    metadata
        The table's metadata.

    Raises
    ------
    _Mixed
        If a field of the file is elsewhere (`_to_requested_schema`), or a scan could not give
        its columns the types of the table. The message names no table (`naming_table`).
    """
    try:
        conversion(schema, file, metadata)(pa.RecordBatch.from_pylist([], schema=file))
    except _Mixed:
        raise
    except Exception as error:
        raise _Mixed(_UNREADABLE) from error


def refuse_same_names(schema: Schema) -> None:
    """Refuse to write rows when two fields would get the same name in a data file.

    Columns are read by their id, so only two that are exactly alike count. The fields inside a
    column are read by name, and there the case of A to Z makes no difference. Two names that are
    alike without a replacement are not looked at.

    Parameters
    ----------
    schema
        The schema of the table.

    Raises
    ------
    ValidationError
        If they would.
    """
    columns = [(None, column.name) for column in schema.fields]
    inside = [
        (parent, name) for _, parent, name, in_struct in nested_in_table(schema.fields) if in_struct
    ]
    taken: dict[tuple[int | None, str], str] = {}
    for parent, name in columns + inside:
        written = make_compatible_name(name)
        other = taken.setdefault((parent, written if parent is None else folded(written)), name)
        if other != name and (written != name or make_compatible_name(other) != other):
            raise ValidationError(_ONE_NAME.format(one=other, other=name))


def _same_names(one: IcebergType, other: IcebergType) -> bool:
    """Tell whether two types have the same fields inside, in the same order.

    Parameters
    ----------
    one
        A type.
    other
        The type the same column has elsewhere.

    Returns
    -------
    bool
        Whether every field has the same id and name in both.
    """
    if isinstance(one, StructType) and isinstance(other, StructType):
        return len(one.fields) == len(other.fields) and all(
            a.field_id == b.field_id
            and a.name == b.name
            and _same_names(a.field_type, b.field_type)
            for a, b in zip(one.fields, other.fields, strict=True)
        )
    if isinstance(one, ListType) and isinstance(other, ListType):
        return _same_names(one.element_type, other.element_type)
    if isinstance(one, MapType) and isinstance(other, MapType):
        return _same_names(one.key_type, other.key_type) and _same_names(
            one.value_type, other.value_type
        )
    return True


def _offsets(array: pa.Array) -> pa.Array:
    """Give the offsets of a list or map, in memory of their own.

    Arrow takes no marks for NULL together with offsets that are a slice.

    Parameters
    ----------
    array
        The list or map.

    Returns
    -------
    pa.Array
        Where each row begins in the elements, and where the last one ends.
    """
    if isinstance(array, pa.FixedSizeListArray):
        size, first = array.type.list_size, array.offset
        return pa.array([size * row for row in range(first, first + len(array) + 1)], pa.int32())
    return pc.call_function("add", [array.offsets, 0])


class KeepsValues(ArrowProjectionVisitor):
    """pyiceberg's conversion of a batch, with every value inside lists and maps kept."""

    def _is_kept(self, array: pa.Array, last: pa.Array, inside: Sequence[NestedField]) -> bool:
        """Tell whether pyiceberg itself keeps every value of a list or map.

        Parameters
        ----------
        array
            The list or map as it was.
        last
            Its elements or its values, converted.
        inside
            The field of its elements, or those of its keys and values.

        Returns
        -------
        bool
            Whether it does.
        """
        if isinstance(last, pa.StructArray):
            return array.null_count == 0 and not isinstance(array, pa.FixedSizeListArray)
        return all(
            _same_names(field.field_type, self._file_schema.find_field(field.field_id).field_type)
            for field in inside
        )

    def list(
        self, list_type: ListType, list_array: pa.Array | None, value_array: pa.Array | None
    ) -> pa.Array | None:
        """Convert a list.

        Parameters
        ----------
        list_type
            The type it gets.
        list_array
            The list as it was, or `None` if the file does not have it.
        value_array
            Its elements, converted.

        Returns
        -------
        pa.Array or None
            The converted list.
        """
        element = list_type.element_field
        if (
            list_array is None
            or value_array is None
            or self._is_kept(list_array, value_array, [element])
        ):
            return super().list(list_type, list_array, value_array)
        values = self._cast_if_needed(element, value_array)
        field = self._construct_field(element, values.type)
        is_large = isinstance(list_array, pa.LargeListArray)
        return (pa.LargeListArray if is_large else pa.ListArray).from_arrays(
            _offsets(list_array),
            values,
            type=pa.large_list(field) if is_large else pa.list_(field),
            mask=list_array.is_null(),
        )

    def map(
        self,
        map_type: MapType,
        map_array: pa.Array | None,
        key_result: pa.Array | None,
        value_result: pa.Array | None,
    ) -> pa.Array | None:
        """Convert a map.

        Parameters
        ----------
        map_type
            The type it gets.
        map_array
            The map as it was, or `None` if the file does not have it.
        key_result
            Its keys, converted.
        value_result
            Its values, converted.

        Returns
        -------
        pa.Array or None
            The converted map.
        """
        key, value = map_type.key_field, map_type.value_field
        if (
            map_array is None
            or key_result is None
            or value_result is None
            or self._is_kept(map_array, value_result, [key, value])
        ):
            return super().map(map_type, map_array, key_result, value_result)
        keys = self._cast_if_needed(key, key_result)
        values = self._cast_if_needed(value, value_result)
        return pa.MapArray.from_arrays(
            _offsets(map_array),
            keys,
            values,
            type=pa.map_(
                self._construct_field(key, keys.type), self._construct_field(value, values.type)
            ),
            mask=map_array.is_null(),
        )


def install() -> None:
    """Make pyiceberg convert rows with `KeepsValues`. A second call changes nothing.

    Raises
    ------
    RuntimeError
        If values still do not come through: this version of pyiceberg works in another way.
    """
    if pyiceberg_arrow.ArrowProjectionVisitor is KeepsValues:
        return
    pyiceberg_arrow.ArrowProjectionVisitor = KeepsValues  # ty: ignore[invalid-assignment]
    pyiceberg_arrow._to_requested_schema = _to_requested_schema  # ty: ignore[invalid-assignment]
    try:
        kept = _keeps_values()
    except Exception as error:
        raise RuntimeError(_CHANGED) from error
    if not kept:
        raise RuntimeError(_CHANGED)


def _sample(name: str) -> tuple[Schema, list[dict[str, object]]]:
    """Build every kind of list and map that needs care, for `_keeps_values`.

    Parameters
    ----------
    name
        The name of the number inside each.

    Returns
    -------
    tuple
        The schema and three rows: with values, NULL and empty.
    """

    def struct(field_id: int) -> StructType:
        """Build a struct with the number.

        Parameters
        ----------
        field_id
            The number's id.

        Returns
        -------
        StructType
            The struct.
        """
        return StructType(NestedField(field_id, name, LongType(), required=False))

    lists = ListType(31, struct(32), element_required=False)
    one = {name: 5}
    columns: dict[str, tuple[IcebergType, object]] = {
        "l": (ListType(10, struct(11), element_required=False), [one, None]),
        "m": (MapType(20, LongType(), 21, struct(22), value_required=False), [(1, one)]),
        "ll": (ListType(30, lists, element_required=False), [[one], None]),
        "mk": (MapType(40, struct(41), 42, LongType(), value_required=False), [(one, 1)]),
    }
    schema = Schema(
        *(
            NestedField(number, column, kind, required=False)
            for number, (column, (kind, _)) in enumerate(columns.items(), 1)
        )
    )
    full = {column: value for column, (_, value) in columns.items()}
    return schema, [full, dict.fromkeys(columns), {column: [] for column in columns}]


def _keeps_values() -> bool:
    """Convert lists and maps with a NULL, with and without a new name, as a scan or write does.

    Returns
    -------
    bool
        Whether all values come out as they were.
    """
    before, rows = _sample("a")
    batch = pa.RecordBatch.from_pylist(
        rows, schema=pyiceberg_arrow.schema_to_pyarrow(before, include_field_ids=False)
    )
    return all(
        pyiceberg_arrow._to_requested_schema(after, before, batch).to_pylist() == expected
        for after, expected in (_sample("a"), _sample("b"))
    )


install()
