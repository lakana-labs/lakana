"""Reading a data file in batches that stay small in memory."""

from __future__ import annotations

import io
import random
from collections.abc import Iterator, Mapping
from decimal import Decimal
from pathlib import Path
from unittest import mock

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from pyiceberg.io.pyarrow import PyArrowFileIO
from pyiceberg.manifest import DataFile, DataFileContent, FileFormat
from pyiceberg.typedef import Record

from lakana_core.catalog import page_headers, small_batches
from lakana_core.catalog.page_headers import PageReader, Pages, TooManyBytes, UnclearPages
from lakana_core.catalog.small_batches import LargeInMemory, read_small_batches

_LONG = "b" * 5_000
_ROWS = 400
_LIMIT = 200_000
_ENTRY = pa.struct([("x", pa.string())])


def _written(path: Path, table: pa.Table, **options: object) -> DataFile:
    fields = [
        field.with_metadata({"PARQUET:field_id": str(number)})
        for number, field in enumerate(table.schema, 1)
    ]
    pq.write_table(table.cast(pa.schema(fields)), path, **options)
    return DataFile.from_args(
        content=DataFileContent.DATA,
        file_path=f"file://{path}",
        file_format=FileFormat.PARQUET,
        partition=Record(),
        record_count=table.num_rows,
        file_size_in_bytes=path.stat().st_size,
    )


def _read(file: DataFile, *wanted: int) -> list[pa.RecordBatch]:
    with mock.patch.object(small_batches, "BATCH_BYTES", _LIMIT):
        return list(read_small_batches(PyArrowFileIO(), file, wanted))


@pytest.mark.parametrize(
    "values",
    [
        pa.array([_LONG] * _ROWS),
        pa.array([_LONG.encode()] * _ROWS, pa.large_binary()),
        pa.array([None] * (_ROWS // 2) + [_LONG] * (_ROWS // 2)),
        pa.array(["a"] * (_ROWS // 2) + [_LONG] * (_ROWS // 2)),
        pa.array([[_LONG, None]] * _ROWS, pa.list_(pa.string())),
        pa.array([[]] * (_ROWS // 2) + [[_LONG]] * (_ROWS // 2), pa.list_(pa.string())),
        pa.array([{"x": _LONG}] * _ROWS, _ENTRY),
        pa.array([[{"x": _LONG}]] * _ROWS, pa.list_(_ENTRY)),
        pa.array([[("k", _LONG)]] * _ROWS, pa.map_(pa.string(), pa.string())),
    ],
    ids=[
        "text",
        "bytes",
        "null first",
        "short first",
        "list",
        "empty first",
        "struct",
        "in list",
        "map",
    ],
)
def test_a_repeated_long_text_is_read_a_few_rows_at_a_time(
    tmp_path: Path, values: pa.Array
) -> None:
    table = pa.table({"id": range(_ROWS), "v": values, "n": pa.nulls(_ROWS, pa.string())})
    file = _written(tmp_path / "a.parquet", table)
    assert file.file_size_in_bytes < _LIMIT < table.nbytes / 4
    batches = _read(file, 1, 2, 3)
    assert max(batch.nbytes for batch in batches) <= _LIMIT
    read = pa.Table.from_batches(batches)
    assert read.to_pylist() == table.to_pylist()


@pytest.mark.parametrize("encoding", ["DELTA_BYTE_ARRAY", "DELTA_LENGTH_BYTE_ARRAY", "PLAIN"])
def test_a_text_without_a_dictionary_is_read_a_few_rows_at_a_time(
    tmp_path: Path, encoding: str
) -> None:
    table = pa.table({"v": [f"{_LONG}{number}" for number in range(_ROWS)]})
    file = _written(
        tmp_path / "a.parquet", table, use_dictionary=False, column_encoding={"v": encoding}
    )
    batches = _read(file, 1)
    assert max(batch.nbytes for batch in batches) <= _LIMIT
    assert pa.Table.from_batches(batches).to_pylist() == table.to_pylist()


def test_decimals_count_as_large_as_they_are_in_memory(tmp_path: Path) -> None:
    numbers = pa.array([Decimal(1)] * 50_000, pa.decimal128(5, 2))
    whole = pa.table({"v": numbers})
    found = _read(_written(tmp_path / "a.parquet", whole, **{"store_decimal_as_integer": True}), 1)
    assert pa.Table.from_batches(found).num_rows == 50_000
    assert max(batch.nbytes for batch in found) < 1.1 * _LIMIT


def test_a_batch_of_many_columns_is_larger(tmp_path: Path) -> None:
    """Each column of a batch costs something beside its values."""
    file = _written(tmp_path / "a.parquet", pa.table({"v": range(1_000)}))
    with mock.patch.object(small_batches, "BATCH_BYTES", 800):
        one, four = (len(list(_few(file, columns))) for columns in (1, 4))
    assert one > four > 0


def _few(file: DataFile, columns: int) -> Iterator[pa.RecordBatch]:
    return read_small_batches(PyArrowFileIO(), file, range(1, 1 + columns))


def test_each_row_group_is_read_in_its_own_steps(tmp_path: Path) -> None:
    table = pa.table({"v": ["a"] * _ROWS + [_LONG] * _ROWS})
    file = _written(tmp_path / "a.parquet", table, row_group_size=_ROWS)
    first, *others = _read(file, 1)
    assert first.num_rows == _ROWS and len(others) > 1


def test_a_column_that_is_not_wanted_neither_counts_nor_is_read(tmp_path: Path) -> None:
    table = pa.table({"s": pa.array([{"x": _LONG}] * _ROWS, _ENTRY), "id": range(_ROWS)})
    (batch,) = _read(_written(tmp_path / "a.parquet", table), 2, 7)
    assert batch.schema.names == ["id"] and batch.column(0).to_pylist() == list(range(_ROWS))


def test_a_large_file_is_not_read_whole(tmp_path: Path) -> None:
    table = pa.table({"v": [_LONG, None] * _ROWS})
    file = _written(tmp_path / "a.parquet", table)
    with mock.patch.object(small_batches, "_READ_WHOLE", 10):
        batches = _read(file, 1)
    assert max(batch.nbytes for batch in batches) <= _LIMIT
    assert pa.Table.from_batches(batches).to_pylist() == table.to_pylist()


def test_a_file_without_rows_gives_no_batch(tmp_path: Path) -> None:
    file = _written(tmp_path / "a.parquet", pa.table({"v": pa.array([], pa.string())}))
    assert _read(file, 1) == _limited(file) == []


# Files that would not be small in memory whatever the number of rows.


def _limited(file: DataFile, limit: int = _LIMIT) -> list[pa.RecordBatch]:
    with mock.patch.object(small_batches, "BATCH_BYTES", _LIMIT // 10):
        return list(read_small_batches(PyArrowFileIO(), file, range(1, 9), limit))


def _number(value: int, size: int) -> bytes:
    """Write a number as Thrift does, but `size` bytes long.

    Parameters
    ----------
    value
        The number.
    size
        How many bytes to take.

    Returns
    -------
    bytes
        The number.
    """
    left, found = value << 1, bytearray()
    for last in range(size - 1, -1, -1):
        found.append(left & 0x7F | (0x80 if last else 0))
        left >>= 7
    assert not left
    return bytes(found)


def _restate(path: Path, numbers: Mapping[int, int]) -> None:
    """Replace numbers of a file's footer by others where they stand."""
    data = bytearray(path.read_bytes())
    footer = len(data) - 8 - int.from_bytes(data[-8:-4], "little")
    for number, other in numbers.items():
        size = -(-(number << 1).bit_length() // 7)
        assert data.count(_number(number, size), footer)
        data[footer:] = data[footer:].replace(_number(number, size), _number(other, size))
    path.write_bytes(data)


_OPTIONS = {"use_dictionary": False, "write_statistics": False, "compression": "zstd"}


@pytest.mark.parametrize("version", ["1.0", "2.0"])
@pytest.mark.parametrize("honest", [True, False])
def test_several_wide_columns_together_are_refused_before_a_value_is_read(
    tmp_path: Path, honest: bool, version: str
) -> None:
    columns = {f"v{number}": [_LONG] * 10 for number in range(6)}
    path = tmp_path / "a.parquet"
    file = _written(path, pa.table(columns), data_page_version=version, **_OPTIONS)
    if not honest:
        group = pq.ParquetFile(path).metadata.row_group(0)
        _restate(path, {group.total_byte_size: 1, group.column(0).total_uncompressed_size: 1})
        assert pq.ParquetFile(path).metadata.row_group(0).column(5).total_uncompressed_size == 1
    with (
        mock.patch.object(pq.ParquetFile, "iter_batches", side_effect=AssertionError),
        pytest.raises(LargeInMemory),
    ):
        _limited(file)
    assert len(_limited(file, 2 * _LIMIT)) > 1


@pytest.mark.parametrize("encoding", ["DELTA_BYTE_ARRAY", "PLAIN"])
def test_one_long_value_counts_as_long_as_it_may_be(tmp_path: Path, encoding: str) -> None:
    """Values that share their beginning are written once, however long they are."""
    options = {**_OPTIONS, "column_encoding": {"v": encoding}}
    file = _written(tmp_path / "a.parquet", pa.table({"v": ["c" * 1_500_000] * 6}), **options)
    with mock.patch.object(small_batches, "BATCH_BYTES", 3_100_000):
        batches = list(read_small_batches(PyArrowFileIO(), file, [1], 20_000_000))
    assert sum(batch.num_rows for batch in batches) == 6
    assert max(batch.num_rows for batch in batches) <= 2


@pytest.mark.parametrize("kind", [pa.string(), pa.int64()], ids=["texts", "numbers"])
def test_a_single_row_with_many_elements_counts(tmp_path: Path, kind: pa.DataType) -> None:
    one = _LONG if pa.types.is_string(kind) else 7
    many = 50 * (1 if pa.types.is_string(kind) else 1_000)
    table = pa.table({"v": pa.array([[one] * many, [one]], pa.list_(kind))})
    file = _written(tmp_path / "a.parquet", table, compression="zstd")
    assert file.file_size_in_bytes < _LIMIT / 20
    with pytest.raises(LargeInMemory):
        _limited(file)


def test_lists_of_short_texts_with_one_long_among_them_are_read(tmp_path: Path) -> None:
    table = pa.table({"v": pa.array([["a", "b"]] * _ROWS + [[_LONG]], pa.list_(pa.string()))})
    file = _written(tmp_path / "a.parquet", table)
    assert pa.Table.from_batches(_limited(file)).to_pylist() == table.to_pylist()


def test_a_file_that_is_longer_than_its_manifest_says_is_refused(tmp_path: Path) -> None:
    file = _written(tmp_path / "a.parquet", pa.table({"v": range(_ROWS)}))
    shorter = mock.Mock(file_path=file.file_path, file_size_in_bytes=10)
    with mock.patch.object(small_batches, "_READ_WHOLE", 20), pytest.raises(UnclearPages):
        _limited(shorter)


def test_columns_of_true_and_false_take_little(tmp_path: Path) -> None:
    table = pa.table({f"v{number}": [True, False] * 20_000 for number in range(8)})
    file = _written(tmp_path / "a.parquet", table)
    assert pa.Table.from_batches(_limited(file, 2 * table.nbytes)).equals(table)


@pytest.mark.parametrize("stated", ["shorter", "longer", "fewer", "twice"])
def test_a_file_whose_footer_does_not_fit_its_pages_is_refused(tmp_path: Path, stated: str) -> None:
    path = tmp_path / "a.parquet"
    numbers = {"a": range(1_000), "b": range(1_000, 2_000)}
    file = _written(path, pa.table(numbers), compression="none", **{"use_dictionary": False})
    one, two = (pq.ParquetFile(path).metadata.row_group(0).column(n) for n in (0, 1))
    size = one.total_compressed_size
    change = {
        "shorter": {size: size - 50},
        "longer": {size: size + 50},
        "fewer": {1_000: 999},
        "twice": {two.data_page_offset: one.data_page_offset},
    }
    assert len(_limited(file)) >= 1
    _restate(path, change[stated])
    with pytest.raises(UnclearPages):
        _limited(file)


# The headers of pages, written by hand.


def _field(step: int, value: int | bytes, kind: int = 5) -> bytes:
    """Write a field of a structure.

    Parameters
    ----------
    step
        How far its number is from that of the field before it.
    value
        A number, or what is written already.
    kind
        The kind of the field.

    Returns
    -------
    bytes
        The field.
    """
    if isinstance(value, int):
        value = _number(value, max(1, -(-(value << 1).bit_length() // 7)))
    return bytes([step << 4 | kind]) + value


def _page(
    *,
    kind: int = 0,
    size: int = 10,
    stored: int = 0,
    values: int = 1,
    encoding: int = 0,
    more: bytes = b"",
) -> bytes:
    """Write a page, with its header in front.

    Parameters
    ----------
    kind
        The type of the page.
    size
        Its bytes, as stated.
    stored
        Its bytes in the file.
    values
        How many values it states.
    encoding
        Their encoding.
    more
        Further fields of the page's own description.

    Returns
    -------
    bytes
        The page.
    """
    own = _field(1, values) + _field(1, encoding) + more + b"\0"
    head = _field(1, kind) + _field(1, size) + _field(1, stored)
    return head + _field({0: 2, 2: 4, 3: 5}[kind], own, 12) + b"\0" + bytes(stored)


_LARGE = 1 << 32


@pytest.mark.parametrize(
    "pages",
    [
        _page(kind=0) + _page(kind=2),
        _page() + _page(),
        _page(values=2),
        _page(values=0),
        _page(encoding=_LARGE + 7),
        _page(encoding=4),
        _page(size=_LARGE + 5),
        _field(1, _LARGE) + _page()[2:],
        _page(more=_field(0, 1 << 1) + _field(1, 5)),
        _page(more=_field(15, 5)),
        _page(more=_field(3, b"\x15\x02" * 50_000 + b"\0", 12)),
        _page(more=_field(3, _field(1, b"\xff\xff\x03", 8), 12)),
        _page()[:-1],
        _page() + b"\0",
        _page(values=1, stored=9)[:-1],
        b"\0",
    ],
    ids=[
        "dictionary last",
        "more values",
        "other count",
        "no value",
        "long encoding",
        "unknown encoding",
        "long size",
        "long kind",
        "field out of order",
        "unknown field",
        "field of another kind",
        "text past the end",
        "cut off",
        "something after it",
        "page past the end",
        "nothing",
    ],
)
def test_pages_that_no_ordinary_writer_writes_are_refused(pages: bytes) -> None:
    data = memoryview(pages + bytes(200))
    with pytest.raises(UnclearPages):
        PageReader(data, 1_000, lambda: None).read(0, len(pages), 1)


def test_what_pages_state_is_added_up() -> None:
    data = (
        _page(kind=2, size=300)
        + _page(size=20, stored=40, values=4)
        + _page(kind=3, size=50, values=3, encoding=0).replace(
            _field(1, 0) + b"\0", _field(3, 7) + b"\0"
        )
    )
    pages = PageReader(memoryview(data), 390, lambda: None).read(0, len(data), 7)
    assert pages == Pages(size=390, largest=300, dictionary=True, shortened=True)
    with pytest.raises(TooManyBytes):
        PageReader(memoryview(data), 389, lambda: None).read(0, len(data), 7)


def test_reading_many_pages_can_be_stopped_and_has_an_end() -> None:
    data = memoryview(_page(size=0) * (page_headers.FILE_PAGES + 1))
    asked = []
    with pytest.raises(UnclearPages):
        PageReader(data, 1_000, lambda: asked.append(1)).read(0, len(data), len(data))
    assert len(asked) > 20
    with pytest.raises(InterruptedError):
        PageReader(data, 1_000, mock.Mock(side_effect=[None, InterruptedError])).read(
            0, len(data), 1
        )


@pytest.mark.parametrize("version", ["1.0", "2.0"])
@pytest.mark.parametrize("codec", ["none", "snappy", "gzip", "zstd"])
def test_pages_never_state_less_than_what_is_read_from_them(version: str, codec: str) -> None:
    """Also when bytes of the first page's header are changed (fixed seed)."""
    options = {"compression": codec, "data_page_version": version, "use_dictionary": False}
    written = io.BytesIO()
    pq.write_table(pa.table({"v": ["d" * n for n in range(80)]}), written, **options)
    whole = written.getvalue()
    footer = pq.ParquetFile(io.BytesIO(whole)).metadata
    chosen, read = random.Random(5), 0
    for _ in range(150):
        data = bytearray(whole)
        data[footer.row_group(0).column(0).data_page_offset + chosen.randrange(30)] = (
            chosen.randrange(256)
        )
        try:
            (values,) = pq.ParquetFile(io.BytesIO(data)).read(use_threads=False).columns
            ((pages,),) = (
                one.values()
                for one in small_batches._by_headers(
                    memoryview(data), footer, [0], _LIMIT, lambda: None
                ).values()
            )
        except (OSError, pa.ArrowException, UnclearPages):
            continue
        read += 1
        assert pages.size + 8 * len(values) >= values.nbytes
    assert read
