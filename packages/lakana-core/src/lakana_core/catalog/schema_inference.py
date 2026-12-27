"""Schema inference for raw-zone (external) tables.

Reading a sample file's schema is metadata inspection, not query execution —
it never runs untrusted SQL — so it runs synchronously here in lakana-core via
pyarrow, the same dependency `lakana_core.storage.resolver` already requires
for pyiceberg's `PyArrowFileIO`. Schema inference reads the sample file's
bytes through `Storage` first (`read_sample`: a Parquet file's footer, the start of
any other file) and infers from an in-memory buffer,
rather than handing pyarrow a path or URL directly — pyarrow's own
filesystem resolution understands `s3://`/`file://` URIs with its own
credential handling, but not the presigned HTTPS URLs `resolve_read_url`
returns, and reusing `Storage` avoids needing pyarrow to have any S3
credential of its own at all.
"""

from __future__ import annotations

import io
from collections.abc import Generator

import pyarrow.csv
import pyarrow.json
import pyarrow.parquet

from lakana_core.catalog.field_ids import MAX_FOOTER_BYTES
from lakana_core.errors import ValidationError
from lakana_core.storage.base import Storage, StoredObject

MAX_SAMPLE_BYTES = 256 * 1024 * 1024
"""The most of a JSON file read to find an external table's columns, as large as one upload may be
by default (`LAKANA_APPEND__MAX_BYTES`)."""

CSV_SAMPLE_BYTES = 4 * 1024 * 1024
"""The most of a CSV file read to find an external table's columns: pyarrow decides from the first
block (1 MiB) and needs the next one only for a row that ends in it."""

_FIRST_READ = 64 * 1024
"""The bytes read from the end of a Parquet file at first; most footers are smaller."""

_TRAILER = 8
"""The last bytes of a Parquet file: the footer's length and the magic bytes."""


def _mib(size: int) -> str:
    """Show a size in MiB.

    Parameters
    ----------
    size
        The bytes.

    Returns
    -------
    str
        For example ``512.1 MiB``.
    """
    return f"{size / 1024**2:,.1f} MiB"


def read_sample(storage: Storage, sample: StoredObject, file_format: str) -> bytes:
    """Read what `infer_schema` needs of a sample file, within a size limit.

    Parameters
    ----------
    storage
        The environment's storage.
    sample
        The file, with its size as the listing gave it.
    file_format
        `"parquet"`, `"csv"`, or `"json"`.

    Returns
    -------
    bytes
        The end of a Parquet file with its whole footer, the first `CSV_SAMPLE_BYTES` of a CSV
        file, or a JSON file: whole up to `MAX_SAMPLE_BYTES`, of a larger one that much, up to
        the last line end.

    Raises
    ------
    ValidationError
        If a Parquet footer is larger than `MAX_FOOTER_BYTES`, which is then not read, or a JSON
        file larger than `MAX_SAMPLE_BYTES` has no line end in that much.
    """
    if file_format == "csv":
        return _read_start(storage, sample.path, CSV_SAMPLE_BYTES)
    if file_format != "parquet":
        start = _read_start(storage, sample.path, MAX_SAMPLE_BYTES)
        if sample.size <= MAX_SAMPLE_BYTES:
            return start
        whole_lines = start.rfind(b"\n") + 1
        if not whole_lines:
            raise ValidationError(
                f"{sample.path!r} has no line end in its first {_mib(MAX_SAMPLE_BYTES)}, which "
                "Lakana reads to find the table's columns. Write one JSON object on each line."
            )
        return start[:whole_lines]
    end = storage.read_end(sample.path, _FIRST_READ)
    footer = int.from_bytes(end[-_TRAILER:-4], "little")
    if end[-4:] != b"PAR1" or footer + _TRAILER <= len(end):
        return end
    if footer > MAX_FOOTER_BYTES:
        raise ValidationError(
            f"The footer of {sample.path!r} is {_mib(footer)}; Lakana reads a Parquet footer of "
            f"at most {_mib(MAX_FOOTER_BYTES)}. Write the file again with fewer columns or fewer "
            "row groups."
        )
    return storage.read_end(sample.path, footer + _TRAILER)


def _read_start(storage: Storage, path: str, count: int) -> bytes:
    """Read the start of a file.

    Parameters
    ----------
    storage
        The environment's storage.
    path
        The file.
    count
        The most bytes to return.

    Returns
    -------
    bytes
        The first `count` bytes, or the whole file when it is shorter.
    """
    start = bytearray()
    pieces = storage.read_chunks(path)
    try:
        for piece in pieces:
            start += piece
            if len(start) >= count:
                break
    finally:
        if isinstance(pieces, Generator):
            pieces.close()  # closes the file
    return bytes(memoryview(start)[:count])


def infer_schema(sample_bytes: bytes, file_format: str) -> dict[str, str]:
    """Infer a schema from one sample file's bytes.

    Parameters
    ----------
    sample_bytes
        One file matching the table's location pattern, as `read_sample`
        returns it; the end of a Parquet file is enough.
    file_format
        `"parquet"`, `"csv"`, or `"json"`.

    Returns
    -------
    dict
        Maps each inferred column name to its Arrow type's string form.

    Raises
    ------
    ValidationError
        If `file_format` is not one of the three supported formats, or the sample cannot be read
        as it.
    """
    try:
        if file_format == "parquet":
            schema = pyarrow.parquet.read_schema(io.BytesIO(sample_bytes))
        elif file_format == "csv":
            schema = pyarrow.csv.open_csv(io.BytesIO(sample_bytes)).schema
        elif file_format == "json":
            schema = pyarrow.json.read_json(io.BytesIO(sample_bytes)).schema
        else:
            raise ValidationError(f"Unsupported raw-zone file format: {file_format!r}.")
        return {field.name: str(field.type) for field in schema}
    except (pyarrow.ArrowException, OSError, UnicodeDecodeError) as exc:
        # Arrow's own text can quote the file's values, so it is not passed on.
        hint = (
            " Each line must be one JSON object of at most 1,000,000 bytes, without NaN, Infinity "
            "or a whole number below -2^63 or of 2^64 or more; all text must be UTF-8."
            if file_format == "json"
            else " Column names must be UTF-8."
        )
        raise ValidationError(
            f"The first matching file cannot be read as {file_format}, so its columns are not "
            f"known. Check the file and `format`.{hint}"
        ) from exc
