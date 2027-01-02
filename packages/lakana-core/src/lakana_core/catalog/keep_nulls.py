"""Keep a NULL list or map apart from an empty one when pyiceberg converts rows.

pyiceberg converts every batch that it reads from or writes to a data file with its
`ArrowProjectionVisitor`. That class builds a list of structs, or a map with struct values, anew
without the marks that say which of them are NULL, so a NULL comes out empty. `KeepsNulls` is the
same class with the marks put back.

pyiceberg takes the class from its own module, in the functions that Lakana's scans, copies of
rows and writers call, and has no parameter for another one. So `install` replaces it there, for
the whole process, once, when this module is imported. The package `lakana_core.catalog` imports
it, so it is in place before any of its modules can read or write a table; no other package
converts rows with pyiceberg.

This module can go when pyiceberg keeps the marks itself: `test_keep_nulls.py` states what it does
today, and that test fails then.
"""

from __future__ import annotations

from importlib.metadata import version

import pyarrow as pa
import pyarrow.compute as pc
from pyiceberg.io import pyarrow as pyiceberg_arrow
from pyiceberg.schema import Schema
from pyiceberg.types import ListType, LongType, MapType, NestedField, StructType

_CHANGED = (
    f"Lakana cannot start with the installed pyiceberg {version('pyiceberg')}: it converts rows in "
    "another way than Lakana expects, so a NULL list or map could be read and written as an empty "
    "one. Install pyiceberg 0.12.0, which is known to work."
)

try:
    from pyiceberg.io.pyarrow import ArrowProjectionVisitor
except ImportError as error:
    raise RuntimeError(_CHANGED) from error


class KeepsNulls(ArrowProjectionVisitor):
    """pyiceberg's conversion of a batch, with NULL lists and maps kept."""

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
        made = super().list(list_type, list_array, value_array)
        if made is None or list_array is None or made.null_count == list_array.null_count:
            return made
        return type(made).from_arrays(
            # A mask is not accepted with offsets that are a slice, and this copies them.
            pc.call_function("add", [made.offsets, 0]),
            made.values,
            type=made.type,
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
        made = super().map(map_type, map_array, key_result, value_result)
        if made is None or map_array is None or made.null_count == map_array.null_count:
            return made
        return pa.MapArray.from_arrays(
            pc.call_function("add", [made.offsets, 0]),
            made.keys,
            made.items,
            type=made.type,
            mask=map_array.is_null(),
        )


def install() -> None:
    """Make pyiceberg convert rows with `KeepsNulls`. A second call changes nothing.

    Raises
    ------
    RuntimeError
        If a NULL still does not come through: this version of pyiceberg works in another way.
    """
    if pyiceberg_arrow.ArrowProjectionVisitor is KeepsNulls:
        return
    pyiceberg_arrow.ArrowProjectionVisitor = KeepsNulls  # ty: ignore[invalid-assignment]
    try:
        kept = _keeps_nulls()
    except Exception as error:
        raise RuntimeError(_CHANGED) from error
    if not kept:
        raise RuntimeError(_CHANGED)


def _keeps_nulls() -> bool:
    """Convert a NULL and an empty list and map, as a scan or a write does.

    Returns
    -------
    bool
        Whether all of them come out as they were.
    """
    struct = StructType(NestedField(5, "a", LongType(), required=False))
    pairs = StructType(NestedField(8, "a", LongType(), required=False))
    schema = Schema(
        NestedField(1, "l", ListType(3, struct, element_required=False), required=False),
        NestedField(2, "m", MapType(6, LongType(), 7, pairs, value_required=False), required=False),
    )
    rows = [{"l": None, "m": None}, {"l": [], "m": []}]
    batch = pa.RecordBatch.from_pylist(
        rows, schema=pyiceberg_arrow.schema_to_pyarrow(schema, include_field_ids=False)
    )
    return pyiceberg_arrow._to_requested_schema(schema, schema, batch).to_pylist() == rows


install()
