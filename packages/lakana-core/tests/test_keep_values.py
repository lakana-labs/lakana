"""Every value inside a list or map comes through everything pyiceberg converts."""

from __future__ import annotations

import itertools
import random
import re
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from unittest import mock

import pyarrow as pa
import pyarrow.parquet as pq
import pyiceberg
import pytest
from pyiceberg.io import pyarrow as pyiceberg_arrow
from pyiceberg.io.fileformat import FileFormatFactory
from pyiceberg.io.pyarrow import PyArrowFileIO, pyarrow_to_schema, schema_to_pyarrow
from pyiceberg.manifest import FileFormat
from pyiceberg.partitioning import UNPARTITIONED_PARTITION_SPEC
from pyiceberg.schema import Schema, assign_fresh_schema_ids, sanitize_column_names
from pyiceberg.table.metadata import new_table_metadata
from pyiceberg.table.sorting import UNSORTED_SORT_ORDER
from pyiceberg.types import (
    IcebergType,
    IntegerType,
    ListType,
    LongType,
    MapType,
    NestedField,
    StringType,
    StructType,
)

from lakana_core.catalog import keep_values
from lakana_core.catalog.keep_values import ArrowProjectionVisitor, KeepsValues, install
from lakana_core.catalog.writes import DataFileWriter

_REFUSAL = (
    rf"cannot start with the installed pyiceberg {re.escape(pyiceberg.__version__)}: "
    r".* Install pyiceberg 0\.12\.0"
)
_NAMES = ["a-b", "my city", "2nd", "co\u2082", "p", "q", "P"]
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


def _renamed(schema: Schema, name: str) -> Schema:
    """Rename every field `a`.

    Parameters
    ----------
    schema
        A schema.
    name
        The new name.

    Returns
    -------
    Schema
        The schema with it.
    """
    return Schema.model_validate_json(
        schema.model_dump_json().replace('"name":"a"', f'"name":"{name}"')
    )


def _convert(schema: Schema, batch: pa.RecordBatch, now: Schema | None = None) -> list[object]:
    """Convert rows as a scan and a write do.

    Parameters
    ----------
    schema
        Their schema.
    batch
        The rows.
    now
        The schema they get, the same one when not given.

    Returns
    -------
    list
        The column's values after it.
    """
    made = pyiceberg_arrow._to_requested_schema(now or schema, schema, batch)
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
        return draw.choice([IntegerType(), StringType()])
    inside = _random_type(draw, depth - 1)
    if kind == "s":
        names = draw.sample(_NAMES, draw.randrange(1, 4))
        return StructType(*(NestedField(0, name, inside, required=False) for name in names))
    if kind == "l":
        return ListType(0, inside, element_required=False)
    in_key = StructType(NestedField(0, draw.choice(_NAMES), IntegerType(), required=False))
    return MapType(0, draw.choice([IntegerType(), in_key]), 0, inside, value_required=False)


def _random_value(draw: random.Random, of: IcebergType) -> object:
    """Make up a value; one in four is NULL, at every level but the key of a map.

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
        keys = [_random_value(draw, of.key_type) for _ in range(draw.randrange(4))]
        return [(key, _random_value(draw, of.value_type)) for key in keys if key is not None]
    return draw.randrange(99) if isinstance(of, IntegerType) else "x" * draw.randrange(4)


def _changed(draw: random.Random, of: IcebergType, new_ids: Iterator[int]) -> IcebergType:
    """Change a type at random, as an Iceberg client may.

    Parameters
    ----------
    draw
        The source of chance.
    of
        The type.
    new_ids
        Ids for new fields.

    Returns
    -------
    IcebergType
        The type with fields renamed (also to each other's names), dropped and added again under
        the same name, reordered, dropped or added, and numbers made wider. Keys stay.
    """
    if isinstance(of, ListType):
        return ListType(of.element_id, _changed(draw, of.element_type, new_ids), False)
    if isinstance(of, MapType):
        value = _changed(draw, of.value_type, new_ids)
        return MapType(of.key_id, of.key_type, of.value_id, value, False)
    if not isinstance(of, StructType):
        return LongType() if isinstance(of, IntegerType) and draw.random() < 0.3 else of
    fields = [(f.field_id, f.name, _changed(draw, f.field_type, new_ids)) for f in of.fields]
    match draw.randrange(8):
        case 0 | 1:
            names = draw.sample(_NAMES, len(fields))
            fields = [(one[0], name, one[2]) for one, name in zip(fields, names, strict=True)]
        case 2:
            fields[0] = (next(new_ids), fields[0][1], StringType())
        case 3:
            draw.shuffle(fields)
        case 4:
            fields = fields[1:] or fields
        case 5:
            fields.append((next(new_ids), "new", IntegerType()))
    return StructType(*(NestedField(*field, required=False) for field in fields))


def _by_id(value: object, was: IcebergType, now: IcebergType) -> object:
    """Give the value that a reader has to see after a change of the type.

    Parameters
    ----------
    value
        The value under the earlier type.
    was
        The earlier type.
    now
        The type it is read with.

    Returns
    -------
    object
        The value, with each field found by its id.
    """
    if isinstance(value, dict) and isinstance(now, StructType) and isinstance(was, StructType):
        old = {field.field_id: field for field in was.fields}
        return {
            field.name: _by_id(value[one.name], one.field_type, field.field_type)
            if (one := old.get(field.field_id))
            else None
            for field in now.fields
        }
    if isinstance(value, list) and isinstance(now, ListType) and isinstance(was, ListType):
        return [_by_id(one, was.element_type, now.element_type) for one in value]
    if isinstance(value, list) and isinstance(now, MapType) and isinstance(was, MapType):
        return [(key, _by_id(one, was.value_type, now.value_type)) for key, one in value]
    return value


@pytest.mark.parametrize("column", list(_COLUMNS.values()), ids=list(_COLUMNS))
def test_what_pyiceberg_does_with_a_null(column: IcebergType) -> None:
    """When this fails and the next one too, `keep_values` can go."""
    schema = _schema(column)
    with mock.patch.object(pyiceberg_arrow, "ArrowProjectionVisitor", ArrowProjectionVisitor):
        assert _convert(schema, _batch(schema, [None, []])) == [[], []]


@pytest.mark.parametrize("kind", ["list", "map"])
def test_what_pyiceberg_does_with_another_name(kind: str) -> None:
    """Inside a list of lists and in the key of a map to numbers it goes by name."""
    column: IcebergType = (
        ListType(0, ListType(0, _STRUCT, element_required=False), element_required=False)
        if kind == "list"
        else MapType(0, _STRUCT, 0, LongType(), value_required=False)
    )
    schema = _schema(column)
    now = _renamed(schema, "b")
    batch = _batch(schema, [[[{"a": 1}]] if kind == "list" else [({"a": 1}, 2)]])
    lost, kept = ([[{"b": one}]] if kind == "list" else [({"b": one}, 2)] for one in (None, 1))
    assert _convert(schema, batch, now) == [kept]
    with mock.patch.object(pyiceberg_arrow, "ArrowProjectionVisitor", ArrowProjectionVisitor):
        assert _convert(schema, batch, now) == [lost]


def test_a_new_field_does_not_get_the_values_of_a_dropped_one_with_its_name() -> None:
    schemas = [
        Schema(
            NestedField(
                1,
                "c",
                ListType(
                    2,
                    ListType(3, StructType(NestedField(field_id, "a", LongType(), required=False))),
                ),
            )
        )
        for field_id in (4, 5)
    ]
    batch = _batch(schemas[0], [[[{"a": 1}]]])
    assert _convert(schemas[0], batch, schemas[1]) == [[[{"a": None}]]]


def test_random_types_come_through_a_data_file_and_a_change_of_the_schema() -> None:
    """Written, read back and read with a changed type; whole, sliced, filtered and reordered."""
    draw, new_ids = random.Random(1), itertools.count(1_000)
    model = FileFormatFactory.get(FileFormat.PARQUET)
    for _ in range(150):
        schema = _schema(_random_type(draw, 4))
        was = schema.fields[0].field_type
        now = _changed(draw, was, new_ids)
        rows = _batch(schema, [_random_value(draw, was) for _ in range(12)])
        kept = pa.array([draw.random() < 0.6 for _ in range(12)])
        for batch in (rows, rows.slice(3, 6), rows.filter(kept), rows.take(pa.array([5, 1, 7, 7]))):
            in_file = pyiceberg_arrow._to_requested_schema(
                sanitize_column_names(schema),
                schema,
                batch,
                include_field_ids=True,
                format_model=model,
            )
            in_file.validate(full=True)
            stated = pyarrow_to_schema(in_file.schema)
            values = batch.column(0).to_pylist()
            assert _convert(stated, in_file, schema) == values, str(was)
            changed = Schema(NestedField(1, "c", now, required=False))
            expected = [_by_id(value, was, now) for value in values]
            assert _convert(stated, in_file, changed) == expected, f"{was} -> {now}"


def test_lists_and_maps_that_pyiceberg_keeps_are_left_to_it() -> None:
    """They cost nothing more: only a NULL or another name makes the rest necessary."""
    lists = ListType(0, ListType(0, _STRUCT, element_required=False), element_required=False)
    maps = MapType(0, _STRUCT, 0, LongType(), value_required=False)
    values: list[tuple[IcebergType, list[object]]] = [
        (_COLUMNS["list"], [[{"a": 1}, None], []]),
        (_COLUMNS["map"], [[(1, {"a": 1})], []]),
        (lists, [[[{"a": 1}]], None]),
        (maps, [[({"a": 1}, 2)], None]),
    ]
    with mock.patch.object(keep_values, "_offsets", side_effect=AssertionError):
        for column, rows in values:
            schema = _schema(column)
            assert _convert(schema, _batch(schema, rows)) == rows


@pytest.mark.parametrize("sliced", [False, True])
def test_lists_of_a_fixed_length_keep_their_values(sliced: bool) -> None:
    struct = pa.struct([("a", pa.int64())])
    one, two = {"a": 1}, {"a": 2}
    first = 1 if sliced else 0
    schema = _schema(_COLUMNS["list"])
    rows: list[object] = [[one, two], None, [None, one]]
    column = pa.array(rows, pa.list_(struct, 2))[first:]
    for part in (column, column.drop_null()):
        batch = pa.RecordBatch.from_arrays([part], ["c"])
        assert _convert(schema, batch) == part.to_pylist()
    lists = _schema(ListType(0, _COLUMNS["list"], element_required=False))
    rows = [[[one], [two]], None, [[], [one, None]]]
    column = pa.array(rows, pa.list_(pa.list_(struct), 2))[first:]
    batch = pa.RecordBatch.from_arrays([column], ["c"])
    renamed = str(rows[first:]).replace("'a'", "'b'")
    assert str(_convert(lists, batch, _renamed(lists, "b"))) == renamed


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
    assert done.stdout.strip() == "KeepsValues", done.stderr


def test_a_second_call_changes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(keep_values, "_keeps_values", mock.Mock(side_effect=AssertionError))
    install()
    assert pyiceberg_arrow.ArrowProjectionVisitor is KeepsValues
    assert ArrowProjectionVisitor.__module__ == "pyiceberg.io.pyarrow"


@pytest.mark.parametrize(
    ("owner", "name", "other"),
    [
        (keep_values, "_convert", None),
        (ArrowProjectionVisitor, "list", lambda _self, _type: None),
        (ArrowProjectionVisitor, "map", None),
        (KeepsValues, "list", ArrowProjectionVisitor.list),
        (KeepsValues, "map", ArrowProjectionVisitor.map),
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
    source = Path(keep_values.__file__)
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
