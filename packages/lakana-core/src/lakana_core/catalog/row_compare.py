"""Compare the rows of new data files with those they replace, value by value and in order.

The last proof of a compaction (`rewrite.copy_rows`) before it commits. Both sides are read again
from storage with pyarrow alone: not with pyiceberg's conversion, which made the new files, so
that a fault in it shows here too. What a table's column is in a file is worked out here, by the
field ids in the file:

- A field is found by its id at the same place, whatever its name was. One that the table has
  dropped is not looked at. One that the file lacks counts as NULL.
- Values of a narrower type are widened to the type the table has now. A value that does not fit,
  such as a time with nanoseconds, counts as different, because a copy would lose something.
- Lists, maps and structs are taken apart: first which of them are NULL and how long they are, then
  what is in them. So NULL, empty and a NULL inside are three different things.
- Numbers with a fraction are compared bit by bit: NaN equals itself, and 0.0 is not -0.0.

A few megabytes of each side are in memory at a time (`small_batches`), beside the compressed row
group they are read from.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from functools import partial

import pyarrow as pa
import pyarrow.compute as pc
from pyiceberg.io import FileIO
from pyiceberg.io.pyarrow import schema_to_pyarrow
from pyiceberg.manifest import DataFile
from pyiceberg.schema import Schema
from pyiceberg.types import (
    BinaryType,
    FixedType,
    IcebergType,
    ListType,
    MapType,
    StringType,
    StructType,
    UUIDType,
)

from lakana_core.catalog.footers import field_id_of
from lakana_core.catalog.small_batches import read_small_batches


@dataclass(frozen=True)
class _Piece:
    """Some rows of a data file.

    Parameters
    ----------
    number
        Which file.
    rows
        How many they are.
    columns
        The table's columns that the file has, by field id.
    """

    number: int
    rows: int
    columns: Mapping[int, pa.Array]


def different_column(
    replaced: Sequence[DataFile],
    added: Sequence[DataFile],
    schema: Schema,
    file_io: FileIO,
    go_on: Callable[[], None],
    look: Callable[[int, int, pa.Array], None],
    limit: int | None = None,
) -> str | None:
    """Find the first column with a value that is not the same on both sides.

    Parameters
    ----------
    replaced
        The replaced files, in the order of their rows.
    added
        The new files, with as many rows.
    schema
        The table's schema.
    file_io
        Reads its storage.
    go_on
        Called before each step; what it raises ends the comparison.
    look
        Called with values of the new files: which file, the innermost field and its values.
    limit
        How many bytes a replaced file may take in memory (`read_small_batches`).

    Returns
    -------
    str or None
        The name of the column, or an empty text if the files have not as many rows. `None` if
        every row is the same.
    """
    old = _pieces(replaced, schema, file_io, limit, go_on)
    new = _pieces(added, schema, file_io, None, go_on)
    one = other = None
    at = at_other = 0
    while True:
        go_on()
        if one is None or at == one.rows:
            one, at = next(old, None), 0
        if other is None or at_other == other.rows:
            other, at_other = next(new, None), 0
        if one is None or other is None:
            return None if one is other else ""
        rows = min(one.rows - at, other.rows - at_other)
        see = partial(look, other.number)
        for column in schema.fields:
            values, others = (
                None if array is None else array.slice(start, rows)
                for array, start in (
                    (one.columns.get(column.field_id), at),
                    (other.columns.get(column.field_id), at_other),
                )
            )
            if not _same_values(column.field_id, column.field_type, values, others, see):
                return column.name
        at, at_other = at + rows, at_other + rows


def _pieces(
    files: Sequence[DataFile],
    schema: Schema,
    file_io: FileIO,
    limit: int | None,
    go_on: Callable[[], None],
) -> Iterator[_Piece]:
    """Read data files piece by piece.

    Parameters
    ----------
    files
        The files.
    schema
        The table's schema.
    file_io
        Reads its storage.
    limit
        How many bytes one may take in memory.
    go_on
        As for `different_column`.

    Yields
    ------
    _Piece
        The rows, none of them empty.
    """
    wanted = {column.field_id for column in schema.fields}
    for number, file in enumerate(files):
        for batch in read_small_batches(file_io, file, wanted, limit, go_on):
            yield _Piece(number, batch.num_rows, _by_id(batch.schema, batch.columns))


def _by_id(fields: pa.Schema | pa.StructType, arrays: Sequence[pa.Array]) -> dict[int, pa.Array]:
    """Name arrays by the ids of their fields.

    Parameters
    ----------
    fields
        The fields.
    arrays
        One for each.

    Returns
    -------
    dict
        Field id to array, without the fields that have no id.
    """
    pairs = zip(map(field_id_of, fields), arrays, strict=True)
    return {field_id: array for field_id, array in pairs if field_id is not None}


def _same_values(
    field_id: int,
    kind: IcebergType,
    one: pa.Array | None,
    other: pa.Array | None,
    see: Callable[[int, pa.Array], None],
) -> bool:
    """Compare the values of a field.

    Parameters
    ----------
    field_id
        The field.
    kind
        The type the table gives it.
    one
        Its values on one side; `None` if a file lacks it, so that all are NULL.
    other
        As many on the other side.
    see
        Called with those of the other side, for each innermost field.

    Returns
    -------
    bool
        Whether each is the same.
    """
    if one is None or other is None:
        there = other if one is None else one
        return there is None or there.null_count == len(there)
    if isinstance(kind, StructType):
        if not one.is_valid().equals(other.is_valid()):
            return False
        mine, theirs = (_by_id(side.type, side.flatten()) for side in (one, other))
        return all(
            _same_values(
                field.field_id,
                field.field_type,
                mine.get(field.field_id),
                theirs.get(field.field_id),
                see,
            )
            for field in kind.fields
        )
    if isinstance(kind, (ListType, MapType)):
        one, other = _as_list(one), _as_list(other)
        lengths, others = (
            pc.call_function("list_value_length", [side]).cast(pa.int64()) for side in (one, other)
        )
        if not lengths.equals(others):  # NULL for a list that is NULL
            return False
        one, other = one.flatten(), other.flatten()
        if isinstance(kind, ListType):
            return _same_values(kind.element_id, kind.element_type, one, other, see)
        (keys, values), (other_keys, other_values) = one.flatten(), other.flatten()
        return _same_values(kind.key_id, kind.key_type, keys, other_keys, see) and _same_values(
            kind.value_id, kind.value_type, values, other_values, see
        )
    try:
        one, other = _plain(kind, one), _plain(kind, other)
    except pa.ArrowInvalid:
        return False
    see(field_id, other)
    return _bits(one).equals(_bits(other))


def _as_list(array: pa.Array) -> pa.Array:
    """Read a map as a list of its entries.

    Parameters
    ----------
    array
        A map or a list.

    Returns
    -------
    pa.Array
        The list.
    """
    if not isinstance(array, pa.MapArray):
        return array
    entry = pa.struct([array.type.key_field, array.type.item_field])
    return array.cast(pa.list_(pa.field("entry", entry, nullable=False)))


def _plain(kind: IcebergType, array: pa.Array) -> pa.Array:
    """Bring values into one form for all writers.

    Parameters
    ----------
    kind
        The type the table gives them, which is not nested.
    array
        The values, of that type or one that is widened to it.

    Returns
    -------
    pa.Array
        The values.

    Raises
    ------
    pa.ArrowInvalid
        If a value does not fit the type, such as a time with nanoseconds.
    """
    if isinstance(array, pa.ExtensionArray):
        array = array.storage
    if isinstance(kind, StringType):
        wanted = pa.large_string()
    elif isinstance(kind, BinaryType):
        wanted = pa.large_binary()
    elif isinstance(kind, (FixedType, UUIDType)):
        wanted = pa.binary(16 if isinstance(kind, UUIDType) else len(kind))
    else:
        wanted = schema_to_pyarrow(kind)
    if array.type != wanted:
        array = array.cast(wanted)  # raises where that loses something
    return array


def _bits(array: pa.Array) -> pa.Array:
    """Give numbers with a fraction as the bits they are stored in, so that NaN equals itself.

    Parameters
    ----------
    array
        Any values.

    Returns
    -------
    pa.Array
        The bits; other values as they are.
    """
    if not pa.types.is_floating(array.type):
        return array
    return array.view(pa.int32() if array.type.bit_width == 32 else pa.int64())
