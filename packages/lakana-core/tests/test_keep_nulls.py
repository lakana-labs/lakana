"""A NULL list or map stays apart from an empty one in everything pyiceberg converts."""

from __future__ import annotations

import random
import re
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pyarrow as pa
import pyarrow.parquet as pq
import pyiceberg
import pytest
from pyiceberg.io import pyarrow as pyiceberg_arrow
from pyiceberg.io.pyarrow import PyArrowFileIO, schema_to_pyarrow
from pyiceberg.partitioning import UNPARTITIONED_PARTITION_SPEC
from pyiceberg.schema import Schema, assign_fresh_schema_ids
from pyiceberg.table.metadata import new_table_metadata
from pyiceberg.table.sorting import UNSORTED_SORT_ORDER
from pyiceberg.types import (
    IcebergType,
    ListType,
    LongType,
    MapType,
    NestedField,
    StringType,
    StructType,
)

from lakana_core.catalog import keep_nulls
from lakana_core.catalog.keep_nulls import ArrowProjectionVisitor, KeepsNulls, install
from lakana_core.catalog.writes import DataFileWriter

_REFUSAL = (
    rf"cannot start with the installed pyiceberg {re.escape(pyiceberg.__version__)}: "
    r".* Install pyiceberg 0\.12\.0"
)
_STRUCT = StructType(NestedField(0, "a", LongType(), required=False))
_COLUMNS: dict[str, IcebergType] = {
    "list": ListType(0, _STRUCT, element_required=False),
    "map": MapType(0, LongType(), 0, _STRUCT, value_required=False),
}


def _schema(column: IcebergType) -> Schema:
    """Build a schema with one column `c`.

    Parameters
    ----------
    column
        Its type.

    Returns
    -------
    Schema
        The schema, with ids.
    """
    return assign_fresh_schema_ids(Schema(NestedField(1, "c", column, required=False)))


def _batch(schema: Schema, values: list[object]) -> pa.RecordBatch:
    """Build rows of a schema with one column.

    Parameters
    ----------
    schema
        The schema.
    values
        The column's values.

    Returns
    -------
    pa.RecordBatch
        The rows.
    """
    arrow = schema_to_pyarrow(schema, include_field_ids=False)
    return pa.RecordBatch.from_pylist([{"c": value} for value in values], schema=arrow)


def _convert(schema: Schema, batch: pa.RecordBatch) -> list[object]:
    """Convert rows as a scan and a write do.

    Parameters
    ----------
    schema
        Their schema.
    batch
        The rows.

    Returns
    -------
    list
        The column's values after it.
    """
    made = pyiceberg_arrow._to_requested_schema(schema, schema, batch)
    made.validate(full=True)
    return made.column(0).to_pylist()


def _random_type(draw: random.Random, depth: int) -> IcebergType:
    """Make up a type.

    Parameters
    ----------
    draw
        The source of chance.
    depth
        How many levels it may have at most.

    Returns
    -------
    IcebergType
        The type.
    """
    kind = draw.choice("slmp" if depth else "p")
    if kind == "p":
        return draw.choice([LongType(), StringType()])
    inside = _random_type(draw, depth - 1)
    if kind == "s":
        return StructType(*(NestedField(0, name, inside, required=False) for name in ("a", "b")))
    if kind == "l":
        return ListType(0, inside, element_required=False)
    return MapType(0, LongType(), 0, inside, value_required=False)


def _random_value(draw: random.Random, of: IcebergType) -> object:
    """Make up a value; one in four is NULL, at every level.

    Parameters
    ----------
    draw
        The source of chance.
    of
        Its type.

    Returns
    -------
    object
        The value, as pyarrow takes it.
    """
    if draw.random() < 0.25:
        return None
    if isinstance(of, StructType):
        return {field.name: _random_value(draw, field.field_type) for field in of.fields}
    if isinstance(of, ListType):
        return [_random_value(draw, of.element_type) for _ in range(draw.randrange(4))]
    if isinstance(of, MapType):
        return [(key, _random_value(draw, of.value_type)) for key in range(draw.randrange(4))]
    return draw.randrange(99) if isinstance(of, LongType) else "x" * draw.randrange(4)


@pytest.mark.parametrize("column", list(_COLUMNS.values()), ids=list(_COLUMNS))
def test_what_pyiceberg_does_on_its_own(column: IcebergType) -> None:
    """When this fails because pyiceberg keeps the NULL, `keep_nulls` can go."""
    schema = _schema(column)
    with mock.patch.object(pyiceberg_arrow, "ArrowProjectionVisitor", ArrowProjectionVisitor):
        assert _convert(schema, _batch(schema, [None, []])) == [[], []]


def test_random_types_come_through_whole_sliced_filtered_and_reordered() -> None:
    """At every depth, a NULL stays NULL and an empty value stays empty."""
    draw = random.Random(1)
    for _ in range(150):
        column = _random_type(draw, 4)
        schema = _schema(column)
        rows = _batch(schema, [_random_value(draw, column) for _ in range(12)])
        kept = pa.array([draw.random() < 0.6 for _ in range(12)])
        for batch in (rows, rows.slice(3, 6), rows.filter(kept), rows.take(pa.array([5, 1, 7, 7]))):
            assert _convert(schema, batch) == batch.column(0).to_pylist(), str(column)


def test_elements_below_a_null_do_not_move_to_another_row() -> None:
    """Arrow lets a NULL list have elements; they belong to no row."""
    schema = _schema(_COLUMNS["list"])
    elements = pa.StructArray.from_arrays([pa.array([1, 2, 3, 4])], ["a"])
    lists = pa.LargeListArray.from_arrays(
        pa.array([0, 2, 3, 4], pa.int64()), elements, mask=pa.array([False, True, False])
    )
    batch = pa.RecordBatch.from_arrays([lists], ["c"])
    assert _convert(schema, batch) == [[{"a": 1}, {"a": 2}], None, [{"a": 4}]]


@pytest.mark.parametrize("kind", ["list", "map"])
def test_the_writer_keeps_a_null_in_the_file(kind: str, tmp_path: Path) -> None:
    """Also in rows that are a slice or a selection of others."""
    schema = _schema(_COLUMNS[kind])
    value: object = [{"a": 1}, None] if kind == "list" else [(7, {"a": 1}), (8, None)]
    rows = _batch(schema, [value, None, [], value, None])
    picked = rows.filter(pa.array([False, True, True, True, False]))
    metadata = new_table_metadata(
        schema, UNPARTITIONED_PARTITION_SPEC, UNSORTED_SORT_ORDER, tmp_path.as_uri(), {}
    )
    (tmp_path / "data").mkdir()
    files = DataFileWriter(metadata, PyArrowFileIO(), max_rows=None).write(
        [rows, rows.slice(1, 3), picked]
    )
    paths = [file.file_path.removeprefix("file://") for file in files]
    stored = [one for path in paths for one in pq.read_table(path)["c"].to_pylist()]
    assert stored == [value, None, [], value, None, None, [], value, None, [], value]


def test_any_module_of_the_catalog_puts_the_class_in_place() -> None:
    """In a process of its own, since this file imports the class itself."""
    program = (
        "import lakana_core.catalog.identity; from pyiceberg.io import pyarrow; "
        "print(pyarrow.ArrowProjectionVisitor.__name__)"
    )
    done = subprocess.run([sys.executable, "-c", program], capture_output=True, text=True)
    assert done.stdout.strip() == "KeepsNulls", done.stderr


def test_a_second_call_changes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(keep_nulls, "_keeps_nulls", mock.Mock(side_effect=AssertionError))
    install()
    assert pyiceberg_arrow.ArrowProjectionVisitor is KeepsNulls
    assert ArrowProjectionVisitor.__module__ == "pyiceberg.io.pyarrow"


@pytest.mark.parametrize(
    ("owner", "name", "other"),
    [
        (pyiceberg_arrow, "_to_requested_schema", None),
        (ArrowProjectionVisitor, "list", lambda _self, _type: None),
        (ArrowProjectionVisitor, "map", None),
        (KeepsNulls, "list", ArrowProjectionVisitor.list),
        (KeepsNulls, "map", ArrowProjectionVisitor.map),
    ],
    ids=["conversion", "list", "map", "list_not_used", "map_not_used"],
)
def test_a_pyiceberg_that_works_in_another_way_stops_the_start(
    monkeypatch: pytest.MonkeyPatch, owner: object, name: str, other: object
) -> None:
    monkeypatch.setattr(pyiceberg_arrow, "ArrowProjectionVisitor", ArrowProjectionVisitor)
    monkeypatch.setattr(owner, name, other)
    with pytest.raises(RuntimeError, match=_REFUSAL):
        install()


def test_a_pyiceberg_without_the_class_stops_the_start(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delattr(pyiceberg_arrow, "ArrowProjectionVisitor")
    source = Path(keep_nulls.__file__)
    with pytest.raises(RuntimeError, match=_REFUSAL):
        exec(compile(source.read_text(), source, "exec"), {"__name__": "again"})


def test_only_the_catalog_converts_rows_with_pyiceberg() -> None:
    """Another package that did could run without the catalog, and so without the class."""
    names = re.compile(
        r"\b(ArrowScan|write_file|to_arrow_batch_reader|_to_requested_schema)\b|\.to_arrow\("
    )
    packages = Path(__file__).parents[2]
    catalog = packages / "lakana-core" / "src" / "lakana_core" / "catalog"
    found = [
        path.name
        for package in ("lakana-core", "lakana-server", "lakana-worker")
        for path in (packages / package / "src").rglob("*.py")
        if catalog not in path.parents
        and "pyiceberg" in (text := path.read_text())
        and names.search(text)
    ]
    assert found == []
