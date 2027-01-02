"""What the Parquet footers of a table's data files say about its fields, at a bounded cost.

A footer comes from whoever may write the table, so everything about it is limited: its size, the
size of all footers of one read or commit, how much is parsed at the same time, and the names, the
depth and the number of the fields inside nested columns. Each footer is reduced to what is asked
as soon as it is parsed (`read_footer`); the schema itself is not kept.
"""

from __future__ import annotations

import re
import threading
import unicodedata
from collections.abc import Callable, Generator, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import partial
from typing import TypeVar

import pyarrow as pa
import pyarrow.parquet as pq
from pyiceberg.io import FileIO
from pyiceberg.schema import Schema
from pyiceberg.types import IcebergType, ListType, MapType, NestedField, PrimitiveType, StructType

from lakana_core.heap import trim_freed

FIELD_ID = b"PARQUET:field_id"
"""The Arrow field metadata key under which Parquet carries an Iceberg field id."""

MAX_FOOTER_BYTES = 16 * 1024 * 1024
"""The largest Parquet footer that is read; the trailer names its size before it is read."""

MAX_FOOTERS_BYTES = 512 * 1024 * 1024
"""How large the footers of one read of a table, or of one commit, may be together."""

MAX_PARSED_BYTES = 16 * 1024 * 1024
"""How many bytes of footers one read or commit has in memory at the same time. Parsed, a footer
takes about fifteen times its size, and more when it has many fields with short names."""

MAX_SCHEMA_ELEMENTS = 100_000
"""The most columns, fields and levels a footer may state, counted before it is parsed. With this
many, and 16 MiB of names, parsing takes about 350 MB. Of the fields inside nested columns a file
may have `MAX_NESTED_FIELDS`."""

SMALL_FOOTER_BYTES = 256 * 1024
"""Up to this size a footer does not wait for larger ones. Parsing it takes about 30 MB at most."""

_large_parser = ThreadPoolExecutor(1, "footer-parser")
"""Parses the large footers of the whole process, one after the other, while other threads wait for
storage. Several threads would take turns on Python's lock and be slower, and the memory allocator
would keep what each of them has freed. It never waits for storage itself."""

_small_parser = ThreadPoolExecutor(1, "small-footer-parser")
"""The same for those up to `SMALL_FOOTER_BYTES`, so that the many tables with ordinary files do
not wait for one with large footers."""

MAX_NAME_LENGTH = 1_000
"""The longest name of a field inside a nested column, in characters."""

MAX_DEPTH = 64
"""How many structs, lists and maps may lie inside each other in one column."""

MAX_NESTED_FIELDS = 50_000
"""The most fields one data file may have inside its nested columns."""

_MAX_ID_DIGITS = 10
"""A field id is a 32-bit number."""

_Found = TypeVar("_Found")
_Parsed = TypeVar("_Parsed")

Nested = tuple[int, int, str, bool]
"""A field inside a nested column: its id, the id of what holds it, its name, and whether it is a
field of a struct. The others are the `element` of a list and the `key` and `value` of a map."""

Layout = dict[int, tuple[int, str]]
"""Id of each field inside a nested column to the id of what holds it and its name there, as
Iceberg's writers write it. Two layouts that agree on every id agree on every path."""


class FooterTooLarge(Exception):
    """A Parquet footer is above `MAX_FOOTER_BYTES` or `MAX_SCHEMA_ELEMENTS`."""


class FootersTooLarge(Exception):
    """The footers of one read or commit are above `MAX_FOOTERS_BYTES` together."""


class NotParquet(Exception):
    """A file is not a readable Parquet file: no magic bytes, or a footer that does not parse."""


class LayoutNotKnown(Exception):
    """Nothing says where a data file has its nested fields."""


class LayoutTooLarge(LayoutNotKnown):
    """The nested fields of a data file pass a limit on their names, depth or number."""


class FooterBudget:
    """What one read of a table, or one commit, may spend on footers; its threads share it."""

    def __init__(self) -> None:
        self._changed = threading.Condition()
        self._read = 0
        self._parsed = 0
        self._closed = False

    def close(self) -> None:
        """Let no further footer be read, and end the threads that wait for their turn."""
        with self._changed:
            self._closed = True
            self._changed.notify_all()

    @contextmanager
    def reading(self, size: int) -> Generator[None]:
        """Wait until a footer may be parsed.

        Parameters
        ----------
        size
            Its bytes.

        Yields
        ------
        None
            While it counts for `MAX_PARSED_BYTES`.

        Raises
        ------
        FootersTooLarge
            If it passes `MAX_FOOTERS_BYTES`, or nothing more is to be read.
        """
        with self._changed:
            self._read += size
            if self._read > MAX_FOOTERS_BYTES:
                raise FootersTooLarge
            self._changed.wait_for(
                lambda: self._closed or not self._parsed or self._parsed + size <= MAX_PARSED_BYTES
            )
            if self._closed:
                raise FootersTooLarge
            self._parsed += size
        try:
            yield
        finally:
            with self._changed:
                self._parsed -= size
                self._changed.notify_all()


def in_turn(work: Callable[[], _Found], *, large: bool, timeout: float | None = None) -> _Found:
    """Do a piece of work in one of the two threads that parse for the whole process.

    Parameters
    ----------
    work
        The work, which must not wait for storage.
    large
        Whether it takes much memory or time. Such work never holds up the other kind, and the
        memory it took is given back.
    timeout
        How many seconds to wait for it.

    Returns
    -------
    object
        What `work` returned.

    Raises
    ------
    TimeoutError
        If it was not done in time.
    """
    if not large:
        return _small_parser.submit(work).result(timeout)
    try:
        return _large_parser.submit(work).result(timeout)
    finally:
        trim_freed()


def read_footer(
    file_io: FileIO,
    path: str,
    budget: FooterBudget,
    look: Callable[[pa.Schema], _Found],
    *,
    long: bool = False,
) -> _Found:
    """Read the schema in the footer of a Parquet file and reduce it to what is asked.

    Parameters
    ----------
    file_io
        Reads the table's storage.
    path
        The data file's URI.
    budget
        What may still be read.
    look
        Takes the schema, with the Iceberg field ids under `FIELD_ID`. What it returns must not
        refer to the schema.
    long
        Whether `look` may take long, so that a small footer waits its turn with the large ones.

    Returns
    -------
    object
        What `look` returned. Only the trailer and the footer are read.

    Raises
    ------
    NotParquet
        If the file does not end in the Parquet magic bytes, or its footer cannot be parsed.
    FooterTooLarge
        If the trailer names a footer above `MAX_FOOTER_BYTES`, or the footer states more than
        `MAX_SCHEMA_ELEMENTS`.
    FootersTooLarge
        If the budget is spent.
    """
    return _read(file_io, path, budget, partial(_look_at, pq.read_schema, look), long=long)


def read_file_metadata(
    file_io: FileIO, path: str, budget: FooterBudget, look: Callable[[pq.FileMetaData], _Found]
) -> _Found:
    """Read the whole footer of a Parquet file, its statistics too, and reduce it.

    Parameters
    ----------
    file_io
        Reads the table's storage.
    path
        The data file's URI.
    budget
        What may still be read.
    look
        As for `read_footer`, but it takes the footer. It may take long.

    Returns
    -------
    object
        What `look` returned; the errors are those of `read_footer`.
    """
    return _read(file_io, path, budget, partial(_look_at, pq.read_metadata, look), long=True)


def _read(
    file_io: FileIO, path: str, budget: FooterBudget, look: Callable[[bytes], _Found], *, long: bool
) -> _Found:
    """Read the bytes of a footer and hand them to a parsing thread.

    Parameters
    ----------
    file_io
        Reads the table's storage.
    path
        The data file's URI.
    budget
        What may still be read.
    look
        Parses the bytes and reduces them.
    long
        As for `read_footer`.

    Returns
    -------
    object
        What `look` returned.

    Raises
    ------
    NotParquet
        As for `read_footer`.
    FooterTooLarge
        As for `read_footer`.
    """
    with file_io.new_input(path).open() as stream:
        stream.seek(-8, 2)
        trailer = stream.read(8)
        if len(trailer) != 8 or trailer[4:] != b"PAR1":
            raise NotParquet
        size = int.from_bytes(trailer[:4], "little")
        if size > MAX_FOOTER_BYTES:
            raise FooterTooLarge
        with budget.reading(size):
            stream.seek(-size - 8, 2)
            footer = stream.read(size)
            if _schema_elements(footer) > MAX_SCHEMA_ELEMENTS:
                raise FooterTooLarge
            work = partial(look, footer)
            del footer
            return in_turn(work, large=long or size > SMALL_FOOTER_BYTES)


def _varint(content: bytes, at: int) -> tuple[int, int]:
    """Read a number of Thrift's compact protocol.

    Parameters
    ----------
    content
        The bytes.
    at
        Where it begins.

    Returns
    -------
    tuple of int
        The number, and where the next thing begins.

    Raises
    ------
    IndexError
        If the bytes end before.
    """
    value = shift = 0
    while True:
        byte = content[at]
        value |= (byte & 0x7F) << shift
        at, shift = at + 1, shift + 7
        if byte < 0x80 or shift > 63:
            return value, at


def _schema_elements(footer: bytes) -> int:
    """Read how many schema elements a footer states, without parsing it.

    Parameters
    ----------
    footer
        Its bytes: a version number (field 1), then the list of elements (field 2), as every
        writer orders them.

    Returns
    -------
    int
        The length of the list.

    Raises
    ------
    NotParquet
        If it does not begin like that.
    """
    try:
        _version, at = _varint(footer, 1)
        if footer[0] != 0x15 or footer[at] != 0x19:
            raise NotParquet
        short = footer[at + 1] >> 4
        return short if short < 15 else _varint(footer, at + 2)[0]
    except IndexError:
        raise NotParquet from None


def _look_at(
    parse: Callable[[pa.BufferReader], _Parsed],
    look: Callable[[_Parsed], _Found],
    footer: bytes,
) -> _Found:
    """Parse a footer and reduce it.

    Parameters
    ----------
    parse
        Reads a Parquet file: its schema, or all of its footer.
    look
        As for `read_footer`.
    footer
        Its bytes.

    Returns
    -------
    object
        What `look` returned.

    Raises
    ------
    NotParquet
        If it cannot be parsed.
    """
    # A Parquet file with nothing but this footer.
    file = b"".join((b"PAR1", footer, len(footer).to_bytes(4, "little"), b"PAR1"))
    try:
        parsed = parse(pa.BufferReader(file))
    except Exception as exc:
        raise NotParquet from exc
    return look(parsed)


def field_id_of(field: pa.Field) -> int | None:
    """Read the Iceberg id of a field of a data file.

    Parameters
    ----------
    field
        The field.

    Returns
    -------
    int or None
        The id; `None` if it has none, or one that is not a number.
    """
    stated: bytes = (field.metadata or {}).get(FIELD_ID, b"")
    return int(stated) if stated.isdigit() and len(stated) <= _MAX_ID_DIGITS else None


def fields_inside(field_type: pa.DataType) -> list[tuple[str | None, pa.Field]]:
    """List what a type of a data file holds.

    Parameters
    ----------
    field_type
        The type.

    Returns
    -------
    list of tuple
        The name Iceberg gives it, `None` for a field of a struct, which has its own, and the
        field; empty for a type that is not nested.
    """
    if pa.types.is_struct(field_type):
        return [(None, field) for field in field_type]
    if pa.types.is_map(field_type):
        return [("key", field_type.key_field), ("value", field_type.item_field)]
    if pa.types.is_nested(field_type):
        return [("element", field_type.value_field)]
    return []


def nested_in_file(schema: pa.Schema) -> tuple[list[Nested], bool]:
    """List the fields inside the nested columns of a data file.

    Parameters
    ----------
    schema
        The schema of its Parquet footer.

    Returns
    -------
    tuple
        The fields, with the names exactly as the file has them, and whether these are all: a field
        without an id is left out, with everything inside it.

    Raises
    ------
    LayoutNotKnown
        If one field id is used twice, or a name is not text.
    LayoutTooLarge
        If a name, the depth or the number of fields passes its limit.
    """
    found: list[Nested] = []
    complete = True
    ids: set[int] = set()
    waiting: list[tuple[pa.Field, int | None, str | None, int]] = [
        (column, None, None, 0) for column in schema
    ]
    while waiting:
        field, parent, fixed, depth = waiting.pop()
        field_id = field_id_of(field)
        if field_id is None:
            complete = complete and parent is None and not pa.types.is_nested(field.type)
            continue
        if field_id in ids:
            raise LayoutNotKnown
        ids.add(field_id)
        if parent is not None:
            try:
                name = fixed or field.name
            except UnicodeDecodeError:
                raise LayoutNotKnown from None
            if len(name) > MAX_NAME_LENGTH or len(found) == MAX_NESTED_FIELDS:
                raise LayoutTooLarge
            found.append((field_id, parent, name, fixed is None))
        if inside := fields_inside(field.type):
            if depth == MAX_DEPTH:
                raise LayoutTooLarge
            waiting += [(child, field_id, name, depth + 1) for name, child in inside]
    return found, complete


def nested_in_table(fields: Iterable[NestedField]) -> Iterator[Nested]:
    """List the fields inside nested columns of a table.

    Parameters
    ----------
    fields
        Top-level columns.

    Yields
    ------
    tuple
        See `Nested`, with the name in the table.
    """
    waiting: list[tuple[int, IcebergType]] = [
        (column.field_id, column.field_type) for column in fields
    ]
    while waiting:
        parent, field_type = waiting.pop()
        inside: list[tuple[int, str, IcebergType]] = []
        if isinstance(field_type, StructType):
            inside = [(one.field_id, one.name, one.field_type) for one in field_type.fields]
        elif isinstance(field_type, ListType):
            inside = [(field_type.element_id, "element", field_type.element_type)]
        elif isinstance(field_type, MapType):
            inside = [
                (field_type.key_id, "key", field_type.key_type),
                (field_type.value_id, "value", field_type.value_type),
            ]
        for field_id, name, inner in inside:
            yield field_id, parent, name, isinstance(field_type, StructType)
            waiting.append((field_id, inner))


_NOT_PLAIN = re.compile(r"^[0-9]|[^A-Za-z0-9_]")
_TWO_HALVES = re.compile(r"_x(D[89AB][0-9A-F]{2})_x(D[C-F][0-9A-F]{2})", re.IGNORECASE)
_UNDERSCORE_TWICE = re.compile(r"__x(?=[0-9A-F])", re.IGNORECASE)


def _replaced(found: re.Match[str]) -> str:
    """Write a character of a name as a writer does that keeps as few as possible.

    Parameters
    ----------
    found
        The character, in its name.

    Returns
    -------
    str
        The character itself if it is a letter or decimal digit that is not beyond 16 bits and that
        Unicode has had since version 3.2, so that a writer of any age knows it. A digit that
        the name begins with gets a `_`. For any other character `_x` and its number.
    """
    character = found[0]
    if character <= "\uffff":
        kind = unicodedata.category(character)
        if kind[0] == "L" and unicodedata.ucd_3_2_0.category(character)[0] == "L":
            return character
        if kind == "Nd" and unicodedata.ucd_3_2_0.category(character) == "Nd":
            return character if found.start() else f"_{character}"
    return f"_x{ord(character):X}"


def written_form(name: str) -> str:
    """Write a name so that all spellings of it that Iceberg's writers have become one.

    A writer replaces the characters that Avro does not allow. Iceberg's Java library, which
    Spark, Flink and Trino use, keeps the letters and decimal digits its Java version knows and
    writes any other 16-bit unit as `_x` with its number; pyiceberg keeps more (`₂`, letters
    beyond 16 bits) and writes a whole character as one number. Both put `_` before a digit
    that a name begins with. Here everything that any of them may replace is replaced, in
    pyiceberg's way.

    Two different names have the same form only if it differs from one of them at least. Such a
    name is special: its table is read by the names the footers of its files have
    (`nested_fields.written_names`). DuckDB does not tell A to Z from a to z, so names that differ
    only in that have forms that differ only in that (`folded`).

    Parameters
    ----------
    name
        A name in a table or in a data file.

    Returns
    -------
    str
        The form, the same for the name and for all its spellings; the name itself when every
        writer keeps it.
    """
    form = _NOT_PLAIN.sub(_replaced, name)
    if "_x" not in form and "_X" not in form:
        return form

    def joined(halves: re.Match[str]) -> str:
        """Join the two halves in which Java writes a character beyond 16 bits.

        Parameters
        ----------
        halves
            Both, as replaced.

        Returns
        -------
        str
            The character, as replaced by pyiceberg.
        """
        pair = "".join(chr(int(half, 16)) for half in halves.groups())
        return f"_x{ord(pair.encode('utf-16', 'surrogatepass').decode('utf-16')):X}"

    form = _TWO_HALVES.sub(joined, form)
    # pyiceberg writes `²` at the beginning as `_²`, which the above makes `__xB2`.
    return form[1:] if _UNDERSCORE_TWICE.match(form) else form


def layout_from(nested: Iterable[Nested]) -> Layout:
    """Place nested fields by the names Iceberg's writers give them.

    A footer and a schema can be compared only with names in one form (`written_form`).

    Parameters
    ----------
    nested
        The fields, from a file or a table.

    Returns
    -------
    dict
        See `Layout`. The name of the column itself is not in it.
    """
    return {
        field_id: (parent, written_form(name) if in_struct else name)
        for field_id, parent, name, in_struct in nested
    }


def folded(name: str) -> str:
    """Write a name as DuckDB compares the names inside a struct: only A to Z lose their case.

    Parameters
    ----------
    name
        The name.

    Returns
    -------
    str
        The name to compare.
    """
    if name.isascii():
        return name.lower()
    return "".join(one.lower() if one.isascii() else one for one in name)


def conflict(now: Layout, then: Layout) -> int | None:
    """Find a nested field of a read that a data file has elsewhere, or that stands in its place.

    Parameters
    ----------
    now
        The layout the read expects.
    then
        The layout of a data file.

    Returns
    -------
    int or None
        The id of a field of `now` that would read other data than its own; `None` if there is
        none. A field the file does not have, and a field only the file has, are no conflict.
    """
    by_place = {(parent, folded(name)): field_id for field_id, (parent, name) in now.items()}
    for field_id, (parent, name) in then.items():
        place = parent, folded(name)
        if field_id in now:
            # Two fields of a schema can share a place in a layout (`a-b` and `a_x2Db`), each at
            # its own; `nested_fields.written_names` tells whether a read can.
            if (now[field_id][0], folded(now[field_id][1])) != place:
                return field_id
        elif place in by_place:
            return by_place[place]
    return None


def any_moved(layouts: Iterable[Layout]) -> bool:
    """Tell whether any two layouts have a `conflict`.

    Parameters
    ----------
    layouts
        The layouts of a table's schemas.

    Returns
    -------
    bool
        Whether a field was elsewhere in one of them, or another field in its place.
    """
    places: dict[int, tuple[int, str]] = {}
    holders: dict[tuple[int, str], int] = {}
    for one in layouts:
        for field_id, (parent, name) in one.items():
            place = parent, folded(name)
            if places.setdefault(field_id, place) != place:
                return True
            if holders.setdefault(place, field_id) != field_id:
                return True
    return False


def same_columns(schema: Schema, fields: Iterable[NestedField]) -> list[NestedField]:
    """Find the nested columns of a read in another schema of the table.

    Parameters
    ----------
    schema
        The schema.
    fields
        The columns of the read.

    Returns
    -------
    list of NestedField
        Those the schema has, by field id.
    """
    asked = {field.field_id for field in fields if not isinstance(field.field_type, PrimitiveType)}
    return [field for field in schema.fields if field.field_id in asked]


def special_fields(fields: Iterable[NestedField]) -> frozenset[int]:
    """List the nested fields whose name may differ between the data files.

    Parameters
    ----------
    fields
        Top-level columns, of one schema or of several.

    Returns
    -------
    frozenset of int
        The ids of the fields of structs inside them that have a name some writer replaces
        (`written_form`).
    """
    return frozenset(
        field_id
        for field_id, _, name, in_struct in nested_in_table(fields)
        if in_struct and written_form(name) != name
    )


def is_spelling(name: str, own: str, *, special: bool) -> bool:
    """Tell whether a data file may call a field inside a struct by a name.

    Parameters
    ----------
    name
        The name in the file.
    own
        The field's name in the table.
    special
        Whether the field is one of `special_fields` in any schema of the table. A read then takes
        the names from the files, so every spelling is right: after `my-city` was renamed to
        `my_x2Dcity`, a file with `my-city` still has that field. Without that a read finds the
        field only by its own name.

    Returns
    -------
    bool
        Whether it is the field's own name, or a spelling of it. The case of A to Z does not count.
    """
    if folded(name) == folded(own):
        return True
    return special and folded(written_form(name)) == folded(written_form(own))
