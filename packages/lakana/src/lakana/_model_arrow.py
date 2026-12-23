"""The Arrow streams a stored model's pandas data may be read from: exactly those Lakana writes.

Arrow has more types and layouts than pandas uses, and a file may be crafted. `check_stream` looks
at the headers of a stream before any of its data is read, and refuses everything that
`pyarrow.Table.from_pandas` and one plain write do not produce.
"""

from __future__ import annotations

import importlib
import json
import struct
from typing import Any, Final

FLAT: Final = (
    "NA",
    "BOOL",
    "INT8",
    "INT16",
    "INT32",
    "INT64",
    "UINT8",
    "UINT16",
    "UINT32",
    "UINT64",
    "HALF_FLOAT",
    "FLOAT",
    "DOUBLE",
    "DECIMAL128",
    "DECIMAL256",
    "STRING",
    "LARGE_STRING",
    "BINARY",
    "DATE32",
    "TIME64",
    "TIMESTAMP",
    "DURATION",
)
"""The Arrow types without parts of their own that pandas data is stored as, as pyarrow names their
ids. Beside them there are pandas's categories, periods and intervals, and cells that hold a dict
or an array."""
VERSION: Final = 4
"""How Arrow writes its format's version V5, the one Lakana's streams have."""
NOT_OURS = "Arrow data with {what}, which Lakana neither writes nor reads"
"""Why pandas data is not read."""


def check_stream(data: bytes) -> int:
    """Check the headers of an Arrow stream before any of its data is read.

    Parameters
    ----------
    data
        The stream. It may be crafted.

    Returns
    -------
    int
        How many values it holds in all. Missing ones may take no room in the stream.

    Raises
    ------
    ValueError
        With `NOT_OURS` for a type, a layout or a setting that `pyarrow.Table.from_pandas` and one
        plain write do not give.
    """
    arrow = importlib.import_module("pyarrow")
    reader = arrow.ipc.MessageReader.open_stream(data)
    messages = []
    while True:
        try:
            messages.append(reader.read_next_message())
        except StopIteration:
            break
    kinds = [message.type for message in messages]
    if kinds[:1] != ["schema"]:
        raise ValueError(NOT_OURS.format(what="no schema first"))
    headers = [message.metadata.to_pybytes() for message in messages]
    batches = [_message(header) for header in headers]
    _check_fields(headers[0], batches[0])
    categories = _check_schema(arrow.ipc.read_schema(messages[0]))
    # Each category column has a dictionary of its own; a table without rows has no data at all.
    if kinds[1:] not in ([], ["dictionary"] * categories + ["record batch"]):
        raise ValueError(NOT_OURS.format(what="another order of its parts"))
    values = 0
    dictionaries = set()
    for message, header, batch in list(zip(messages, headers, batches, strict=True))[1:]:
        if message.type == "dictionary":
            _only(header, batch, {0, 1})
            at = _field(header, batch, 0)
            dictionaries.add(struct.unpack_from("<q", header, at)[0] if at else 0)
            batch = _table(header, batch, 1)
        values += _check_batch(header, batch, message.body.size if message.body else 0)
    if len(dictionaries) != kinds.count("dictionary"):
        raise ValueError(NOT_OURS.format(what="two dictionaries of one number"))
    return values


def _message(header: bytes) -> int:
    """Find what a message holds, and check that it says nothing more about it.

    Parameters
    ----------
    header
        The message's header.

    Returns
    -------
    int
        Where the table of its schema, dictionary or batch starts.

    Raises
    ------
    ValueError
        With `NOT_OURS`.
    """
    message = struct.unpack_from("<I", header, 0)[0]
    _only(header, message, {0, 1, 2, 3})
    at = _field(header, message, 0)
    if not at or struct.unpack_from("<h", header, at)[0] != VERSION:
        raise ValueError(NOT_OURS.format(what="another version"))
    return _table(header, message, 2)


def _check_fields(header: bytes, schema: int) -> None:
    """Check that a schema and its fields say nothing that is not checked elsewhere.

    Parameters
    ----------
    header
        The message's header.
    schema
        Where its `Schema` table starts.

    Raises
    ------
    ValueError
        With `NOT_OURS`.
    """
    _only(header, schema, {1, 2})
    left = _tables(header, schema, 1)
    while left:
        field = left.pop()
        # The field's own metadata, 6, names an extension type; `_check_schema` sees any other.
        _only(header, field, {0, 1, 2, 3, 4, 5, 6})
        categories = _table(header, field, 4)
        if categories:
            _only(header, categories, {0, 1, 2})
        inside = _tables(header, field, 5)
        if any(_field(header, child, 6) for child in inside):
            raise ValueError(NOT_OURS.format(what="other metadata"))
        left += inside


def _check_schema(schema: Any) -> int:  # ruff: ignore[any-type]
    """Check the types of a stream, and what pandas is told about them.

    Parameters
    ----------
    schema
        The stream's `pyarrow.Schema`.

    Returns
    -------
    int
        How many columns hold categories.

    Raises
    ------
    ValueError
        With `NOT_OURS`.
    """
    arrow = importlib.import_module("pyarrow")
    categories = 0
    for field in schema:
        kind = field.type
        if arrow.types.is_dictionary(kind):
            categories += 1
            known = _is_flat(kind.value_type)
        else:
            known = _is_cell(kind) or _is_extension(kind)
        if field.metadata or not known:
            raise ValueError(
                NOT_OURS.format(what=f"a column of the type {ascii(str(field.type))[:80]}")
            )
    metadata = schema.metadata or {}
    if set(metadata) - {b"pandas"}:
        raise ValueError(NOT_OURS.format(what="other metadata"))
    # pandas builds one index level for each entry: a column of the stream, or one range alone.
    index = json.loads(metadata.get(b"pandas", b"{}")).get("index_columns", [])
    names = [entry for entry in index if isinstance(entry, str)]
    if len(index) > 1 and (len(names) != len(index) or len(set(names)) != len(names)):
        raise ValueError(NOT_OURS.format(what="another index"))
    return categories


def _is_flat(kind: Any) -> bool:  # ruff: ignore[any-type]
    """Say whether a type is one of `FLAT`.

    Parameters
    ----------
    kind
        The `pyarrow.DataType`.

    Returns
    -------
    bool
        Whether it is.
    """
    ids = importlib.import_module("pyarrow").lib
    return kind.id in {getattr(ids, f"Type_{name}") for name in FLAT}


def _is_cell(kind: Any) -> bool:  # ruff: ignore[any-type]
    """Say whether a type is one of `FLAT`, or made of them as dicts and arrays in cells are.

    Parameters
    ----------
    kind
        The `pyarrow.DataType`.

    Returns
    -------
    bool
        Whether it is.
    """
    types = importlib.import_module("pyarrow").types
    if types.is_struct(kind):
        return all(_is_cell(kind.field(number).type) for number in range(kind.num_fields))
    if types.is_list(kind):
        return _is_cell(kind.value_type)
    return _is_flat(kind)


def _is_extension(kind: Any) -> bool:  # ruff: ignore[any-type]
    """Say whether a type is pandas's own for periods or intervals, stored as pandas does.

    Parameters
    ----------
    kind
        The `pyarrow.DataType`.

    Returns
    -------
    bool
        Whether it is.
    """
    arrow = importlib.import_module("pyarrow")
    if not isinstance(kind, arrow.BaseExtensionType):
        return False
    stored = kind.storage_type
    if kind.extension_name == "pandas.period":
        return stored == arrow.int64()
    if kind.extension_name != "pandas.interval" or not arrow.types.is_struct(stored):
        return False
    sides = [stored.field(number) for number in range(stored.num_fields)]
    return [side.name for side in sides] == ["left", "right"] and all(
        _is_flat(side.type) for side in sides
    )


def _check_batch(header: bytes, batch: int, room: int) -> int:
    """Check that the columns of a batch lie one after the other in its data.

    Whether their lengths and positions agree is for `pyarrow.Table.validate` to say.

    Parameters
    ----------
    header
        The message's header.
    batch
        Where its `RecordBatch` table starts.
    room
        How many bytes of data the message has.

    Returns
    -------
    int
        How many values the batch holds.

    Raises
    ------
    ValueError
        With `NOT_OURS`.
    """
    _only(header, batch, {0, 1, 2})
    at = _field(header, batch, 0)
    rows = struct.unpack_from("<q", header, at)[0] if at else 0
    lengths = [length for length, _ in _pairs(header, batch, 1)]
    if min(rows, *lengths, 0) < 0:
        raise ValueError(NOT_OURS.format(what="columns of a negative length"))
    end = 0
    for start, size in _pairs(header, batch, 2):
        if start < end or size < 0:
            raise ValueError(NOT_OURS.format(what="columns that share data"))
        end = start + size
    if end > room:
        raise ValueError(NOT_OURS.format(what="columns outside its data"))
    return sum(lengths)


def _pairs(header: bytes, table: int, number: int) -> list[tuple[int, int]]:
    """Read a field that is a list of pairs of numbers.

    Parameters
    ----------
    header
        The flatbuffer.
    table
        Where the table starts.
    number
        The field's number.

    Returns
    -------
    list of tuple
        The pairs; none when the field is not set.
    """
    start = _table(header, table, number)
    if start == 0:
        return []
    size = 16 * struct.unpack_from("<I", header, start)[0]
    return list(struct.iter_unpack("<qq", header[start + 4 : start + 4 + size]))


def _tables(header: bytes, table: int, number: int) -> list[int]:
    """Read a field that is a list of tables.

    Parameters
    ----------
    header
        The flatbuffer.
    table
        Where the table starts.
    number
        The field's number.

    Returns
    -------
    list of int
        Where each one starts; none when the field is not set.
    """
    start = _table(header, table, number)
    if start == 0:
        return []
    places = range(start + 4, start + 4 + 4 * struct.unpack_from("<I", header, start)[0], 4)
    return [place + struct.unpack_from("<I", header, place)[0] for place in places]


def _only(header: bytes, table: int, known: set[int]) -> None:
    """Refuse a table that sets a field which Lakana's own streams leave out.

    Parameters
    ----------
    header
        The flatbuffer.
    table
        Where the table starts.
    known
        The numbers of the fields that may be set.

    Raises
    ------
    ValueError
        With `NOT_OURS`.
    """
    fields = table - struct.unpack_from("<i", header, table)[0]
    count = struct.unpack_from("<H", header, fields)[0] // 2 - 2
    # A table lists no field after the last one it sets.
    if count > max(known) + 1 or any(
        _field(header, table, number) for number in set(range(count)) - known
    ):
        raise ValueError(NOT_OURS.format(what="other settings"))


def _table(header: bytes, table: int, number: int) -> int:
    """Follow a field that refers to a table or a list.

    Parameters
    ----------
    header
        The flatbuffer.
    table
        Where the table starts.
    number
        The field's number.

    Returns
    -------
    int
        Where that starts; 0 when the field is not set.
    """
    at = _field(header, table, number)
    return at + struct.unpack_from("<I", header, at)[0] if at else 0


def _field(header: bytes, table: int, number: int) -> int:
    """Find a field of a table in a flatbuffer, the form of Arrow's message headers.

    Parameters
    ----------
    header
        The flatbuffer. pyarrow checked its form when it read the message.
    table
        Where the table starts.
    number
        The field's number in Arrow's `Message.fbs`.

    Returns
    -------
    int
        Where the field lies; 0 when it is not set.
    """
    fields = table - struct.unpack_from("<i", header, table)[0]
    entry = 4 + 2 * number
    if entry >= struct.unpack_from("<H", header, fields)[0]:
        return 0
    offset = struct.unpack_from("<H", header, fields + entry)[0]
    return table + offset if offset else 0
