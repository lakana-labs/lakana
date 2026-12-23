"""Only the Arrow streams Lakana itself writes are read, and a stream is refused by its headers.

Needs the dependency group `models` (docs/agent/testing.md, "Forecasting models").
"""

from __future__ import annotations

import datetime
import io
import json
import struct
import zipfile
from decimal import Decimal
from typing import Any

import pytest
from scripts.test_support.model_libraries import needs

import lakana._model_parts
from lakana._model_arrow import FLAT, _field, _table, check_stream
from lakana._model_parts import _to_arrow, read_parts

np = needs("numpy")
pd = needs("pandas")
pa = needs("pyarrow")


def _stream(*columns: Any, **options: Any) -> bytes:  # ruff: ignore[any-type]
    """Write columns as an Arrow stream.

    Parameters
    ----------
    *columns
        The Arrow arrays.
    **options
        Of `pyarrow.ipc.IpcWriteOptions`.

    Returns
    -------
    bytes
        The stream.
    """
    table = pa.table(list(columns), names=[str(number) for number in range(len(columns))])
    return _written([table], **options)


def _written(tables: list[Any], **options: Any) -> bytes:  # ruff: ignore[any-type]
    """Write tables one after the other as an Arrow stream.

    Parameters
    ----------
    tables
        The tables, all of one schema.
    **options
        Of `pyarrow.ipc.IpcWriteOptions`.

    Returns
    -------
    bytes
        The stream.
    """
    stream = io.BytesIO()
    options = pa.ipc.IpcWriteOptions(**options)
    with pa.ipc.new_stream(stream, tables[0].schema, options=options) as writer:
        for table in tables:
            writer.write_table(table)
    return stream.getvalue()


def test_the_types_read_are_the_ones_pandas_data_is_written_as() -> None:
    """A type that no pandas data gives would only ever come from a crafted file."""
    numbers = "bool int8 int16 int32 int64 uint8 uint16 uint32 uint64 float16 float32 float64"
    columns = {
        **{name: np.zeros(2, dtype=name) for name in numbers.split()},
        "none": [None, None],
        "text": ["a", None],
        "short-text": pd.Series(["a", "b"], dtype=pd.ArrowDtype(pa.string())),
        "arrow-text": pd.Series(["a", "b"], dtype="string[pyarrow]"),
        "bytes": [b"a", b"b"],
        "decimal": [Decimal("1.5"), None],
        "long-decimal": [Decimal(10**45), None],
        "date": [datetime.date(2024, 1, 1), None],
        "time": [datetime.time(1), None],
        "moment": pd.to_datetime(["2024", None], utc=True),
        "duration": pd.to_timedelta([1, 2]),
        "category": pd.Categorical(["a", None]),
        "period": pd.period_range("2024", periods=2, freq="M"),
        "interval": pd.interval_range(0, 2),
        "arrays": [np.ones(2), np.ones(1)],
        "dicts": [{"a": 1, "b": {"c": np.ones(1)}}] * 2,
    }
    data = _to_arrow(pd.DataFrame(columns))
    assert check_stream(data) > 2 * len(columns)
    with pa.ipc.open_stream(data) as reader:
        found = {kind.id for kind in reader.schema.types}
    flat = {getattr(pa.lib, f"Type_{name}") for name in FLAT}
    assert found - flat == {
        pa.lib.Type_DICTIONARY,
        pa.lib.Type_LIST,
        pa.lib.Type_STRUCT,
        pa.uuid().id,
    }
    assert flat <= found


@pytest.mark.parametrize("value", [pd.Series([], dtype=float), pd.DataFrame(index=range(3))])
def test_a_table_without_rows_or_columns_is_read(value: Any) -> None:  # ruff: ignore[any-type]
    assert check_stream(_to_arrow(value)) == 0


class _Unregistered(pa.ExtensionType):
    """An extension type that no reader knows."""

    def __init__(self) -> None:
        super().__init__(pa.int64(), "lakana.unknown")

    def __arrow_ext_serialize__(self) -> bytes:
        """Give the type's settings.

        Returns
        -------
        bytes
            None.
        """
        return b""


UUID = pa.array([bytes(16)], type=pa.uuid())


@pytest.mark.parametrize(
    "column",
    [
        pa.RunEndEncodedArray.from_arrays(pa.array([3], pa.int32()), pa.array(["a"])),
        pa.ListViewArray.from_arrays([0], [1], pa.array([1])),
        pa.array([[1, 2]], pa.list_(pa.int64(), 2)),
        pa.array([[[1, 2]]], pa.list_(pa.list_(pa.int64(), 2))),
        pa.array([[1]], pa.large_list(pa.int64())),
        pa.array([[("a", 1)]], pa.map_(pa.string(), pa.int64())),
        pa.array(["a"], pa.string_view()),
        pa.array([b"ab"], pa.binary(2)),
        UUID,
        pa.StructArray.from_arrays([UUID], ["a"]),
        pa.DictionaryArray.from_arrays(pa.array([0]), UUID),
        pa.DictionaryArray.from_arrays(pa.array([0]), pa.array([[1]])),
        pa.ExtensionArray.from_storage(_Unregistered(), pa.array([1])),
    ],
    ids=lambda column: str(column.type)[:30],
)
def test_a_type_pandas_data_never_has_is_refused(column: Any) -> None:  # ruff: ignore[any-type]
    with pytest.raises(ValueError, match=r"a column of the type|other metadata|^Invalid storage"):
        check_stream(_stream(column))


def test_a_stream_is_checked_before_its_data_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    file = io.BytesIO()
    header = {"kind": "series", "name": None, "freq": None, "columns": None}
    with zipfile.ZipFile(file, "w") as archive:
        archive.writestr("lakana/parts.json", json.dumps({"version": 1, "parts": [header]}))
        archive.writestr("lakana/0.arrow", _stream(UUID))
    read: list[object] = []
    monkeypatch.setattr(pa.ipc, "open_stream", read.append)
    with zipfile.ZipFile(file) as archive, pytest.raises(ValueError, match="a column of the type"):
        read_parts(archive)
    assert read == []


def _patched(data: bytes, old: tuple[int, ...], new: tuple[int, ...]) -> bytes:
    """Change one run of numbers in a stream's headers.

    Parameters
    ----------
    data
        The stream.
    old
        The numbers, of eight bytes each; they are there once.
    new
        What stands there then.

    Returns
    -------
    bytes
        The changed stream.
    """
    wanted = struct.pack(f"<{len(old)}q", *old)
    assert data.count(wanted) == 1
    return data.replace(wanted, struct.pack(f"<{len(new)}q", *new))


def _message(data: bytes, number: int) -> tuple[int, bytes, int]:
    """Find a message of a stream.

    Parameters
    ----------
    data
        The stream.
    number
        The message's number, from 0.

    Returns
    -------
    tuple
        Where its header starts, the header, and where the message's table starts in it.
    """
    reader = pa.ipc.MessageReader.open_stream(data)
    header = [reader.read_next_message() for _ in range(number + 1)][number].metadata.to_pybytes()
    return data.index(header), header, struct.unpack_from("<I", header, 0)[0]


def _crafted(kind: str) -> bytes:
    """Make a stream of allowed types in a layout that Lakana does not write.

    Parameters
    ----------
    kind
        The layout.

    Returns
    -------
    bytes
        The stream.

    Raises
    ------
    AssertionError
        For another layout.
    """
    numbers = pa.array(np.zeros(100))
    texts = pa.array(["a", "b"]).dictionary_encode()
    if kind == "compressed":
        return _stream(numbers, compression="zstd")
    if kind == "compressed-dictionary":
        return _stream(pa.array(["a" * 5_000]).dictionary_encode(), compression="zstd")
    if kind == "two-batches":
        return _written([pa.table({"a": numbers})] * 2)
    if kind == "dictionary-in-pieces":
        more = pa.array(["a", "b", "c"]).dictionary_encode()
        tables = [pa.table({"a": texts}), pa.table({"a": more})]
        return _written(tables, emit_dictionary_deltas=True)
    if kind == "one-dictionary-for-two":
        data = bytearray(_stream(texts, pa.array(["c", "d"]).dictionary_encode()))
        start, header, message = _message(bytes(data), 2)
        struct.pack_into("<q", data, start + _field(header, _table(header, message, 2), 0), 0)
        return bytes(data)
    if kind == "older-dictionary":
        data = bytearray(_stream(texts))
        start, header, message = _message(bytes(data), 1)
        struct.pack_into("<h", data, start + _field(header, message, 0), 3)
        return bytes(data)
    if kind == "schema-setting":  # the order of the bytes, which a schema leaves out
        data = bytearray(_stream(numbers))
        start, header, message = _message(bytes(data), 0)
        schema = _table(header, message, 2)
        fields = schema - struct.unpack_from("<i", header, schema)[0]
        struct.pack_into("<H", data, start + fields + 4, 4)
        return bytes(data)
    if kind == "older-version":
        return _stream(numbers, metadata_version=pa.ipc.MetadataVersion.V4)
    if kind == "message-metadata":
        stream = io.BytesIO()
        batch = pa.record_batch([numbers], names=["0"])
        with pa.ipc.new_stream(stream, batch.schema) as writer:
            writer.write_batch(batch, custom_metadata={"a": "b"})
        return stream.getvalue()
    if kind == "field-metadata":
        inside = pa.field("a", pa.float64(), metadata={"a": "b"})
        return _stream(pa.StructArray.from_arrays([numbers], fields=[inside]))
    two = _stream(numbers, numbers)  # each column has no data for missing values, then its own
    places = (0, 0, 0, 800, 800, 0, 800, 800)
    if kind == "shared-data":
        return _patched(two, places, (*places[:6], 0, 800))
    if kind == "outside-data":
        return _patched(two, places, (*places[:7], 1 << 40))
    if kind == "column-lengths":
        return _patched(two, (100, 0, 100, 0), (100, 0, -1, 0))
    raise AssertionError(kind)


@pytest.mark.parametrize(
    ("kind", "said"),
    [
        ("compressed", "other settings"),
        ("compressed-dictionary", "other settings"),
        ("two-batches", "another order of its parts"),
        ("dictionary-in-pieces", "another order of its parts"),
        ("one-dictionary-for-two", "two dictionaries of one number"),
        ("older-version", "another version"),
        ("older-dictionary", "another version"),
        ("message-metadata", "other settings"),
        ("schema-setting", "other settings"),
        ("field-metadata", "other metadata"),
        ("shared-data", "columns that share data"),
        ("outside-data", "columns outside its data"),
        ("column-lengths", "columns of a negative length"),
    ],
)
def test_a_layout_lakana_never_writes_is_refused(kind: str, said: str) -> None:
    with pytest.raises(ValueError, match=f"Arrow data with {said}, which"):
        check_stream(_crafted(kind))


@pytest.mark.parametrize("index", [["0", "0"], [{"kind": "range"}] * 2, ["0", {"kind": "range"}]])
def test_an_index_of_more_levels_than_columns_is_refused(index: list[object]) -> None:
    table = pa.table({"0": [1]}).replace_schema_metadata(
        {"pandas": json.dumps({"index_columns": index})}
    )
    with pytest.raises(ValueError, match="another index"):
        check_stream(_written([table]))


@pytest.mark.parametrize("nested", [False, True])
def test_columns_of_different_lengths_are_refused(nested: bool) -> None:
    numbers = pa.array(np.zeros(100))
    column = pa.StructArray.from_arrays([numbers], ["a"]) if nested else numbers
    wrong = _patched(
        _stream(numbers, column),
        (100, 0) * (3 if nested else 2),
        (100, 0) * (2 if nested else 1) + (90, 0),
    )
    header = {"kind": "frame", "name": None, "freq": None, "columns": None}
    with pytest.raises((ValueError, OSError), match="length"):
        lakana._model_parts._from_arrow(wrong, header)


def test_a_position_outside_a_column_is_refused() -> None:
    """The headers cannot show it; the data is checked before pandas gets it."""
    data = _stream(pa.array(["abcdefgh", "ijkl"]))
    offsets = np.array([0, 8, 12], dtype=np.int32).tobytes()
    assert data.count(offsets) == 1
    wrong = data.replace(offsets, np.array([0, 8, 1 << 30], dtype=np.int32).tobytes())
    header = {"kind": "series", "name": None, "freq": None, "columns": None}
    with pytest.raises(ValueError, match="offset"):
        lakana._model_parts._from_arrow(wrong, header)


def test_values_that_would_fill_the_memory_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lakana._model_parts, "MAX_UNPACKED", 1024**2)
    header = {"kind": "series", "name": None, "freq": None, "columns": None}
    with pytest.raises(ValueError, match="more than 1 MiB"):
        lakana._model_parts._from_arrow(_stream(pa.array(np.zeros(200_000, dtype=bool))), header)
