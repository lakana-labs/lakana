"""The limits within which Lakana's own writes follow a table's properties.

A table states how its files are written in properties such as `write.target-file-size-bytes`.
Each number has a smallest and a largest value here. One that is outside counts as the nearer of
the two; 0 and a negative one count as the default. Only the metadata that a write is staged with
is changed (`for_writing`): the table keeps its properties, and other programs follow them in
their own way.
"""

from __future__ import annotations

from typing import NamedTuple

import pyarrow as pa
from pyiceberg.table import TableProperties
from pyiceberg.table.metadata import TableMetadata
from pyiceberg.utils.properties import property_as_int

from lakana_core.errors import ValidationError

KIB = 1024
MIB = 1024 * KIB

DEFAULT_WRITE_BIN_BYTES = 128 * MIB
"""In-memory Arrow bytes per data file of a streamed write: the default, and the most, whatever
the table asks for.

pyiceberg's own default (512 MiB) is sized for a large distributed executor; a worker
holds one file's rows in memory next to DuckDB's own `memory_limit`, so a smaller
file keeps a write's peak well inside a small deployment's memory."""

LARGEST_FILE_BYTES = TableProperties.WRITE_TARGET_FILE_SIZE_BYTES_DEFAULT
"""The same for appends, merges and history writes: pyiceberg's default, 512 MiB. Their rows are in
memory as a whole, so smaller files would save little there and cost every later query."""

SMALLEST_WRITE_BIN_BYTES = 4 * MIB
"""The fewest, for every write. Every file costs each later query a request and a footer, and its
rows are few on disk already."""


class Limits(NamedTuple):
    """What a write makes of one property that holds a number.

    Parameters
    ----------
    default
        What 0 and a negative value count as.
    least
        What a smaller value counts as.
    most
        What a larger value counts as.
    """

    default: int
    least: int
    most: int


LIMITS = {
    TableProperties.PARQUET_ROW_GROUP_LIMIT: Limits(
        TableProperties.PARQUET_ROW_GROUP_LIMIT_DEFAULT, 10_000, 1_048_576
    ),
    TableProperties.PARQUET_PAGE_ROW_LIMIT: Limits(
        TableProperties.PARQUET_PAGE_ROW_LIMIT_DEFAULT, 1_000, 1_048_576
    ),
    TableProperties.PARQUET_PAGE_SIZE_BYTES: Limits(
        TableProperties.PARQUET_PAGE_SIZE_BYTES_DEFAULT, 64 * KIB, 16 * MIB
    ),
    TableProperties.PARQUET_DICT_SIZE_BYTES: Limits(
        TableProperties.PARQUET_DICT_SIZE_BYTES_DEFAULT, 64 * KIB, 16 * MIB
    ),
    TableProperties.MANIFEST_TARGET_SIZE_BYTES: Limits(
        TableProperties.MANIFEST_TARGET_SIZE_BYTES_DEFAULT, 64 * KIB, 32 * MIB
    ),
    TableProperties.MANIFEST_MIN_MERGE_COUNT: Limits(
        TableProperties.MANIFEST_MIN_MERGE_COUNT_DEFAULT, 2, 10_000
    ),
    TableProperties.WRITE_PARTITION_SUMMARY_LIMIT: Limits(
        TableProperties.WRITE_PARTITION_SUMMARY_LIMIT_DEFAULT, 1, 100
    ),
}
"""The properties with fixed limits. The size of a data file depends on the kind of write, and the
compression level on the codec."""

HIGHEST_COMPRESSION_LEVEL = 9
HIGHEST_ZSTD_LEVEL = 12
"""Above these a file takes many times as long to write and is hardly smaller."""


def _stated(metadata: TableMetadata, name: str) -> int | None:
    """Read a property that holds a number.

    Parameters
    ----------
    metadata
        The table's metadata.
    name
        The property.

    Returns
    -------
    int or None
        The number; `None` if the table does not set it, or sets it to nothing.

    Raises
    ------
    ValidationError
        If it is not a whole number. The text leaves the value out: who may write to a table
        need not be allowed to read its properties.
    """
    try:
        return property_as_int(metadata.properties, name)
    except ValueError:
        raise ValidationError(
            f"The table property {name} is not a whole number, so nothing was written. "
            "Correct or remove it, then write again."
        ) from None


def _within(stated: int | None, limits: Limits) -> int:
    """Bring a number within its limits.

    Parameters
    ----------
    stated
        What the table states.
    limits
        The limits.

    Returns
    -------
    int
        The default where nothing is stated, or nothing above 0; else the nearest allowed number.
    """
    if stated is None or stated <= 0:
        return limits.default
    return min(max(stated, limits.least), limits.most)


def _compression_level(codec: str, stated: int) -> int | None:
    """Bring a compression level within what its codec allows and what is worth its time.

    Parameters
    ----------
    codec
        The table's `write.parquet.compression-codec`.
    stated
        The level the table states. 0 and negative levels mean something to some codecs.

    Returns
    -------
    int or None
        The level; `None` for a codec without levels.
    """
    try:
        least = pa.Codec.minimum_compression_level(codec)
        most = pa.Codec.maximum_compression_level(codec)
    except (ValueError, pa.ArrowException):
        return None
    worth = HIGHEST_ZSTD_LEVEL if codec == "zstd" else HIGHEST_COMPRESSION_LEVEL
    return min(max(stated, least), most, worth)


def target_file_bytes(metadata: TableMetadata, most: int | None = None) -> int:
    """Say how many bytes of Arrow data a table's data files should hold.

    Parameters
    ----------
    metadata
        The table's metadata.
    most
        The upper limit and the default; `DEFAULT_WRITE_BIN_BYTES` when not given.

    Returns
    -------
    int
        `write.target-file-size-bytes`, but from `SMALLEST_WRITE_BIN_BYTES` to `most`; `most` as
        well where it is not set, or not above 0.
    """
    most = DEFAULT_WRITE_BIN_BYTES if most is None else most
    stated = _stated(metadata, TableProperties.WRITE_TARGET_FILE_SIZE_BYTES)
    return _within(stated, Limits(most, SMALLEST_WRITE_BIN_BYTES, most))


def for_writing(metadata: TableMetadata) -> TableMetadata:
    """Give a table's metadata with every number that a write follows within its limits.

    pyiceberg reads these properties itself while it writes files and stages a snapshot. This is
    only for that: what is committed holds no property.

    Parameters
    ----------
    metadata
        The table's metadata.

    Returns
    -------
    TableMetadata
        A copy, without the numbers that are blank. Its `write.target-file-size-bytes` is the one
        for appends, merges and history writes, up to `LARGEST_FILE_BYTES`; a streamed write asks
        `target_file_bytes`.

    Raises
    ------
    ValidationError
        If one of them is not a whole number.
    """
    properties = dict(metadata.properties)
    for name, limits in LIMITS.items():
        if (stated := _stated(metadata, name)) is not None:
            properties[name] = str(_within(stated, limits))
        else:
            properties.pop(name, None)  # A blank one, which not every reader takes for unset.
    name = TableProperties.PARQUET_COMPRESSION_LEVEL
    if (stated := _stated(metadata, name)) is not None:
        codec = properties.get(
            TableProperties.PARQUET_COMPRESSION, TableProperties.PARQUET_COMPRESSION_DEFAULT
        )
        stated = _compression_level(codec.lower(), stated)
    if stated is None:
        properties.pop(name, None)
    else:
        properties[name] = str(stated)
    properties[TableProperties.WRITE_TARGET_FILE_SIZE_BYTES] = str(
        target_file_bytes(metadata, LARGEST_FILE_BYTES)
    )
    return metadata.model_copy(update={"properties": properties})
