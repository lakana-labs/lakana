"""Read a data file in batches that are small in memory, however well it is compressed.

pyarrow gives batches of a number of rows. How large they are in memory is the file's doing: a text
that repeats is stored once, in the dictionary of its column, and read once for each row. So the
number of rows is worked out for every row group, before its rows are read:

- Every column states how many values it has, elements of lists included. That gives the size of
  numbers and the like, and the text that is stored as it is.
- A text that a dictionary holds may stand in every row, so each counts as the longest one there.
  The dictionary comes first in a column, so reading its first rows is enough to see it.

A caller can set a limit for a whole file: one that takes more is refused before any of its values
is read. That is worked out from what the pages state (`page_headers`), which is what a reader
goes by.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from itertools import pairwise

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq
from pyiceberg.io import FileIO
from pyiceberg.manifest import DataFile

from lakana_core.catalog.footers import field_id_of, fields_inside
from lakana_core.catalog.page_headers import PageReader, Pages, TooManyBytes, UnclearPages
from lakana_core.heap import footer_used

BATCH_BYTES = 8 * 1024 * 1024
"""About how much of a file is in memory at a time; more if it has thousands of columns."""

_BATCH_ROWS = 64 * 1024
"""How many rows a batch has at most."""

_READ_WHOLE = 32 * 1024 * 1024
"""A file up to this size on disk is read with one request, and not again for the dictionaries."""

_READ_AHEAD = 1024 * 1024
"""How much is read at a time to see the dictionaries of a file that is not read whole."""

_BITS = {"BOOLEAN": 1, "INT32": 32, "INT64": 64, "INT96": 64, "FLOAT": 32, "DOUBLE": 64}
"""How much a value takes in memory, by its physical type."""

_ARRAY_BYTES = 2 * 1024
"""About what a column of a batch takes beside its values, however few they are."""

_LEVELS = 4
"""Bytes that a reader needs beside each value inside a list, to put the lists together."""

_DICTIONARIES = {"PLAIN_DICTIONARY", "RLE_DICTIONARY"}


class LargeInMemory(Exception):
    """A file takes more memory than its reader allows."""


def least_bytes(
    footer: pq.FileMetaData, group: int, column: int, pages: Pages | None = None
) -> int:
    """Work out how much memory one column of a row group takes at least.

    Parameters
    ----------
    footer
        The footer.
    group
        The row group.
    column
        The Parquet column.
    pages
        What its pages state; `None` to go by the footer.

    Returns
    -------
    int
        The bytes.
    """
    chunk = footer.row_group(group).column(column)
    pages = pages or _by_footer(chunk)
    if chunk.physical_type == "BYTE_ARRAY":
        return pages.size + 8 * chunk.num_values
    stored = footer.schema.column(column)
    bits = _BITS.get(chunk.physical_type) or 8 * stored.length
    if stored.logical_type.type == "DECIMAL":  # stored in fewer bytes than it takes
        bits = 128
    return max(pages.size, bits * chunk.num_values // 8)


def _by_footer(chunk: pq.ColumnChunkMetaData) -> Pages:
    """Describe the pages of a column chunk by the footer.

    Parameters
    ----------
    chunk
        What the footer states.

    Returns
    -------
    Pages
        The pages, as if they were one.
    """
    size, encodings = chunk.total_uncompressed_size, set(chunk.encodings)
    dictionary = not _DICTIONARIES.isdisjoint(encodings)
    return Pages(size, size, dictionary, "DELTA_BYTE_ARRAY" in encodings)


def _with_rows(footer: pq.FileMetaData) -> list[int]:
    """Find the row groups that have rows. A table without rows is written as one that has none.

    Parameters
    ----------
    footer
        The footer.

    Returns
    -------
    list of int
        Their numbers.
    """
    return [n for n in range(footer.num_row_groups) if footer.row_group(n).num_rows]


def _by_headers(
    data: memoryview,
    footer: pq.FileMetaData,
    leaves: Sequence[int],
    limit: int,
    go_on: Callable[[], None],
) -> dict[int, dict[int, Pages]]:
    """Describe the pages of some columns by their own headers.

    Parameters
    ----------
    data
        The file.
    footer
        Its footer, which says where they are.
    leaves
        The positions of the Parquet columns.
    limit
        How many bytes all rows may take.
    go_on
        As for `read_small_batches`.

    Returns
    -------
    dict
        For each row group that has rows, the pages of each column.

    Raises
    ------
    UnclearPages
        If they are not as an ordinary writer writes them.
    """
    places = []
    for number in (numbers := _with_rows(footer)):
        group = footer.row_group(number)
        for leaf in leaves:
            chunk = group.column(leaf)
            start = chunk.data_page_offset
            if chunk.has_dictionary_page and 0 < chunk.dictionary_page_offset < start:
                start = chunk.dictionary_page_offset
            flat = footer.schema.column(leaf).max_repetition_level == 0
            if flat and chunk.num_values != group.num_rows:
                raise UnclearPages
            places.append((start, chunk.total_compressed_size, chunk.num_values, number, leaf))
    places.sort()
    if any(one[0] + one[1] > other[0] for one, other in pairwise(places)):
        raise UnclearPages
    reader = PageReader(data, limit, go_on)
    found: dict[int, dict[int, Pages]] = {number: {} for number in numbers}
    for start, length, values, number, leaf in places:
        found[number][leaf] = reader.read(start, length, values)
    return found


def read_small_batches(
    file_io: FileIO,
    file: DataFile,
    wanted: Collection[int],
    limit: int | None = None,
    go_on: Callable[[], None] = lambda: None,
    filled: int = 0,
) -> Iterator[pa.RecordBatch]:
    """Read some columns of a data file.

    Parameters
    ----------
    file_io
        Reads the storage.
    file
        The file.
    wanted
        The field ids of the columns. Others are left out, and one the file lacks is not there.
    limit
        How many bytes in memory all rows may take. `None` for a file that this process wrote.
    go_on
        Called every now and then before the first batch; what it raises ends the reading.
    filled
        The bytes that the caller adds to all the rows, for columns that the file lacks. They
        count as if the file had them.

    Yields
    ------
    pa.RecordBatch
        The rows in their order, with the types and names the file gives them; none is empty.

    Raises
    ------
    LargeInMemory
        If the file takes more than `limit`, or more than `_READ_WHOLE` on disk while there is a
        limit. No value was read then.
    UnclearPages
        If there is a limit and the pages do not tell what they take. No value was read then.
    """
    with file_io.new_input(file.file_path).open() as stream:
        source, data = stream, b""
        if file.file_size_in_bytes <= _READ_WHOLE:
            data = stream.read(_READ_WHOLE + 1)
            if len(data) <= _READ_WHOLE:
                source = pa.BufferReader(data)
            elif limit is not None:  # larger than its manifest says
                raise UnclearPages
        elif limit is not None:
            raise LargeInMemory
        with pq.ParquetFile(source, pre_buffer=True) as parquet:
            footer = parquet.metadata
            names, leaves = _columns(parquet.schema_arrow, wanted)
            if limit is None:
                described = {
                    number: {
                        leaf: _by_footer(footer.row_group(number).column(leaf)) for leaf in leaves
                    }
                    for number in _with_rows(footer)
                }
            else:
                try:
                    described = _by_headers(memoryview(data), footer, leaves, limit, go_on)
                except TooManyBytes:
                    raise LargeInMemory from None
            groups = [
                _Group(source, footer, number, pages, filled) for number, pages in described.items()
            ]
            if limit is not None and sum(group.least() for group in groups) > limit:
                raise LargeInMemory
            room = max(BATCH_BYTES, _ARRAY_BYTES * max(len(wanted), len(leaves)))
            steps = []
            for group in groups:
                go_on()
                steps.append((group.number, group.rows_at_a_time(limit, room)))
            for number, step in steps:
                for batch in parquet.iter_batches(step, row_groups=[number], columns=names):
                    if batch.num_rows:
                        yield batch
            footer_used(footer.serialized_size)


def _columns(schema: pa.Schema, wanted: Collection[int]) -> tuple[list[str], list[int]]:
    """Find columns of a file by their field ids.

    Parameters
    ----------
    schema
        The file's schema.
    wanted
        The ids.

    Returns
    -------
    tuple
        Their names, and the positions of their Parquet columns, of which a nested one has several.
    """
    names, leaves, position = [], [], 0
    for field in schema:
        waiting, first = [field], position
        while waiting:
            inside = [one for _, one in fields_inside(waiting.pop().type)]
            waiting += inside
            position += not inside
        if field_id_of(field) in wanted:
            names.append(field.name)
            leaves += range(first, position)
    return names, leaves


class _Group:
    """A row group whose columns are to be read.

    Parameters
    ----------
    source
        The file.
    footer
        Its footer.
    number
        Which row group.
    pages
        What the pages of each Parquet column to read state, by its position.
    filled
        As for `read_small_batches`.
    """

    def __init__(
        self,
        source: pa.NativeFile,
        footer: pq.FileMetaData,
        number: int,
        pages: Mapping[int, Pages],
        filled: int,
    ) -> None:
        self.source, self.footer, self.number, self.pages = source, footer, number, pages
        self.filled = filled * footer.row_group(number).num_rows // footer.num_rows

    def least(self) -> int:
        """Work out how much memory the columns take at least, with those the file lacks.

        Returns
        -------
        int
            The bytes.
        """
        return self.filled + sum(
            least_bytes(self.footer, self.number, leaf, pages) for leaf, pages in self.pages.items()
        )

    def rows_at_a_time(self, limit: int | None, batch: int) -> int:
        """Work out how many rows a batch may have.

        Parameters
        ----------
        limit
            How many bytes the row group may take, for lists: all their elements may be in one
            row.
        batch
            How many bytes a batch may take, a single row aside.

        Returns
        -------
        int
            The number, from 1 to `_BATCH_ROWS`.

        Raises
        ------
        LargeInMemory
            If the row group has lists and takes more.
        """
        row_group = self.footer.row_group(self.number)
        chunks = {leaf: row_group.column(leaf) for leaf in self.pages}
        texts = [leaf for leaf, chunk in chunks.items() if chunk.physical_type == "BYTE_ARRAY"]
        in_lists = [
            leaf for leaf in chunks if self.footer.schema.column(leaf).max_repetition_level > 0
        ]
        rows, size = row_group.num_rows, self.least()
        added = {
            leaf: chunks[leaf].num_values * self.pages[leaf].largest
            for leaf in texts
            if self.pages[leaf].shortened
        }

        def step() -> int:
            whole = size + sum(added.values())
            return min(_BATCH_ROWS, max(1, batch * rows // max(1, whole)))

        repeating = [leaf for leaf in texts if self.pages[leaf].dictionary]
        if repeating:
            longest = self._longest_repeated(repeating, step())
            for leaf, length in zip(repeating, longest, strict=True):
                added[leaf] = max(added.get(leaf, 0), chunks[leaf].num_values * length)
        if limit is not None and in_lists:
            room = limit - size - _LEVELS * sum(chunks[leaf].num_values for leaf in in_lists)
            long = [leaf for leaf in in_lists if leaf in added]
            if room >= 0 and sum(added[leaf] for leaf in long) > room:
                for leaf in long:
                    if not self.pages[leaf].shortened:
                        added[leaf] = self._text_bytes(leaf)
            if sum(added[leaf] for leaf in long) > room:
                raise LargeInMemory
        return step()

    def _encoded(self, leaves: Sequence[int], rows: int) -> Iterator[pa.RecordBatch]:
        """Read columns without writing out the texts of their dictionaries.

        Parameters
        ----------
        leaves
            The columns, each with a dictionary.
        rows
            How many rows at a time.

        Yields
        ------
        pa.RecordBatch
            The rows.
        """
        paths = [self.footer.schema.column(leaf).path for leaf in leaves]
        # Not closed: that would close the source as well.
        parquet = pq.ParquetFile(
            self.source, metadata=self.footer, read_dictionary=paths, buffer_size=_READ_AHEAD
        )
        yield from parquet.iter_batches(
            rows, row_groups=[self.number], columns=paths, use_threads=False
        )

    def _longest_repeated(self, leaves: Sequence[int], rows: int) -> list[int]:
        """Find the longest text in the dictionary of each of some columns.

        Parameters
        ----------
        leaves
            The columns, each with a dictionary.
        rows
            How many rows are small in memory while their texts are not written out.

        Returns
        -------
        list of int
            The bytes of each; 0 for a column of NULL only.
        """
        longest = dict.fromkeys(leaves, 0)
        # The first row shows the dictionary, unless the column begins with NULL or an empty list.
        for step in (1, rows):
            waiting = [leaf for leaf in leaves if not longest[leaf]]
            if not waiting:
                break
            for batch in self._encoded(waiting, step):
                found = [one for column in batch.columns for one in _dictionaries(column)]
                lengths = [
                    pc.call_function("max", [pc.call_function("binary_length", [one.dictionary])])
                    for one in found
                ]
                sizes = [length.as_py() or 0 for length in lengths]
                if len(sizes) != len(waiting):  # paths that read alike select one column more
                    sizes = [max(sizes, default=0)] * len(waiting)
                for leaf, length in zip(waiting, sizes, strict=True):
                    longest[leaf] = max(longest[leaf], length)
                if step == 1 or all(longest.values()):
                    break
        return [longest[leaf] for leaf in leaves]

    def _text_bytes(self, leaf: int) -> int:
        """Add up the texts of a column, without writing them out.

        Parameters
        ----------
        leaf
            The column, with a dictionary.

        Returns
        -------
        int
            The bytes. With paths that read alike it is those of several columns.
        """
        total = 0
        for batch in self._encoded([leaf], _BATCH_ROWS):
            for one in (one for column in batch.columns for one in _dictionaries(column)):
                lengths = pc.call_function("binary_length", [one.dictionary])
                each = pc.call_function("take", [lengths, one.indices])
                total += pc.call_function("sum", [each]).as_py() or 0
        return total


def _dictionaries(array: pa.Array) -> Iterator[pa.DictionaryArray]:
    """Find the dictionaries inside a column.

    Parameters
    ----------
    array
        The column.

    Yields
    ------
    pa.DictionaryArray
        Each, in the order of the Parquet columns.
    """
    if isinstance(array, pa.DictionaryArray):
        yield array
    elif isinstance(array, pa.StructArray):
        for number in range(array.type.num_fields):
            yield from _dictionaries(array.field(number))
    elif isinstance(array, pa.MapArray):
        yield from _dictionaries(array.keys)
        yield from _dictionaries(array.items)
    elif pa.types.is_nested(array.type):
        yield from _dictionaries(array.values)
