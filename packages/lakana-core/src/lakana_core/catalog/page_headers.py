"""Read what the pages of a Parquet column state about themselves.

A reader goes by the header in front of each page: it makes room for the size stated there, and
gives an error if the page does not have it. So the headers tell how large a column becomes in
memory before it is read. pyarrow does not show them.

A header is a Thrift structure in the compact protocol. Only what ordinary writers write is
accepted here: the fields of the format, in their order, and pages that fill their column and hold
as many values as the footer says. Anything else is refused, never interpreted. That includes a
field that a later version of the format adds, until it is added to `_HEADER`.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass

HEADER_BYTES = 64 * 1024
"""How long a header may be. The smallest and the largest value of the page are in it."""

FILE_PAGES = 50_000
"""How many pages of a file are looked at."""

_ASK_EVERY = 1_000
"""After how many pages `go_on` is asked."""

_TRUE, _FALSE, _INT32, _INT64, _BINARY, _STRUCTURE = 1, 2, 5, 6, 8, 12

_Shape = Mapping[int, "int | _Shape"]
"""The fields of a structure: the number of each to its kind, or to its own shape."""

_STATISTICS: _Shape = {
    1: _BINARY,
    2: _BINARY,
    3: _INT64,
    4: _INT64,
    5: _BINARY,
    6: _BINARY,
    7: _TRUE,
    8: _TRUE,
}
_HEADER: _Shape = {
    1: _INT32,
    2: _INT32,
    3: _INT32,
    4: _INT32,
    5: {1: _INT32, 2: _INT32, 3: _INT32, 4: _INT32, 5: _STATISTICS},
    7: {1: _INT32, 2: _INT32, 3: _TRUE},
    8: {**dict.fromkeys(range(1, 7), _INT32), 7: _TRUE, 8: _STATISTICS},
}
_TYPE, _SIZE, _STORED = 1, 2, 3
_DICTIONARY = 2
_OWN = {0: 5, _DICTIONARY: 7, 3: 8}
"""Type of a page to the field that describes that type."""

_ENCODING = {5: 2, 8: 4}
"""Where the encoding of a data page is in that field."""

_ENCODINGS = {0, 2, 3, 5, 6, 7, 8, 9}
_DELTA_BYTE_ARRAY = 7


class UnclearPages(Exception):
    """The pages of a column are not as an ordinary writer writes them."""


class TooManyBytes(Exception):
    """The pages take more than the caller has room for."""


@dataclass(frozen=True)
class Pages:
    """What the pages of a column chunk state.

    Parameters
    ----------
    size
        The bytes of all of them, not compressed.
    largest
        The bytes of the largest.
    dictionary
        Whether there is a dictionary.
    shortened
        Whether a value may leave out what it has in common with the one before it
        (`DELTA_BYTE_ARRAY`).
    """

    size: int
    largest: int
    dictionary: bool
    shortened: bool


def _number(data: memoryview, at: int, longest: int) -> tuple[int, int]:
    """Read a number of variable length.

    Parameters
    ----------
    data
        The bytes.
    at
        Where it begins.
    longest
        How many bytes it may take.

    Returns
    -------
    tuple
        The number, not negative, and where it ends.

    Raises
    ------
    UnclearPages
        If it is longer.
    """
    found = 0
    for position in range(longest):
        byte = data[at + position]
        found |= (byte & 0x7F) << 7 * position
        if byte < 0x80:
            return found, at + position + 1
    raise UnclearPages


def _structure(data: memoryview, at: int, shape: _Shape) -> tuple[dict[int, int], int]:
    """Read a structure.

    Parameters
    ----------
    data
        The bytes.
    at
        Where it begins.
    shape
        The fields it may have.

    Returns
    -------
    tuple
        Its 32-bit integers by the number of the field, those of a structure in it by both numbers
        (`field * 100 + inner`), and where it ends.

    Raises
    ------
    UnclearPages
        If it has any other field, a field of another kind, or fields that are not in their order.
    """
    found: dict[int, int] = {}
    field = 0
    while head := data[at]:
        at += 1
        step, kind = divmod(head, 16)
        field += step
        expected = shape.get(field)
        if not step or expected is None:
            raise UnclearPages
        if not isinstance(expected, int):
            if kind != _STRUCTURE:
                raise UnclearPages
            inner, at = _structure(data, at, expected)
            found |= {field * 100 + number: value for number, value in inner.items()}
            found[field] = 1
        elif kind != expected and (expected, kind) != (_TRUE, _FALSE):
            raise UnclearPages
        elif kind == _INT32:
            number, at = _number(data, at, 5)
            if number >= 1 << 32:
                raise UnclearPages
            found[field] = (number >> 1) ^ -(number & 1)
        elif kind == _INT64:
            _, at = _number(data, at, 10)
        elif kind == _BINARY:
            length, at = _number(data, at, 5)
            at += length
    return found, at + 1


class PageReader:
    """Reads the headers of a file's pages, for as many columns as are asked for.

    Parameters
    ----------
    data
        The file.
    room
        How many bytes the pages may take together, not compressed.
    go_on
        Called for each column and every so many pages; what it raises ends the reading.
    """

    def __init__(self, data: memoryview, room: int, go_on: Callable[[], None]) -> None:
        self._data, self._room, self._go_on = data, room, go_on
        self._seen = 0

    def read(self, start: int, length: int, values: int) -> Pages:
        """Read the headers of a column chunk's pages.

        Parameters
        ----------
        start
            Where the chunk begins.
        length
            How long it is.
        values
            How many values it has, elements of lists and NULL included.

        Returns
        -------
        Pages
            What they state.

        Raises
        ------
        UnclearPages
            If they are not as an ordinary writer writes them, do not fill the chunk exactly or do
            not have exactly these values, or if the file has too many.
        TooManyBytes
            If there is no room for them.
        """
        self._go_on()
        at, end = start, start + length
        if start < 0 or length < 0 or end > len(self._data):
            raise UnclearPages
        size = largest = found = 0
        dictionary = shortened = False
        while at < end:
            self._seen += 1
            if self._seen > FILE_PAGES:
                raise UnclearPages
            if self._seen % _ASK_EVERY == 0:
                self._go_on()
            try:
                header, past = _structure(self._data[at : min(end, at + HEADER_BYTES)], 0, _HEADER)
            except IndexError:
                raise UnclearPages from None
            own = _OWN.get(header.get(_TYPE, -1))
            whole, stored = header.get(_SIZE, -1), header.get(_STORED, -1)
            count = header.get(own * 100 + 1, -1) if own else -1
            if own is None or min(whole, stored, count) < 0 or len({5, 7, 8} & header.keys()) != 1:
                raise UnclearPages
            if own in _ENCODING:
                encoding = header.get(own * 100 + _ENCODING[own])
                if encoding not in _ENCODINGS:
                    raise UnclearPages
                found += count
                shortened = shortened or encoding == _DELTA_BYTE_ARRAY
            elif at > start:  # a dictionary comes first
                raise UnclearPages
            else:
                dictionary = True
            taken = max(whole, stored)
            size, largest, self._room = size + taken, max(largest, taken), self._room - taken
            if self._room < 0:
                raise TooManyBytes
            at += past + stored
        if at != end or found != values:
            raise UnclearPages
        return Pages(size, largest, dictionary, shortened)
