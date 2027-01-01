"""Tests for the field-id map of an Iceberg read: the DuckDB type of every Iceberg type."""

from __future__ import annotations

import pytest
from pyiceberg.types import (
    BinaryType,
    BooleanType,
    DateType,
    DecimalType,
    DoubleType,
    FixedType,
    FloatType,
    GeographyType,
    GeometryType,
    IcebergType,
    IntegerType,
    ListType,
    LongType,
    MapType,
    NestedField,
    StringType,
    StructType,
    TimestampNanoType,
    TimestampType,
    TimestamptzNanoType,
    TimestamptzType,
    TimeType,
    UnknownType,
    UUIDType,
)

from lakana_core.catalog import field_ids
from lakana_core.catalog.field_ids import duckdb_type_of, read_fields, restored
from lakana_core.errors import UnsupportedTableError
from lakana_core.query_rewrite import ReadField

_TYPES = [
    (BooleanType(), "BOOLEAN"),
    (IntegerType(), "INTEGER"),
    (LongType(), "BIGINT"),
    (FloatType(), "FLOAT"),
    (DoubleType(), "DOUBLE"),
    (DecimalType(10, 2), "DECIMAL(10, 2)"),
    (DateType(), "DATE"),
    (TimeType(), "TIME"),
    (TimestampType(), "TIMESTAMP"),
    (TimestamptzType(), "TIMESTAMP WITH TIME ZONE"),
    (StringType(), "VARCHAR"),
    (UUIDType(), "UUID"),
    (BinaryType(), "BLOB"),
    (FixedType(16), "BLOB"),
    (
        StructType(
            NestedField(10, "a b", IntegerType(), required=False),
            NestedField(11, 'q"x', StringType(), required=False),
        ),
        'STRUCT("a b" INTEGER, "q""x" VARCHAR)',
    ),
    (ListType(20, LongType()), "BIGINT[]"),
    (MapType(30, StringType(), 31, DoubleType()), "MAP(VARCHAR, DOUBLE)"),
]
"""Every Iceberg type a read can meet, with the DuckDB type the map names for it."""


@pytest.mark.parametrize(("field_type", "expected"), _TYPES)
def test_every_iceberg_type_has_the_duckdb_type_the_map_names(
    field_type: IcebergType, expected: str
) -> None:
    """A field name inside a struct is quoted, with its own quotes doubled.

    Parameters
    ----------
    field_type
        The Iceberg type.
    expected
        Its DuckDB type.
    """
    assert duckdb_type_of(field_type) == expected


def test_read_fields_keeps_ids_names_and_order() -> None:
    """The map is the read's columns in the schema's order."""
    fields = [
        NestedField(7, "id", LongType(), required=True),
        NestedField(3, "name", StringType(), required=False),
    ]
    assert read_fields("gold.t", fields) == (
        ReadField(7, "id", "BIGINT"),
        ReadField(3, "name", "VARCHAR"),
    )


@pytest.mark.parametrize(
    "field_type",
    [
        TimestampNanoType(),
        TimestamptzNanoType(),
        UnknownType(),
        GeometryType("EPSG:4326"),
        GeographyType(),
    ],
    ids=str,
)
def test_a_type_duckdb_cannot_read_here_refuses_the_table(field_type: IcebergType) -> None:
    """Fail closed with the column and the type, rather than leave the column out.

    Parameters
    ----------
    field_type
        An Iceberg type the map has no DuckDB type for.
    """
    with pytest.raises(UnsupportedTableError) as caught:
        read_fields("gold.t", [NestedField(2, "x", field_type, required=False)])

    assert str(caught.value) == (
        f"'gold.t' has the column 'x' of type {field_type}, which Lakana cannot read yet. "
        "Ask the owner of the table to store the column as another type."
    )


def test_columns_that_differ_only_in_case_are_refused_with_a_next_step() -> None:
    """DuckDB cannot read two such columns under a map; the reader is told which and what to do."""
    fields = [
        NestedField(1, "Region", StringType(), required=False),
        NestedField(2, "region", StringType(), required=False),
    ]

    with pytest.raises(UnsupportedTableError) as caught:
        read_fields("gold.t", fields)

    assert str(caught.value) == (
        "'gold.t' has the columns 'Region' and 'region', which differ only in letter case, and "
        "Lakana compares column names without regard to case. Ask the owner of the table to "
        "rename one of them."
    )


def test_a_struct_with_a_nested_type_duckdb_has_none_for_has_no_type() -> None:
    """One unreadable field makes the whole struct unreadable."""
    nested = StructType(NestedField(2, "t", TimestampNanoType(), required=False))
    assert duckdb_type_of(nested) is None


def test_a_value_whose_names_are_the_same_everywhere_stays_as_it_is() -> None:
    column = StructType(
        NestedField(1, "a", ListType(2, StructType(NestedField(3, "b", LongType()))))
    )
    assert restored(column, '"at"', {1: ("a",), 3: ("b",)}) == '"at"'
    assert restored(MapType(4, LongType(), 5, column), '"at"', {}) == '"at"'


def test_names_that_multiply_with_the_depth_refuse_the_read() -> None:
    """Two names a field double the type with each level; the length is known before it is built."""
    field_type: IcebergType = LongType()
    written = {}
    lengths = []
    for depth in range(60):
        field_type = StructType(NestedField(10 + depth, "a-b", field_type, required=False))
        written[10 + depth] = ("a-b", "a_x2Db")
        lengths.append(field_ids._type_length(field_type, written))
        if depth == 5:
            listed = MapType(1, LongType(), 2, ListType(3, field_type), value_required=False)
            built = duckdb_type_of(listed, written)
            assert field_ids._type_length(listed, written) == len(built or "")
            column = NestedField(1, "c", listed, required=False)
            assert read_fields("gold.t", [column], written)[0].duckdb_type == built
    assert lengths[-1] > 2**60
    column = NestedField(1, "c", field_type, required=False)
    with pytest.raises(UnsupportedTableError, match="too many combinations") as caught:
        read_fields("gold.t", [column], written)
    assert len(str(caught.value)) < 1_000
