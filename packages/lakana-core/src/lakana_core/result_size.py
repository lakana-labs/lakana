"""The size of a query result once a reader has decoded it.

A dictionary column (DuckDB's `ENUM`) counts its value in every row and a column of nulls counts
each null; every other column counts what Arrow holds. A reader that writes the values out as text
can add weights for what the text and its Python objects take (`Weights`).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

import pyarrow as pa
import pyarrow.compute as pc

NULL_BYTES = 1
"""What one value of a column of type `null` counts; Arrow stores nothing for it."""


MAX_SCHEMA_BYTES = 64 * 1024 * 1024
"""The most bytes the column names and types of a result may take, field names inside the types
included: checked by the worker before a result is stored and by the server before it is read."""

FIELD_BYTES = 300
"""What a column, or a field inside its type, counts besides its name, its metadata and the text of
its type. An Arrow file takes less than that for the structure of each type DuckDB returns, so a
schema within the limit here is within it in the file too."""


def schema_too_large(schema: pa.Schema) -> bool:
    """Say whether the column names and types of a result pass `MAX_SCHEMA_BYTES`.

    Parameters
    ----------
    schema : pyarrow.Schema
        The result's columns.

    Returns
    -------
    bool
        True as soon as the names, the metadata, the texts of the types and `FIELD_BYTES` for each
        field add up to more. The schema is not serialized to find out: that would take its size
        in memory again.
    """
    size = _metadata_size(schema.metadata)
    waiting: list[Iterable[pa.Field]] = [iter(schema)]
    while waiting:
        for field in waiting.pop():
            size += FIELD_BYTES + len(field.name.encode()) + _metadata_size(field.metadata)
            inside = _fields_inside(field.type)
            if not inside or isinstance(field.type, pa.BaseExtensionType):
                size += len(str(field.type).encode())  # a time zone, an extension's parameters
            if isinstance(field.type, pa.ExtensionType):
                size += len(field.type.__arrow_ext_serialize__())
            if size > MAX_SCHEMA_BYTES:
                return True
            if inside:
                waiting.append(inside)
    return False


def _metadata_size(metadata: Mapping[bytes, bytes] | None) -> int:
    """Count the metadata of a schema or a field.

    Parameters
    ----------
    metadata
        The keys and values; DuckDB keeps the coordinate system of a geometry column there.

    Returns
    -------
    int
        Their bytes; 0 for `None`.
    """
    return sum(len(key) + len(value) for key, value in (metadata or {}).items())


def _fields_inside(kind: pa.DataType) -> list[pa.Field]:
    """List the fields directly inside a type.

    Parameters
    ----------
    kind : pyarrow.DataType
        Any type.

    Returns
    -------
    list of pyarrow.Field
        The fields of a struct or union, the element of a list, a map's key and value; none for
        a type without any. A dictionary's are those of its values, an extension's of its storage.
    """
    if isinstance(kind, pa.BaseExtensionType):
        return _fields_inside(kind.storage_type)
    if pa.types.is_dictionary(kind):
        return _fields_inside(kind.value_type)
    if pa.types.is_map(kind):
        return [kind.key_field, kind.item_field]
    if pa.types.is_struct(kind) or pa.types.is_union(kind):
        return [kind.field(i) for i in range(kind.num_fields)]
    return [kind.value_field] if pa.types.is_nested(kind) and kind.num_fields else []


@dataclass(frozen=True, slots=True)
class Weights:
    """What writing values as text takes, counted by `decoded_size`.

    With weights, the field names of a struct also count once per struct that is not null, and the
    names of a map's keys and values once per entry, each as often as `nested_text` says.

    Parameters
    ----------
    value
        Bytes added for each value, a nested one and the elements inside it too.
    struct
        Bytes added for each struct and each map entry, besides `value`.
    binary
        How often the bytes of a binary value count.
    nested_text
        How often the bytes of a text inside a list, struct, map or union count, and those of a
        field name.
    """

    value: int = 0
    struct: int = 0
    binary: int = 1
    nested_text: int = 1


def decoded_size(
    data: pa.RecordBatch | pa.Table | pa.ChunkedArray | pa.Array,
    weights: Weights | None = None,
    *,
    nested: bool = False,
) -> int:
    """Count the bytes of Arrow data at the size a reader gets them.

    Without weights, a type that has no dictionary and no null type in it counts exactly its
    `nbytes`.

    Parameters
    ----------
    data
        A batch, a table, a column or an array of the types DuckDB returns, checked before.
    weights
        What the values take as text besides; `None` counts the values alone.
    nested
        Whether the data is inside a nested value.

    Returns
    -------
    int
        The bytes: each dictionary value as often as the rows name it, everything else as Arrow
        holds it, and the `weights`.
    """
    if isinstance(data, (pa.RecordBatch, pa.Table)):
        return sum(decoded_size(column, weights, nested=nested) for column in data.columns)
    if isinstance(data, pa.ChunkedArray):
        return sum(decoded_size(chunk, weights, nested=nested) for chunk in data.chunks)
    if len(data) == 0:
        return 0
    if isinstance(data, pa.ExtensionArray):
        return decoded_size(data.storage, weights, nested=nested)
    kind = data.type
    own = weights.value * len(data) if weights else 0
    if pa.types.is_null(kind):
        return own + NULL_BYTES * len(data)
    if pa.types.is_dictionary(kind):
        return own + _taken_size(data, weights, nested=nested)
    children = _children(data)
    if weights and pa.types.is_struct(kind):
        names = sum(len(field.name.encode()) for field in kind)
        own += (len(data) - data.null_count) * (weights.struct + weights.nested_text * names)
    held = data.nbytes - sum(child.nbytes for child in children)
    own += held * _times(kind, weights, nested=nested)
    return own + sum(decoded_size(child, weights, nested=True) for child in children)


def _times(kind: pa.DataType, weights: Weights | None, *, nested: bool) -> int:
    """Say how often the bytes of a type's values count.

    Parameters
    ----------
    kind : pyarrow.DataType
        The type.
    weights
        As for `decoded_size`.
    nested
        As for `decoded_size`.

    Returns
    -------
    int
        1 for every type but binary and nested text.
    """
    if weights is None:
        return 1
    if (
        pa.types.is_binary(kind)
        or pa.types.is_large_binary(kind)
        or pa.types.is_binary_view(kind)
        or pa.types.is_fixed_size_binary(kind)
    ):
        return weights.binary
    if nested and (
        pa.types.is_string(kind) or pa.types.is_large_string(kind) or pa.types.is_string_view(kind)
    ):
        return weights.nested_text
    return 1


def _children(array: pa.Array) -> list[pa.Array]:
    """List the arrays inside a nested array, cut to the rows the array covers.

    Parameters
    ----------
    array : pyarrow.Array
        Any array.

    Returns
    -------
    list of pyarrow.Array
        The elements of a list or map, the fields of a struct or union; none for other types.
    """
    kind = array.type
    if pa.types.is_struct(kind) or pa.types.is_union(kind):
        return [array.field(i) for i in range(kind.num_fields)]
    if pa.types.is_fixed_size_list(kind):
        size = kind.list_size
        return [array.values.slice(array.offset * size, len(array) * size)]
    if pa.types.is_list(kind) or pa.types.is_large_list(kind) or pa.types.is_map(kind):
        first, last = array.offsets[0].as_py(), array.offsets[-1].as_py()
        return [array.values.slice(first, last - first)]
    return []


def _taken_size(array: pa.DictionaryArray, weights: Weights | None, *, nested: bool) -> int:
    """Count a dictionary array's values as often as its rows name them.

    Parameters
    ----------
    array : pyarrow.DictionaryArray
        The array.
    weights
        As for `decoded_size`; counted for the elements inside a nested value.
    nested
        As for `decoded_size`.

    Returns
    -------
    int
        The bytes of the values taken, and four bytes a row for where each one ends.
    """
    values = array.dictionary
    if pa.types.is_string(values.type) or pa.types.is_large_string(values.type):
        sizes = pc.call_function("binary_length", [values]).cast(pa.int64())
        times = _times(values.type, weights, nested=nested)
    else:
        measured = [
            decoded_size(values.slice(i, 1), weights, nested=nested) for i in range(len(values))
        ]
        sizes, times = pa.array(measured, pa.int64()), 1
    taken = pc.call_function("sum", [sizes.take(array.indices)]).as_py()
    return (taken or 0) * times + 4 * len(array)
