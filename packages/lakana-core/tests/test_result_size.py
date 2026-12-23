"""Tests for the decoded size of a result: what the limits on a result count."""

from collections.abc import Callable

import pyarrow as pa
import pytest

from lakana_core import result_size
from lakana_core.result_size import FIELD_BYTES, Weights, decoded_size, schema_too_large

WORDS = pa.array(["red", "green", None, "red"])


@pytest.mark.parametrize(
    "column",
    [
        pa.array([1, None, 3, 4]),
        pa.array([True, None, False, True]),
        WORDS,
        pa.array([[1, 2], None, [], [3]]),
        pa.array([["a"], None, ["b", None], []], pa.large_list(pa.string())),
        pa.array([[1, 2], [3, 4], None, [5, 6]], pa.list_(pa.int32(), 2)),
        pa.array([b"0123456789abcdef"] * 4, pa.uuid()),
    ],
    ids=lambda column: str(column.type),
)
def test_a_column_without_repeated_parts_counts_what_arrow_holds(column: pa.Array) -> None:
    """The limits mean what they always did for ordinary columns, for a slice as well."""
    assert decoded_size(column) == column.nbytes
    assert decoded_size(column.slice(1, 2)) == column.slice(1, 2).nbytes


def _in_list(column: pa.Array) -> pa.Array:
    """Put each value of a column into a list of its own.

    Parameters
    ----------
    column : pyarrow.Array
        The column.

    Returns
    -------
    pyarrow.Array
        The lists.
    """
    return pa.ListArray.from_arrays(pa.array(range(len(column) + 1), pa.int32()), column)


def _in_struct(column: pa.Array) -> pa.Array:
    """Put each value of a column into a struct of one field.

    Parameters
    ----------
    column : pyarrow.Array
        The column.

    Returns
    -------
    pyarrow.Array
        The structs.
    """
    return pa.StructArray.from_arrays([column], names=["word"])


@pytest.mark.parametrize("wrap", [lambda column: column, _in_list, _in_struct])
def test_a_dictionary_column_counts_its_values_in_every_row(
    wrap: Callable[[pa.Array], pa.Array],
) -> None:
    """An ENUM counts about what the same text counts as VARCHAR, nested or not."""
    plain = pa.array(["a longer label", "another label", None] * 100)
    as_text = decoded_size(wrap(plain))
    as_enum = decoded_size(wrap(plain.dictionary_encode()))
    assert abs(as_enum - as_text) <= len(plain)  # the bitmap and the offsets
    part = wrap(plain.dictionary_encode()).slice(3, 6)
    assert abs(decoded_size(part) - decoded_size(wrap(plain).slice(3, 6))) <= 16


def test_field_names_count_once_per_struct_that_is_not_null_and_only_with_weights() -> None:
    rows = pa.array([{"name": 1}, None, {"name": 2}], pa.struct([("name", pa.int64())]))
    assert decoded_size(rows) == rows.nbytes
    assert decoded_size(rows, Weights()) == rows.nbytes + 2 * len("name")
    assert decoded_size(rows, Weights(struct=100)) == rows.nbytes + 2 * (100 + len("name"))
    entries = pa.array([[("k", 1), ("l", 2)]], pa.map_(pa.string(), pa.int64()))
    assert decoded_size(entries) == entries.nbytes
    assert decoded_size(entries, Weights()) == entries.nbytes + 2 * len("keyvalue")


def test_binary_and_nested_text_count_as_often_as_their_weights_say() -> None:
    weights = Weights(binary=2, nested_text=3)
    binary, text = pa.array([b"four"] * 3), pa.array(["four"] * 3)
    assert decoded_size(binary, weights) == 2 * binary.nbytes
    assert decoded_size(text, weights) == text.nbytes
    lists = _in_list(text)
    offsets = lists.nbytes - text.nbytes
    assert decoded_size(lists, weights) == offsets + 3 * text.nbytes
    as_enum = _in_list(text.dictionary_encode())
    assert decoded_size(as_enum, weights) == offsets + 3 * 3 * len("four") + 4 * 3


def test_nulls_without_a_type_count_and_every_nested_value_adds_its_share() -> None:
    assert decoded_size(pa.nulls(5)) == 5
    lists = pa.array([[1, 2], [3]])
    assert decoded_size(lists, Weights(value=10)) == lists.nbytes + 10 * (2 + 3)
    table = pa.table({"a": lists, "b": pa.nulls(2)})
    assert decoded_size(table) == lists.nbytes + 2


def test_the_values_of_a_dictionary_of_numbers_count_too() -> None:
    numbers = pa.array([1, 2, 1, 1]).dictionary_encode()
    assert decoded_size(numbers) >= 4 * 8


LONG = "n" * 1_000


@pytest.mark.parametrize(
    ("kind", "fields"),
    [
        (pa.struct([(LONG, pa.int8())]), 1),
        (pa.list_(pa.struct([(LONG, pa.int8())])), 2),
        (pa.list_(pa.struct([(LONG, pa.int8())]), 3), 2),
        (pa.map_(pa.string(), pa.struct([(LONG, pa.int8())])), 3),
        (pa.sparse_union([pa.field(LONG, pa.int8())]), 1),
        (pa.dictionary(pa.int8(), pa.struct([(LONG, pa.int8())])), 1),
        (pa.opaque(pa.struct([(LONG, pa.int8())]), "t", "v"), 1),
    ],
    ids=["struct", "list", "fixed-size list", "map", "union", "dictionary", "extension"],
)
def test_the_names_inside_a_type_count_towards_the_limit_of_a_schema(
    monkeypatch: pytest.MonkeyPatch, kind: pa.DataType, fields: int
) -> None:
    """Each column and each field inside it counts its name, once, whatever the rows."""
    size = FIELD_BYTES * (1 + fields) + len(LONG)
    ordinary = 100 + (len(str(kind)) if isinstance(kind, pa.BaseExtensionType) else 0)
    monkeypatch.setattr(result_size, "MAX_SCHEMA_BYTES", size + ordinary)  # "c", "item", "int8" …
    assert not schema_too_large(pa.schema([("c", kind)]))
    assert schema_too_large(pa.schema([("c", kind), ("d", pa.int8()), ("e", pa.int8())]))
    monkeypatch.setattr(result_size, "MAX_SCHEMA_BYTES", size - 1)
    assert schema_too_large(pa.schema([("c", kind)]))


@pytest.mark.parametrize(
    "schema",
    [
        pa.schema([pa.field("c", pa.binary(), metadata={"k": LONG})]),
        pa.schema([("c", pa.list_(pa.field("i", pa.binary(), metadata={LONG: "v"})))]),
        pa.schema([("c", pa.int8())], metadata={"k": LONG}),
        pa.schema([("c", pa.opaque(pa.binary(), LONG, "v"))]),
        pa.schema([("c", pa.list_(pa.opaque(pa.binary(), LONG, "v")))]),
        pa.schema([("c", pa.timestamp("us", LONG))]),
    ],
    ids=["field", "nested field", "schema", "extension", "nested extension", "time zone"],
)
def test_metadata_and_the_parameters_of_types_count_towards_the_limit_of_a_schema(
    monkeypatch: pytest.MonkeyPatch, schema: pa.Schema
) -> None:
    monkeypatch.setattr(result_size, "MAX_SCHEMA_BYTES", schema.serialize().size + 1_000)
    assert not schema_too_large(schema)
    monkeypatch.setattr(result_size, "MAX_SCHEMA_BYTES", 2 * FIELD_BYTES + 200)
    assert schema_too_large(schema)


def test_an_ordinary_wide_result_is_far_below_the_limit_of_a_schema() -> None:
    order = pa.struct([(f"an_ordinary_field_{n}", pa.string()) for n in range(10)])
    wide = pa.schema([(f"an_ordinary_column_name_{n}", order) for n in range(2_000)])
    assert not schema_too_large(wide)
    assert len(wide) * 11 * (FIELD_BYTES + 26) < result_size.MAX_SCHEMA_BYTES / 8
