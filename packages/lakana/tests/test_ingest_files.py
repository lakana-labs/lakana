"""`lakana.ingest.files`: flat files from a ``directory`` connection, inside a task."""

from __future__ import annotations

import datetime as dt
import io
import json
import os
import zipfile
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path

import polars as pl
import pyarrow as pa
import pytest

from lakana import _usage, context
from lakana.ingest import (
    CapExceeded,
    ConnectionSetupError,
    DirectoryError,
    FileShapeError,
    IngestError,
    SourceError,
    UsageError,
    _connections,
    _formats,
    files,
)
from lakana.ingest._directory import DirectoryIOError, RootUnavailable

_UTC = dt.UTC


class _TaskConnections:
    """A fake `client.task_connections` answering from a dict of bodies.

    Parameters
    ----------
    bodies
        Name to the server's answer.
    """

    def __init__(self, bodies: dict[str, dict[str, object]]) -> None:
        self.bodies = bodies

    def get(self, name: str) -> dict[str, object]:
        """Answer one fetch.

        Parameters
        ----------
        name
            The connection's name.

        Returns
        -------
        dict
            Its body.
        """
        return self.bodies[name]


@dataclass(frozen=True)
class _Client:
    """A fake SDK client with only `task_connections`.

    Parameters
    ----------
    task_connections
        The fake resource.
    """

    task_connections: _TaskConnections


def _body(name: str, kind: str, address: Mapping[str, object]) -> dict[str, object]:
    """Build a fetch answer without a secret.

    Parameters
    ----------
    name
        The name.
    kind
        The kind.
    address
        The address.

    Returns
    -------
    dict
        The body.
    """
    return {
        "name": name,
        "kind": kind,
        "address": address,
        "settings": {},
        "endpoints": [],
        "secret": None,
    }


@pytest.fixture
def root(tmp_path: Path) -> Iterator[Path]:
    """Set the state of a task that declares `exports` (a directory) and `crm-db`.

    `exports` is root `shared`, path `in`, at ``tmp_path / "shared"``.

    Parameters
    ----------
    tmp_path
        pytest's directory.

    Yields
    ------
    Path
        The connection's directory, ``<root>/in``.
    """
    directory = tmp_path / "shared" / "in"
    directory.mkdir(parents=True)
    address = {"root": "shared", "path": "in"}
    bodies = {
        "exports": _body("exports", "directory", address),
        "crm-db": {
            **_body("crm-db", "postgresql", {"host": "db", "port": 5432, "database": "c"}),
            "endpoints": [{"host": "db", "port": 5432, "role": "service"}],
        },
    }
    routing = {
        "exports": {
            "kind": "directory",
            "root": "shared",
            "root_dir": str(tmp_path / "shared"),
            "path": "in",
            "root_path": str(directory),
        },
        "crm-db": {"kind": "postgresql", "grant": [["db", 5432]]},
    }
    context._set(
        context._TaskState(
            client=_Client(_TaskConnections(bodies)),  # ty: ignore[invalid-argument-type]
            environment="dev",
            asset="bronze.orders",
            declared=frozenset(bodies),
            connections=routing,
        )
    )
    yield directory
    context._set(None)
    _connections.clear()


def _write(path: Path, data: bytes, modified: dt.datetime | None = None) -> None:
    """Write a file and set its modification time.

    Parameters
    ----------
    path
        Where.
    data
        Its content.
    modified
        Its modification time; now when `None`.
    """
    path.write_bytes(data)
    if modified is not None:
        stamp = (modified - dt.datetime(1970, 1, 1, tzinfo=dt.UTC)) // dt.timedelta(microseconds=1)
        os.utime(path, ns=(stamp * 1000, stamp * 1000))


def _xlsx(frame: pl.DataFrame, sheet: str, position: str = "A1") -> bytes:
    """Write a frame as a workbook.

    Parameters
    ----------
    frame
        The rows.
    sheet
        The sheet's name.
    position
        The cell of the header row's first column.

    Returns
    -------
    bytes
        The workbook.
    """
    buffer = io.BytesIO()
    frame.write_excel(buffer, worksheet=sheet, position=position)
    return buffer.getvalue()


def _ods(rows: list[list[str]]) -> bytes:
    """Write rows as the smallest OpenDocument spreadsheet calamine reads.

    Parameters
    ----------
    rows
        Cells as text.

    Returns
    -------
    bytes
        The document.
    """
    cells = "".join(
        "<table:table-row>"
        + "".join(
            f'<table:table-cell office:value-type="string"><text:p>{v}</text:p></table:table-cell>'
            for v in row
        )
        + "</table:table-row>"
        for row in rows
    )
    content = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<office:document-content xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
        'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" '
        'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" office:version="1.2">'
        f'<office:body><office:spreadsheet><table:table table:name="S1">{cells}'
        "</table:table></office:spreadsheet></office:body></office:document-content>"
    )
    manifest = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<manifest:manifest xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0">'
        '<manifest:file-entry manifest:full-path="/" '
        'manifest:media-type="application/vnd.oasis.opendocument.spreadsheet"/>'
        '<manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml"/>'
        "</manifest:manifest>"
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(
            "mimetype", "application/vnd.oasis.opendocument.spreadsheet", zipfile.ZIP_STORED
        )
        archive.writestr("META-INF/manifest.xml", manifest)
        archive.writestr("content.xml", content)
    return buffer.getvalue()


def test_each_text_format_reads(root: Path) -> None:
    """CSV, Parquet, JSON and NDJSON (also as .jsonl) each read into the same rows."""
    expected = pl.DataFrame({"id": [1, 2], "name": ["a", "b"]})
    buffer = io.BytesIO()
    expected.write_parquet(buffer)
    _write(root / "a.csv", b"id,name\n1,a\n2,b\n")
    _write(root / "a.parquet", buffer.getvalue())
    _write(root / "a.json", b'[{"id": 1, "name": "a"}, {"id": 2, "name": "b"}]')
    _write(root / "a.ndjson", b'{"id": 1, "name": "a"}\n{"id": 2, "name": "b"}\n')
    _write(root / "a.jsonl", b'{"id": 1, "name": "a"}\n{"id": 2, "name": "b"}\n')

    for name in ("a.csv", "a.parquet", "a.json", "a.ndjson", "a.jsonl"):
        table = files.read("exports", name)
        assert isinstance(table, pa.Table)
        assert table.to_pylist() == expected.to_dicts(), name
        assert table.schema == expected.to_arrow().schema, name


def test_a_sheet_and_a_header_row_are_picked(root: Path) -> None:
    """`sheet="Q3"` picks the sheet; `header_row=3` reads the names from the third row."""
    frame = pl.DataFrame({"id": [1, 2], "name": ["a", "b"]})
    _write(root / "book.xlsx", _xlsx(frame, "Q3", position="A3"))
    _write(root / "book.ods", _ods([["id", "name"], ["1", "a"]]))

    table = files.read("exports", "book.xlsx", sheet="Q3", header_row=3)
    sheet = files.read("exports", "book.ods")

    assert table.to_pylist() == frame.to_dicts()
    assert sheet.column_names == ["id", "name"]
    assert sheet.num_rows == 1


def test_a_sheet_that_does_not_exist_names_the_file(root: Path) -> None:
    """A missing sheet is the file's problem, named with the file."""
    _write(root / "book.xlsx", _xlsx(pl.DataFrame({"id": [1]}), "Q3"))

    with pytest.raises(SourceError, match=r"`exports/book\.xlsx`: .*'Q4'"):
        files.read("exports", "book.xlsx", sheet="Q4")


def test_a_bad_value_names_the_file_the_column_and_the_problem(root: Path) -> None:
    """A value that does not fit `schema=` names file, column and value; not polars' advice."""
    _write(root / "a.csv", b"id,v\n1,2\n2,3\n3,abc\n")

    with pytest.raises(SourceError) as caught:
        files.read("exports", "a.csv", schema={"v": pl.Int64})

    assert caught.value.connection == "exports"
    message = str(caught.value)
    assert message.startswith("`exports/a.csv`: ")
    assert "`abc`" in message
    assert "'v'" in message
    assert "pass schema= with the column's type" in message
    assert "ignore_errors" not in message


def test_a_column_schema_names_must_be_in_the_file(root: Path) -> None:
    """A column `schema=` names that the file lacks is refused, naming both."""
    _write(root / "a.csv", b"id\n1\n")

    with pytest.raises(SourceError, match=r"`exports/a\.csv` has no column 'when'"):
        files.read("exports", "a.csv", schema={"when": pl.Datetime})


def test_an_unknown_extension_asks_for_format(root: Path) -> None:
    """Without `format=`, an extension that is no format is refused, listing them."""
    _write(root / "a.dat", b"id\n1\n")

    with pytest.raises(IngestError) as caught:
        files.read("exports", "a.dat")
    assert str(caught.value) == (
        "cannot tell the format of `exports/a.dat`; pass format= (csv, parquet, json, ndjson, "
        "xlsx, xlsm, xlsb, xls, ods)"
    )
    assert files.read("exports", "a.dat", format="csv").num_rows == 1


def test_sheet_and_header_row_are_refused_where_they_mean_nothing(root: Path) -> None:
    """`sheet=` on a CSV file and `header_row=` on JSON are mistakes, not ignored."""
    _write(root / "a.csv", b"id\n1\n")
    _write(root / "a.json", b'[{"id": 1}]')

    with pytest.raises(IngestError, match="sheet= applies to spreadsheets"):
        files.read("exports", "a.csv", sheet="Q3")
    with pytest.raises(IngestError, match="header_row= applies to CSV files and spreadsheets"):
        files.read("exports", "a.json", header_row=2)


def test_several_files_combine_and_fill_missing_columns(root: Path) -> None:
    """Files combine by column name; a column one file lacks is null in its rows."""
    _write(root / "a.csv", b"id,name\n1,a\n")
    _write(root / "b.csv", b"id,amount\n2,1.5\n")

    table = files.read("exports", "*.csv")

    assert table.to_pylist() == [
        {"id": 1, "name": "a", "amount": None},
        {"id": 2, "name": None, "amount": 1.5},
    ]


def test_a_column_that_does_not_fit_names_the_file_and_the_column(root: Path) -> None:
    """Types with no common type in two files: the later file and the column are named."""
    _write(root / "a.ndjson", b'{"id": 1, "tags": 1}\n')
    _write(root / "b.ndjson", b'{"id": 2, "tags": [1, 2]}\n')

    with pytest.raises(
        SourceError,
        match=(
            r"column 'tags' is Int64 in `exports/a\.ndjson`, "
            r"List\(Int64\) in `exports/b\.ndjson`"
        ),
    ):
        files.read("exports", "*.ndjson")


def test_since_none_reads_every_file_and_adds_source_modified(root: Path) -> None:
    """`since=None` (a first run) reads all files and adds each file's time, UTC."""
    first = dt.datetime(2026, 10, 1, tzinfo=_UTC)
    _write(root / "a.csv", b"id\n1\n", first)
    _write(root / "b.csv", b"id\n2\n", first + dt.timedelta(days=1))

    table = files.read("exports", "*.csv", since=None)

    assert table.schema.field("_source_modified").type == pa.timestamp("us", tz="UTC")
    assert table.column("_source_modified").to_pylist() == [first, first + dt.timedelta(days=1)]


def test_since_reads_only_files_modified_strictly_after_it(root: Path) -> None:
    """A file modified at the watermark is not read again; a naive `since` is UTC."""
    mark = dt.datetime(2026, 10, 1, 12, tzinfo=_UTC)
    _write(root / "old.csv", b"id\n1\n", mark - dt.timedelta(seconds=1))
    _write(root / "same.csv", b"id\n2\n", mark)
    _write(root / "new.csv", b"id\n3\n", mark + dt.timedelta(microseconds=1))

    aware = files.read("exports", "*.csv", since=mark)
    naive = files.read("exports", "*.csv", since=mark.replace(tzinfo=None))

    assert aware.column("id").to_pylist() == naive.column("id").to_pylist() == [3]


def test_since_from_a_date_in_the_name(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """`modified_from` reads the name's date (midnight UTC); a name that does not fit is skipped."""
    _write(root / "export-2026-10-01.csv", b"id\n1\n")
    _write(root / "export-2026-10-02.csv", b"id\n2\n")
    _write(root / "export-latest.csv", b"id\n3\n")

    table = files.read(
        "exports",
        "export-*.csv",
        since=dt.datetime(2026, 10, 1, tzinfo=_UTC),
        modified_from="export-%Y-%m-%d.csv",
    )

    assert table.column("id").to_pylist() == [2]
    assert table.column("_source_modified").to_pylist() == [dt.datetime(2026, 10, 2, tzinfo=_UTC)]
    assert "skipped 'export-latest.csv', whose name does not fit" in capsys.readouterr().err


def test_modified_from_without_since_is_refused(root: Path) -> None:
    """A name pattern only means something with `since=`."""
    with pytest.raises(IngestError, match="modified_from= applies only with since=") as caught:
        files.read("exports", "*.csv", modified_from="export-%Y-%m-%d.csv")
    # A mistake in the asset's call is no problem of the source: it names no connection.
    assert caught.value.connection is None


def test_since_takes_a_datetime_or_none(root: Path) -> None:
    """A date or a number as `since=` names what to pass instead."""
    with pytest.raises(IngestError, match="since= takes a datetime or None, not date"):
        files.read("exports", "*.csv", since=dt.date(2026, 10, 1))  # ty: ignore[invalid-argument-type]


def test_files_read_with_no_new_file_returns_an_empty_table(root: Path) -> None:
    """Review Focus 2: nothing new → zero rows; `schema=` columns plus `_source_modified`."""
    _write(root / "a.csv", b"id\n1\n", dt.datetime(2026, 10, 1, tzinfo=_UTC))
    later = dt.datetime(2026, 10, 2, tzinfo=_UTC)

    bare = files.read("exports", "*.csv", since=later)
    typed = files.read("exports", "*.csv", since=later, schema={"id": pl.Int64})
    nothing = files.read("exports", "*.parquet")

    assert (bare.num_rows, bare.num_columns) == (0, 0)
    assert nothing.num_columns == 0
    assert typed.num_rows == 0
    assert typed.schema == pa.schema(
        [("id", pa.int64()), ("_source_modified", pa.timestamp("us", tz="UTC"))]
    )


def test_one_file_over_max_file_bytes_names_the_cap(root: Path) -> None:
    """A file over `max_file_bytes` stops the read, naming the connection, file and cap."""
    _write(root / "a.csv", b"id\n1\n2\n")

    with pytest.raises(
        CapExceeded, match=r"`exports`: 'a\.csv' is 7 bytes, more than max_file_bytes \(6\)"
    ):
        files.read("exports", "*.csv", max_file_bytes=6)


def test_the_sum_over_max_total_bytes_names_how_to_narrow(root: Path) -> None:
    """Files that together pass `max_total_bytes` stop the read, naming pattern and `since`."""
    _write(root / "a.csv", b"id\n1\n")
    _write(root / "b.csv", b"id\n2\n")

    with pytest.raises(CapExceeded) as caught:
        files.read("exports", "*.csv", max_total_bytes=9)
    assert caught.value.connection == "exports"
    assert str(caught.value) == (
        "`exports`: the files matching '*.csv' hold more than max_total_bytes (9); narrow the "
        "pattern or pass since= to read fewer files"
    )


def test_more_files_than_max_files_names_the_cap(root: Path) -> None:
    """More matches than `max_files` stop the read before any file is read."""
    for name in ("a", "b", "c"):
        _write(root / f"{name}.csv", b"id\n1\n")

    with pytest.raises(
        CapExceeded, match=r"`exports`: the pattern '\*\.csv' matches more than max_files \(2\)"
    ):
        files.read("exports", "*.csv", max_files=2)


def test_a_link_is_skipped_with_a_line_on_stderr(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A symbolic link below the root is not read; standard error names it."""
    _write(root / "a.csv", b"id\n1\n")
    (root / "b.csv").symlink_to(root / "a.csv")

    assert files.read("exports", "*.csv").num_rows == 1
    assert "`exports`: skipped 'b.csv' (a symbolic link" in capsys.readouterr().err


def test_a_refused_pattern_names_the_connection(root: Path) -> None:
    """`..` in a pattern is refused before any open, naming the connection."""
    with pytest.raises(DirectoryError, match=r"^`exports`: the pattern '\.\./x' must be relative"):
        files.read("exports", "../x")


def test_a_missing_root_gives_the_fixed_root_text(root: Path) -> None:
    """A root the worker does not have: the spec's root text, with names filled in."""
    root.rename(root.parent / "elsewhere")
    root.parent.rename(root.parent.parent / "gone")

    with pytest.raises(RootUnavailable) as caught:
        files.read("exports", "*.csv")
    assert str(caught.value) == (
        "`exports` names ingestion root `shared`, which this worker does not have. Set it in "
        "`LAKANA_LAUNCHER__INGESTION_ROOTS` (Docker runner) or `LAKANA_RUN__INGESTION_ROOTS` "
        "(local runner)."
    )


def test_another_kind_names_the_helper_that_reads_it(root: Path) -> None:
    """A database connection is refused, naming `sql.read`."""
    with pytest.raises(IngestError) as caught:
        files.read("crm-db", "*.csv")
    assert str(caught.value) == (
        "files.read reads http, s3, gcs, azure and directory connections; `crm-db` is "
        "postgresql: use sql.read"
    )
    assert isinstance(caught.value, ConnectionSetupError)
    assert caught.value.connection == "crm-db"


def test_files_list_returns_name_size_and_modified(root: Path) -> None:
    """`files.list` reads nothing: name, size and modified per matching file."""
    when = dt.datetime(2026, 10, 1, 8, tzinfo=_UTC)
    _write(root / "a.csv", b"id\n1\n", when)
    (root / "sub").mkdir()
    _write(root / "sub" / "b.csv", b"id\n22\n", when)

    table = files.list("exports", "**/*.csv")

    assert table.schema == pa.schema(
        [("name", pa.string()), ("size", pa.int64()), ("modified", pa.timestamp("us", tz="UTC"))]
    )
    assert table.to_pylist() == [
        {"name": "a.csv", "size": 5, "modified": when},
        {"name": "sub/b.csv", "size": 6, "modified": when},
    ]


def test_a_format_that_is_no_format_is_refused_listing_them(root: Path) -> None:
    """`format="xml"` is refused, naming the formats that are read."""
    _write(root / "a.csv", b"id\n1\n")

    with pytest.raises(IngestError, match=r"format='xml' is not a format files\.read reads \(csv,"):
        files.read("exports", "a.csv", format="xml")


def test_a_negative_header_row_is_refused(root: Path) -> None:
    """`header_row` counts from 1, or is 0 for none; below that is a mistake."""
    _write(root / "a.csv", b"id\n1\n")

    with pytest.raises(IngestError, match=r"header_row= is the 1-based row"):
        files.read("exports", "a.csv", header_row=-1)


def test_unset_has_a_readable_repr() -> None:
    """The sentinel prints as `UNSET` in signatures and messages."""
    assert repr(files.UNSET) == "UNSET"


def test_a_task_description_without_a_root_path_names_the_connection(root: Path) -> None:
    """Routing without `root_dir` is a launcher mistake the message names."""
    state = context.current()
    context._set(
        context._TaskState(
            client=state.client,
            environment=state.environment,
            asset=state.asset,
            declared=state.declared,
            connections={"exports": {"kind": "directory", "root": "shared"}},
        )
    )

    with pytest.raises(IngestError, match=r"no ingestion root for `exports`"):
        files.read("exports", "*.csv")


def test_a_source_without_a_time_is_refused_with_since_and_mtime(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A source that does not know a file's time cannot serve `since=` by mtime."""
    from lakana.ingest import _directory

    class _NoTimes:
        def list(self, pattern: str, max_files: int) -> _directory.Listing:
            return _directory.Listing([_directory.FileEntry("a.csv", 3, None)], [])

        def read(self, path: str, max_bytes: int) -> bytes:
            return b"id\n"

        def close(self) -> None:
            pass

    monkeypatch.setattr(files, "_source", lambda conn: _NoTimes())

    with pytest.raises(
        IngestError, match=r"does not say when 'a\.csv' was modified; pass modified_from="
    ):
        files.read("exports", "*.csv", since=None)


def test_a_conflict_in_a_later_file_is_found_after_files_that_fit() -> None:
    """Files that fit are merged on the way; the one that does not is named."""
    from lakana.ingest import _formats

    frames = [
        pl.DataFrame({"x": [1]}),
        pl.DataFrame({"x": [2], "z": ["a"]}),
        pl.DataFrame({"x": [[3, 4]]}),
    ]

    with pytest.raises(
        SourceError, match=r"column 'x' is Int64 in `a\.csv`, `b\.csv`, List\(Int64\) in `c\.csv`"
    ):
        _formats.combine(frames, ["a.csv", "b.csv", "c.csv"])


@pytest.mark.parametrize("name", ["a.json", "a.ndjson", "a.parquet", "a.xlsx", "a.csv"])
def test_a_schema_column_the_file_lacks_is_refused_in_every_format(root: Path, name: str) -> None:
    """The promised message, on every format: file and column named."""
    frame = pl.DataFrame({"id": [1]})
    if name.endswith(".json"):
        data = frame.write_json().encode()
    elif name.endswith(".ndjson"):
        data = frame.write_ndjson().encode()
    elif name.endswith(".parquet"):
        buffer = io.BytesIO()
        frame.write_parquet(buffer)
        data = buffer.getvalue()
    elif name.endswith(".xlsx"):
        data = _xlsx(frame, "Sheet1")
    else:
        data = b"id\n1\n"
    _write(root / name, data)

    with pytest.raises(SourceError) as caught:
        files.read("exports", name, schema={"when": pl.Datetime})
    assert str(caught.value) == f"`exports/{name}` has no column 'when', which schema= names"


@pytest.mark.parametrize(
    "order",
    [("date", "int", "dec"), ("date", "dec", "int")],
    ids=["date-int-decimal", "date-decimal-int"],
)
def test_types_that_only_fit_in_one_file_order_are_refused_in_every_order(order: str) -> None:
    """File order never decides whether a column is silently coerced."""
    from lakana.ingest import _formats

    kinds = {
        "date": pl.DataFrame({"x": [dt.date(2020, 1, 1)]}),
        "int": pl.DataFrame({"x": [1]}),
        "dec": pl.DataFrame({"x": [1]}).cast({"x": pl.Decimal(10, 2)}),
    }

    with pytest.raises(SourceError, match=r"column 'x'.*schema=") as caught:
        _formats.combine([kinds[k] for k in order], [f"{k}.csv" for k in order])
    assert "`" in str(caught.value)


def test_files_that_cannot_be_combined_are_named_with_their_types() -> None:
    """When no single pair is to blame the message lists each file's type."""
    from lakana.ingest import _formats

    frames = [
        pl.DataFrame({"x": [dt.date(2020, 1, 1)]}),
        pl.DataFrame({"x": [1]}),
        pl.DataFrame({"x": [1]}).cast({"x": pl.Decimal(10, 2)}),
    ]

    with pytest.raises(SourceError) as caught:
        _formats.combine(frames, ["a.csv", "b.csv", "c.csv"])
    message = str(caught.value)
    assert "`a.csv`" in message
    assert "`c.csv`" in message
    assert "pass schema=" in message


@pytest.mark.parametrize("argument", ["max_files", "max_file_bytes", "max_total_bytes", "max_rows"])
@pytest.mark.parametrize("value", [0, -1, 1.5, True, "10"])
def test_a_cap_must_be_a_positive_whole_number(root: Path, argument: str, value: object) -> None:
    """A zero or negative cap would disable or break the check; it is refused."""
    _write(root / "a.csv", b"id\n1\n")

    with pytest.raises(IngestError, match=rf"{argument}= must be a positive whole number"):
        files.read("exports", "*.csv", **{argument: value})  # ty: ignore[invalid-argument-type]
    with pytest.raises(IngestError, match=r"max_files= must be a positive whole number"):
        files.list("exports", "*.csv", max_files=0)


def test_a_schema_value_that_is_no_polars_type_names_the_column(root: Path) -> None:
    """`schema={"id": "int"}` says what `schema=` takes, naming the column and the value."""
    _write(root / "a.csv", b"id\n1\n")

    with pytest.raises(IngestError) as caught:
        files.read("exports", "a.csv", schema={"id": "int"})
    assert str(caught.value) == (
        "schema= maps a column to a Polars type such as pl.Int64; 'id' has 'int'"
    )
    assert files.read("exports", "a.csv", schema={"id": pl.Int64()}).num_rows == 1


def test_a_tcp_connection_is_told_to_use_connections_get(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A kind no helper reads points to the team's own driver."""
    from types import SimpleNamespace

    monkeypatch.setattr(files, "fetch", lambda name: SimpleNamespace(name=name, kind="tcp"))

    with pytest.raises(IngestError) as caught:
        files.read("store", "*.csv")
    assert str(caught.value) == (
        "files.read reads http, s3, gcs, azure and directory connections; `store` is tcp: "
        "use connections.get with the team's own driver"
    )


def test_a_newline_in_a_file_name_cannot_forge_a_line_in_a_message(root: Path) -> None:
    """Control characters in a name are written as escapes in every message."""
    _write(root / "a\n[ERROR] forged.dat", b"id\n1\n")

    with pytest.raises(IngestError) as caught:
        files.read("exports", "*.dat")
    assert "\n" not in str(caught.value)
    assert "a\\x0a[ERROR] forged.dat" in str(caught.value)

    _write(root / "b\nforged.csv", b"id\n1\n1,2,3,\x00\n")
    with pytest.raises(SourceError) as parse_caught:
        files.read("exports", "b*.csv", schema={"zzz": pl.Int64})
    assert "\n" not in str(parse_caught.value)


def test_the_total_cap_is_checked_against_sizes_before_any_file_is_read(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A file that would push the sum past the cap is refused before it is read."""
    _write(root / "a.csv", b"id\n1\n")
    _write(root / "b.csv", b"id\n2\n")
    reads: list[str] = []
    real = files._DirectorySource.read

    def counting(self: object, path: str, max_bytes: int) -> bytes:
        reads.append(path)
        return real(self, path, max_bytes)  # ty: ignore[invalid-argument-type]

    monkeypatch.setattr(files._DirectorySource, "read", counting)

    with pytest.raises(CapExceeded, match="hold more than max_total_bytes"):
        files.read("exports", "*.csv", max_total_bytes=8)
    assert reads == []


def test_a_file_that_cannot_be_read_at_all_keeps_the_readers_message_with_a_schema(
    root: Path,
) -> None:
    """With `schema=`, a file that is no JSON says so; it is not mistaken for a missing column."""
    _write(root / "a.json", b"this is not json")

    with pytest.raises(SourceError, match=r"`exports/a\.json`: .*check the file"):
        files.read("exports", "a.json", schema={"id": pl.Int64})


def test_a_failure_of_the_file_by_file_merge_is_still_a_source_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If polars refuses the merge of two files that pass the column checks, say so plainly."""
    from lakana.ingest import _formats

    real = pl.concat

    def failing(items: object, *, how: str) -> pl.DataFrame:
        if how == "diagonal_relaxed":
            raise pl.exceptions.SchemaError("no common type")
        return real(items, how=how)  # ty: ignore[invalid-argument-type]

    monkeypatch.setattr(pl, "concat", failing)
    frames = [pl.DataFrame({"x": [1]}), pl.DataFrame({"x": [2]}), pl.DataFrame({"x": [3]})]

    with pytest.raises(
        SourceError, match=r"the files cannot be combined: no common type; pass schema="
    ):
        _formats.combine(frames, ["a.csv", "b.csv", "c.csv"])


def test_a_file_that_grows_after_listing_still_counts_toward_the_total(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The listing's size passes the pre-check; what is really read is counted too."""
    _write(root / "a.csv", b"id\n1\n")
    monkeypatch.setattr(files._DirectorySource, "read", lambda self, path, max_bytes: b"x" * 20)

    with pytest.raises(CapExceeded, match="hold more than max_total_bytes"):
        files.read("exports", "*.csv", max_total_bytes=8)


def test_what_is_wrong_with_the_files_themselves_is_never_retried(root: Path) -> None:
    """A type conflict, a missing schema column, a bad schema value or an unparsable file.

    Each fails every attempt: `FileShapeError`, `retryable = False`, still a `SourceError`.
    """
    from lakana.ingest import FileShapeError, _formats

    assert issubclass(FileShapeError, SourceError)
    assert SourceError.retryable is None
    _write(root / "a.csv", b"id\n1\n")
    _write(root / "bad.json", b"this is not json")
    conflict = [pl.DataFrame({"x": [1]}), pl.DataFrame({"x": [[1]]})]
    cases = [
        lambda: files.read("exports", "a.csv", schema={"when": pl.Datetime}),
        lambda: files.read("exports", "a.csv", schema={"id": "int"}),
        lambda: files.read("exports", "bad.json"),
        lambda: _formats.combine(conflict, ["a", "b"]),
    ]
    for case in cases:
        with pytest.raises(FileShapeError) as caught:
            case()
        assert caught.value.retryable is False


def test_an_io_error_keeps_its_retry_type_through_files_read(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """EIO on a file is `DirectoryIOError` (`retryable = None`), named after the connection."""
    _write(root / "a.csv", b"id\n1\n")
    real = os.open

    def failing(path: str, *args: object, **kwargs: object) -> int:
        if path == "a.csv" and kwargs.get("dir_fd") is not None:
            raise OSError(5, "Input/output error")
        return real(path, *args, **kwargs)  # ty: ignore[invalid-argument-type]

    monkeypatch.setattr(os, "open", failing)

    with pytest.raises(DirectoryError) as caught:
        files.read("exports", "*.csv")
    assert type(caught.value) is DirectoryIOError
    assert caught.value.retryable is None
    assert str(caught.value).startswith("`exports`: ")


def test_max_files_counts_the_files_that_will_be_read_not_the_listing(root: Path) -> None:
    """Many old files and a few new ones: with `since`, only the new ones count."""
    old = dt.datetime(2020, 1, 1, tzinfo=_UTC)
    for number in range(12):
        _write(root / f"old{number:02}.csv", b"id\n1\n", old)
    _write(root / "new1.csv", b"id\n2\n", dt.datetime(2026, 10, 1, tzinfo=_UTC))
    _write(root / "new2.csv", b"id\n3\n", dt.datetime(2026, 10, 2, tzinfo=_UTC))
    since = dt.datetime(2026, 1, 1, tzinfo=_UTC)

    table = files.read("exports", "*.csv", since=since, max_files=3)

    assert table.column("id").to_pylist() == [2, 3]
    with pytest.raises(CapExceeded) as caught:
        files.read("exports", "*.csv", since=since, max_files=1)
    assert "more than max_files (1)" in str(caught.value)
    assert "pass since=" not in str(caught.value)
    with pytest.raises(CapExceeded, match=r"narrow the pattern or pass since="):
        files.read("exports", "*.csv", max_files=3)


def test_a_workbook_without_a_worksheet_is_a_file_shape_error(root: Path) -> None:
    """A workbook that lists no sheet names the file and says what to do."""
    from lakana.ingest import FileShapeError

    source = zipfile.ZipFile(io.BytesIO(_xlsx(pl.DataFrame({"id": [1]}), "Sheet1")))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as target:
        for item in source.infolist():
            data = source.read(item.filename)
            if item.filename == "xl/workbook.xml":
                import re

                data = re.sub(rb"<sheets>.*</sheets>", b"<sheets/>", data, flags=re.S)
            target.writestr(item, data)
    _write(root / "empty.xlsx", buffer.getvalue())

    with pytest.raises(FileShapeError, match=r"`exports/empty\.xlsx`: .*check the file"):
        files.read("exports", "empty.xlsx")


def test_a_reader_that_panics_is_a_file_shape_error_but_an_interrupt_passes(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Anything a reader raises is the file's fault, except a request to stop."""
    from lakana.ingest import FileShapeError

    _write(root / "a.csv", b"id\n1\n")

    class Panic(BaseException):  # stands in for pyo3's PanicException
        pass

    for failure in (Panic("boom"), IndexError("list index out of range")):

        def fail(*args: object, failure: BaseException = failure, **kwargs: object) -> None:
            raise failure

        with monkeypatch.context() as patch:
            patch.setattr(pl, "read_csv", fail)
            with pytest.raises(FileShapeError, match=r"`exports/a\.csv`: "):
                files.read("exports", "a.csv")

    def stop(*args: object, **kwargs: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(pl, "read_csv", stop)
    with pytest.raises(KeyboardInterrupt):
        files.read("exports", "a.csv")


def test_a_missing_path_gets_a_next_step(root: Path) -> None:
    """A base that does not exist says where to look and what to do."""
    root.rename(root.parent / "moved")

    with pytest.raises(DirectoryError) as caught:
        files.read("exports", "*.csv")
    assert "'in' does not exist" in str(caught.value)
    assert "check the connection's path with `lakana connection show`" in str(caught.value)


def test_control_characters_in_a_cell_are_escaped_in_the_message(root: Path) -> None:
    """An escape sequence or a bidi override in a bad value never reaches a log raw."""
    _write(root / "a.csv", "x\nab\x1b[31mRED‮\n".encode())

    with pytest.raises(SourceError) as caught:
        files.read("exports", "a.csv", schema={"x": pl.Int64})
    message = str(caught.value)
    assert "\x1b" not in message
    assert "‮" not in message
    assert "\\x1b" in message


def test_a_small_workbook_that_unpacks_past_the_caps_is_refused_before_it_is_parsed(
    root: Path,
) -> None:
    """A zip bomb of a workbook: the unpacked size counts against both byte caps."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("xl/worksheets/sheet1.xml", b"a" * 5_000_000)
    _write(root / "bomb.xlsx", buffer.getvalue())
    assert len(buffer.getvalue()) < 20_000

    with pytest.raises(CapExceeded) as caught:
        files.read("exports", "bomb.xlsx", max_file_bytes=1_000_000)
    assert f"`exports/bomb.xlsx` ({len(buffer.getvalue())} bytes as a file)" in str(caught.value)
    assert "unpacks to more than max_file_bytes (1000000)" in str(caught.value)
    with pytest.raises(CapExceeded, match=r"unpacks to 5000000 bytes.*max_total_bytes \(1000000\)"):
        files.read("exports", "bomb.xlsx", max_total_bytes=1_000_000)


def test_a_file_that_is_no_zip_is_left_to_the_reader(root: Path) -> None:
    """A `.xlsx` that is not a zip gets the reader's error, not a size error."""
    from lakana.ingest import FileShapeError

    _write(root / "a.xlsx", b"not a zip")

    with pytest.raises(FileShapeError):
        files.read("exports", "a.xlsx")


def test_a_workbook_whose_directory_lies_is_still_stopped_by_its_real_size(root: Path) -> None:
    """The central directory says 1 byte; the stream inflates to 60 MB. Memory stays small."""
    import struct
    import tracemalloc

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("xl/worksheets/sheet1.xml", b"a" * 60_000_000)
        archive.writestr("xl/other.xml", b"b" * 100)
    raw = bytearray(buffer.getvalue())
    start = 0
    while (found := raw.find(b"PK\x01\x02", start)) != -1:
        struct.pack_into("<L", raw, found + 24, 1)  # the entry's declared uncompressed size
        start = found + 4
    _write(root / "lie.xlsx", bytes(raw))

    tracemalloc.start()
    try:
        with pytest.raises(CapExceeded, match=r"unpacks to more than max_file_bytes \(1000000\)"):
            files.read("exports", "lie.xlsx", max_file_bytes=1_000_000)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 8_000_000


def test_a_stored_entry_and_an_entry_that_cannot_be_inflated_are_handled(root: Path) -> None:
    """Stored entries count their size; a broken deflate stream is left to the reader."""
    from lakana.ingest import FileShapeError, _formats

    stored = io.BytesIO()
    with zipfile.ZipFile(stored, "w", zipfile.ZIP_STORED) as archive:
        archive.writestr("a.xml", b"x" * 500)
    assert _formats.unpacked_size(stored.getvalue(), 10_000) == (500, False)
    assert _formats.unpacked_size(stored.getvalue(), 100) == (500, True)

    broken = io.BytesIO()
    with zipfile.ZipFile(broken, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("a.xml", b"y" * 1000)
    raw = bytearray(broken.getvalue())
    raw[40:60] = b"\xff" * 20  # inside the deflate stream
    assert _formats.unpacked_size(bytes(raw), 10_000) is None
    _write(root / "broken.xlsx", bytes(raw))
    with pytest.raises(FileShapeError):
        files.read("exports", "broken.xlsx")


def test_a_resource_error_and_a_foreign_import_error_are_not_blamed_on_the_file(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """MemoryError, RecursionError and an ImportError that is not the engine's pass unchanged."""
    _write(root / "a.csv", b"id\n1\n")
    for failure in (MemoryError(), RecursionError(), ImportError("no module named foo")):

        def fail(*args: object, failure: BaseException = failure, **kwargs: object) -> None:
            raise failure

        with monkeypatch.context() as patch:
            patch.setattr(pl, "read_csv", fail)
            with pytest.raises(type(failure)):
                files.read("exports", "a.csv")


def _pq(frame: pl.DataFrame) -> bytes:
    """Write a frame as Parquet bytes.

    Parameters
    ----------
    frame
        The rows.

    Returns
    -------
    bytes
        The file.
    """
    buffer = io.BytesIO()
    frame.write_parquet(buffer)
    return buffer.getvalue()


@pytest.mark.parametrize("order", ["date-first", "int-first"])
def test_a_date_and_an_integer_are_never_merged_into_day_numbers(root: Path, order: str) -> None:
    """Date in one file, a plain number in another: refused in both orders, both files named."""
    from lakana.ingest import FileShapeError

    dates = _pq(pl.DataFrame({"d": [dt.date(2026, 1, 1)]}))
    ints = _pq(pl.DataFrame({"d": [7]}))
    first, second = (dates, ints) if order == "date-first" else (ints, dates)
    _write(root / "a.parquet", first)
    _write(root / "b.parquet", second)

    with pytest.raises(FileShapeError) as caught:
        files.read("exports", "*.parquet")
    message = str(caught.value)
    assert "column 'd'" in message
    assert "`exports/a.parquet`" in message
    assert "`exports/b.parquet`" in message
    assert "Date" in message
    assert "Int64" in message
    assert "pass schema=" in message


@pytest.mark.parametrize(
    ("left", "right"),
    [
        (pl.DataFrame({"x": ["1"]}), pl.DataFrame({"x": [1]})),
        (pl.DataFrame({"x": [1]}), pl.DataFrame({"x": [1.5]})),
        (
            pl.DataFrame({"x": [dt.date(2026, 1, 1)]}),
            pl.DataFrame({"x": [dt.datetime(2026, 1, 1)]}),
        ),
        (pl.DataFrame({"x": [True]}), pl.DataFrame({"x": [1]})),
        (pl.DataFrame({"x": [1]}).cast(pl.UInt8), pl.DataFrame({"x": [1]})),
    ],
    ids=["string-number", "int-float", "date-datetime", "bool-int", "unsigned-signed"],
)
def test_other_mixed_types_are_refused(left: pl.DataFrame, right: pl.DataFrame) -> None:
    """Anything beyond the allowed widenings needs `schema=`."""
    from lakana.ingest import FileShapeError, _formats

    for frames in ([left, right], [right, left]):
        with pytest.raises(FileShapeError, match=r"column 'x' is .*pass schema="):
            _formats.combine(frames, ["a", "b"])


def test_the_allowed_widenings_still_combine() -> None:
    """Signed integers widen to the widest, floats to Float64, and an all-null column adapts."""
    from lakana.ingest import _formats

    ints = _formats.combine(
        [pl.DataFrame({"x": [1]}).cast(pl.Int8), pl.DataFrame({"x": [2]}).cast(pl.Int32)],
        ["a", "b"],
    )
    assert ints.schema["x"] == pl.Int32
    floats = _formats.combine(
        [pl.DataFrame({"x": [1.5]}).cast(pl.Float32), pl.DataFrame({"x": [2.5]})], ["a", "b"]
    )
    assert floats.schema["x"] == pl.Float64
    for nulls in (
        pl.DataFrame({"x": [None]}),
        pl.DataFrame({"x": [None]}, schema={"x": pl.String}),
    ):
        merged = _formats.combine([nulls, pl.DataFrame({"x": [3]})], ["a", "b"])
        assert merged.schema["x"] == pl.Int64
        assert merged["x"].to_list() == [None, 3]
        merged = _formats.combine([pl.DataFrame({"x": [3]}), nulls], ["a", "b"])
        assert merged["x"].to_list() == [3, None]
    same = _formats.combine([pl.DataFrame({"x": [1]}), pl.DataFrame({"x": [2]})], ["a", "b"])
    assert same["x"].to_list() == [1, 2]
    assert _formats.combine([pl.DataFrame({"x": [1]})], ["a"]).height == 1
    empty = pl.DataFrame({"x": [None]})
    assert _formats.combine([empty, empty], ["a", "b"])["x"].to_list() == [None, None]


def test_an_argument_error_is_not_retried(root: Path) -> None:
    """A wrong kind, format, sheet, cap, header row or pattern fails every attempt."""
    from lakana import runner
    from lakana.ingest import UsageError

    assert issubclass(UsageError, IngestError)
    _write(root / "a.csv", b"id\n1\n")
    _write(root / "a.dat", b"id\n1\n")
    cases = [
        lambda: files.read("crm-db", "*.csv"),
        lambda: files.read("exports", "a.dat"),
        lambda: files.read("exports", "a.csv", format="xml"),
        lambda: files.read("exports", "a.csv", sheet="s"),
        lambda: files.read("exports", "a.csv", header_row=-1),
        lambda: files.read("exports", "a.csv", max_files=0),
        lambda: files.list("exports", "a.csv", max_files=0),
        lambda: files.read("exports", "a.csv", modified_from="%Y"),
        lambda: files.read("exports", "a.csv", since="yesterday"),  # ty: ignore[invalid-argument-type]
        lambda: files.read("exports", "../x"),
        lambda: files.read("exports", ""),
    ]
    for case in cases:
        with pytest.raises(IngestError) as caught:
            case()
        assert isinstance(caught.value, (UsageError, DirectoryError)), caught.value
        assert caught.value.retryable is False
        assert runner._retryable("function", caught.value) is False


def test_max_rows_defaults_to_ten_million() -> None:
    """The default is about the most rows the server's 256 MiB append takes of a narrow table.

    docs/site/reference/ingest.md quotes it.
    """
    import inspect

    assert files.DEFAULT_MAX_ROWS == 10_000_000
    assert inspect.signature(files.read).parameters["max_rows"].default == files.DEFAULT_MAX_ROWS


def test_max_rows_counts_the_rows_of_every_file_and_names_the_cap(root: Path) -> None:
    """Over the files together: the message names the cap, the pattern and the next step."""
    _write(root / "a.csv", b"id\n1\n2\n3\n")
    _write(root / "b.csv", b"id\n4\n5\n6\n")

    assert files.read("exports", "*.csv", max_rows=6).num_rows == 6
    with pytest.raises(CapExceeded) as caught:
        files.read("exports", "*.csv", max_rows=5)
    assert str(caught.value) == (
        "`exports`: the files matching '*.csv' hold more than max_rows (5) rows; narrow the "
        "pattern, pass since= to read fewer files, or pass a larger max_rows"
    )
    with pytest.raises(CapExceeded) as since_caught:
        files.read("exports", "*.csv", max_rows=2, since=None)
    assert str(since_caught.value).endswith(
        "hold more than max_rows (2) rows; narrow the pattern or pass a larger max_rows"
    )
    assert since_caught.value.retryable is False


@pytest.mark.parametrize("name", ["a.csv", "a.parquet", "a.json", "a.ndjson", "a.xlsx", "a.ods"])
def test_max_rows_stops_each_format(root: Path, name: str) -> None:
    """Each reader stops after the cap: Parquet, CSV, NDJSON and sheets decode no further."""
    frame = pl.DataFrame({"id": ["1", "2", "3", "4"]})
    data = {
        "a.csv": b"id\n1\n2\n3\n4\n",
        "a.parquet": _pq(frame),
        "a.json": b'[{"id": "1"}, {"id": "2"}, {"id": "3"}, {"id": "4"}]',
        "a.ndjson": b'{"id": "1"}\n{"id": "2"}\n{"id": "3"}\n{"id": "4"}\n',
        "a.xlsx": _xlsx(frame, "S1"),
        "a.ods": _ods([["id"], ["1"], ["2"], ["3"], ["4"]]),
    }[name]
    _write(root / name, data)

    assert files.read("exports", name, max_rows=4).num_rows == 4
    with pytest.raises(CapExceeded, match=r"more than max_rows \(3\) rows"):
        files.read("exports", name, max_rows=3)


def test_parse_reads_at_most_max_rows() -> None:
    """`parse` itself returns no more rows than asked for, in every format."""
    assert _formats.parse(b"id\n1\n2\n3\n", name="x/a.csv", format="csv", max_rows=2).height == 2
    assert (
        _formats.parse(b'[{"a": 1}, {"a": 2}]', name="x/a", format="json", max_rows=1).height == 1
    )
    assert _formats.parse(b"id\n1\n2\n", name="x/a.csv", format="csv").height == 2
    sheet = _xlsx(pl.DataFrame({"id": [1, 2, 3]}), "S1")
    assert _formats.parse(sheet, name="x/a.xlsx", format="xlsx").height == 3


@pytest.mark.parametrize(
    ("data", "deeper"),
    [
        (b"[" * 100 + b"]" * 100, False),
        (b"[" * 101 + b"]" * 101, True),
        (b'{"a": "' + b"[" * 500 + b'"}', False),
        (b'{"a": "\\"' + b"[" * 500 + b'"}', False),
        (b'["\\\\", ' + b"[" * 101 + b"]" * 101 + b"]", True),
        (b'["' + b"[" * 500, False),
        (b'["' + b"[" * 500 + b"\\", False),
        (b"[]" * 1_000, False),
        (b'{"a": 1}\n' * 200, False),
        (b"", False),
    ],
    ids=[
        "at-the-limit",
        "past-the-limit",
        "brackets-in-a-string",
        "escaped-quote-in-a-string",
        "escaped-backslash-ends-the-string",
        "unterminated-string",
        "trailing-backslash",
        "wide-not-deep",
        "ndjson-lines",
        "empty",
    ],
)
def test_nested_deeper_counts_arrays_and_objects_outside_strings(data: bytes, deeper: bool) -> None:
    assert _formats.nested_deeper(data) is deeper


@pytest.mark.parametrize("format", ["json", "ndjson"])
def test_json_nested_deeper_than_the_limit_is_refused_before_polars(
    monkeypatch: pytest.MonkeyPatch, format: str
) -> None:
    """10,000 levels crash polars (a segfault): refused before it is called."""

    def never(*args: object, **kwargs: object) -> None:
        raise AssertionError("reached polars")

    monkeypatch.setattr(pl, "read_json", never)
    monkeypatch.setattr(pl, "read_ndjson", never)
    record = b'{"a": ' + b"[" * 10_000 + b"1" + b"]" * 10_000 + b"}"
    data = b"[" + record + b"]" if format == "json" else record + b"\n"

    with pytest.raises(_formats.FileShapeError) as caught:
        _formats.parse(data, name="exports/deep.json", format=format)

    assert str(caught.value) == (
        "`exports/deep.json`: nests arrays and objects deeper than 100 levels, which Lakana "
        "does not read; flatten the file at the source, or read it with connections.get and "
        "your own parser"
    )


def _compressed(kind: str, data: bytes) -> bytes:
    """Compress bytes as `kind`, the way a source might hand a file over.

    Parameters
    ----------
    kind
        ``gzip``, ``zlib``, ``zstd``, ``bzip2`` or ``xz``.
    data
        What to compress.

    Returns
    -------
    bytes
        The compressed bytes; for zstd without the standard library's module (before Python
        3.14), its magic number and the data, which is all the check reads.
    """
    import bz2
    import gzip
    import lzma
    import zlib

    if kind == "zstd":
        try:
            from compression import zstd  # ty: ignore[import-not-found]
        except ImportError:
            return b"\x28\xb5\x2f\xfd" + data
        return zstd.compress(data)
    compressors = {
        "gzip": gzip.compress,
        "zlib": zlib.compress,
        "bzip2": bz2.compress,
        "xz": lzma.compress,
    }
    return compressors[kind](data)


_BOMBS = {
    "json": b"[" + b'{"a": ' + b"[" * 200_000 + b"1" + b"]" * 200_000 + b"}]",
    "ndjson": b'{"a": ' + b"[" * 200_000 + b"1" + b"]" * 200_000 + b"}\n",
    "csv": b"a\n" + b"x" * 4_000_000 + b"\n",
}
"""Tiny once compressed: 200,000 levels crash polars, and the CSV value is 4 MB."""


@pytest.mark.parametrize("format", ["csv", "json", "ndjson"])
@pytest.mark.parametrize("kind", ["gzip", "zlib", "zstd", "bzip2", "xz"])
def test_a_compressed_text_file_is_refused_before_any_parser(
    monkeypatch: pytest.MonkeyPatch, format: str, kind: str
) -> None:
    """Polars inflates gzip, zlib and zstd by their magic: past the byte caps and the nesting check.

    A 437-byte gzip `.json` nested 200,000 deep crashed the task. Each kind is refused from its
    first bytes, before a parser runs, naming the file and what to do.
    """

    def never(*args: object, **kwargs: object) -> None:
        raise AssertionError("reached polars")

    for reader in ("read_csv", "read_json", "read_ndjson"):
        monkeypatch.setattr(pl, reader, never)
    data = _compressed(kind, _BOMBS[format])

    with pytest.raises(_formats.FileShapeError) as caught:
        _formats.parse(data, name=f"exports/a.{format}", format=format)

    assert str(caught.value) == (
        f"`exports/a.{format}`: is {kind}-compressed, and Lakana reads CSV, JSON and NDJSON "
        "files uncompressed only: decompress it at the source, or export it as Parquet"
    )


@pytest.mark.parametrize("format", ["csv", "json", "ndjson"])
def test_a_text_file_that_is_not_utf_8_is_refused_before_any_parser(
    monkeypatch: pytest.MonkeyPatch, format: str
) -> None:
    """Strict UTF-8 first, as `rest.read` decodes a page: nothing binary reaches polars."""

    def never(*args: object, **kwargs: object) -> None:
        raise AssertionError("reached polars")

    for reader in ("read_csv", "read_json", "read_ndjson"):
        monkeypatch.setattr(pl, reader, never)

    with pytest.raises(_formats.FileShapeError) as caught:
        _formats.parse(b"name\nJos\xe9\n", name=f"exports/a.{format}", format=format)

    assert str(caught.value) == (
        f"`exports/a.{format}`: is not UTF-8 text (byte 0xe9 at position 8); save or export "
        "it as UTF-8"
    )


@pytest.mark.parametrize(
    "data",
    [b"x,y\n1,2\n", b"\xef\xbb\xbfx,y\n1,2\n"],
    ids=["starts-with-x", "byte-order-mark"],
)
def test_a_csv_that_only_looks_compressed_is_read(data: bytes) -> None:
    """`x` is zlib's first byte: a header starting with it is text, and a BOM is fine.

    Only `x` followed by a zlib level byte (01, 5e, 9c, da) is taken for zlib, as polars itself
    takes it (polars reads `x^y` as an empty zlib stream).
    """
    frame = _formats.parse(data, name="exports/a.csv", format="csv")

    assert frame.height >= 1


@pytest.mark.parametrize("format", ["json", "ndjson"])
@pytest.mark.parametrize("encoding", ["utf-16-le", "utf-16", "utf-32"])
def test_json_in_another_encoding_than_utf_8_is_a_shape_error(format: str, encoding: str) -> None:
    """Polars reads UTF-8 only: a UTF-16 or UTF-32 file never reaches a parser that guesses."""
    text = '[{"a": 1}]' if format == "json" else '{"a": 1}\n'

    with pytest.raises(_formats.FileShapeError, match=r"`exports/a\.json`: "):
        _formats.parse(text.encode(encoding), name="exports/a.json", format=format)


_MARK = dt.datetime(2026, 11, 2, 12, tzinfo=_UTC)


def _record(*files: context.ReadFile, watermark: dt.datetime | None = _MARK) -> None:
    """Give the running task's state a record of files read and the target's watermark.

    Parameters
    ----------
    *files
        The files the target recorded as read.
    watermark
        The target's watermark.
    """
    state = context.current()
    state.recorded = frozenset(files)
    state.target_watermark = watermark


def _read(path: Path, modified: dt.datetime, connection: str = "exports") -> context.ReadFile:
    """Describe a written file as `files.read` records it.

    Parameters
    ----------
    path
        The file.
    modified
        Its time.
    connection
        Its connection.

    Returns
    -------
    ReadFile
        The file.
    """
    return context.ReadFile(connection, path.name, path.stat().st_size, modified)


def test_a_late_file_inside_the_lookback_is_read_once(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(root / "a.csv", b"id\n1\n", _MARK)
    _write(root / "late.csv", b"id\n2\n", _MARK - dt.timedelta(hours=3))
    _write(root / "old.csv", b"id\n3\n", _MARK - dt.timedelta(hours=25))
    _write(root / "new.csv", b"id\n4\n", _MARK + dt.timedelta(seconds=1))
    _record(_read(root / "a.csv", _MARK))

    table = files.read("exports", "*.csv", since=_MARK)

    assert sorted(table.column("id").to_pylist()) == [2, 4]
    assert capsys.readouterr().err.splitlines()[-1] == (
        "files.read: `exports`: 1 new file, 1 late file inside the 24 h lookback, 1 already read"
    )
    assert {f.name for f in context.current().files_read} == {"late.csv", "new.csv"}


def test_lookback_zero_reads_only_after_since(root: Path) -> None:
    _write(root / "late.csv", b"id\n2\n", _MARK - dt.timedelta(hours=3))
    _record(context.ReadFile("exports", "x.csv", 1, _MARK))
    assert files.read("exports", "*.csv", since=_MARK, lookback=dt.timedelta(0)).num_rows == 0


def test_the_same_name_with_a_new_time_or_size_is_a_new_file(root: Path) -> None:
    _write(root / "a.csv", b"id\n1\n", _MARK - dt.timedelta(hours=1))
    _write(root / "b.csv", b"id\n2\n", _MARK - dt.timedelta(hours=1))
    _record(
        context.ReadFile("exports", "a.csv", 5, _MARK - dt.timedelta(hours=2)),
        context.ReadFile("exports", "b.csv", 4, _MARK - dt.timedelta(hours=1)),
    )
    assert files.read("exports", "*.csv", since=_MARK).column("id").to_pylist() == [1, 2]


def test_a_connection_without_records_is_seeded_and_reports_its_window(root: Path) -> None:
    """Ruling 4: the first run after the upgrade reads nothing at or before the watermark."""
    _write(root / "before.csv", b"id\n1\n", _MARK - dt.timedelta(hours=1))
    _write(root / "month.csv", b"id\n2\n", _MARK - dt.timedelta(days=29))
    _write(root / "ancient.csv", b"id\n3\n", _MARK - dt.timedelta(days=31))
    _write(root / "new.csv", b"id\n4\n", _MARK + dt.timedelta(hours=1))
    _record(context.ReadFile("other", "x.csv", 1, _MARK))  # another connection's record

    table = files.read("exports", "*.csv", since=_MARK)

    assert table.column("id").to_pylist() == [4]
    # month.csv is taken as read but not recorded: only the call's 24 h window is.
    assert {f.name for f in context.current().files_read} == {"before.csv", "new.csv"}


def test_seeding_stops_at_an_earlier_since_so_a_late_file_is_still_read(root: Path) -> None:
    """I1: an asset with its own margin reads what it read before, and records it."""
    _write(root / "late.csv", b"id\n2\n", _MARK - dt.timedelta(minutes=30))
    _write(root / "before.csv", b"id\n1\n", _MARK - dt.timedelta(hours=2))
    _record()

    table = files.read("exports", "*.csv", since=_MARK - dt.timedelta(hours=1))

    assert table.column("id").to_pylist() == [2]
    assert {f.name for f in context.current().files_read} == {"before.csv", "late.csv"}


def test_the_window_never_starts_before_the_record_does(root: Path) -> None:
    """A file older than the worker's record (30 days before the watermark) is not read again."""
    _write(root / "pruned.csv", b"id\n1\n", _MARK - dt.timedelta(days=33))
    _write(root / "late.csv", b"id\n2\n", _MARK - dt.timedelta(days=29))
    _record(context.ReadFile("exports", "x.csv", 1, _MARK))

    table = files.read(
        "exports", "*.csv", since=_MARK - dt.timedelta(days=7), lookback=dt.timedelta(days=30)
    )

    assert table.column("id").to_pylist() == [2]


def test_seeding_treats_a_naive_watermark_as_utc(root: Path) -> None:
    """Review Focus 5."""
    _write(root / "before.csv", b"id\n1\n", _MARK - dt.timedelta(hours=1))
    _record(watermark=_MARK.replace(tzinfo=None))
    assert files.read("exports", "*.csv", since=_MARK).num_rows == 0


def test_without_a_record_from_the_worker_it_reads_as_before(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Ruling 9: an older worker, or a watermark that is no time."""
    _write(root / "late.csv", b"id\n2\n", _MARK - dt.timedelta(hours=3))
    assert files.read("exports", "*.csv", since=_MARK).num_rows == 0
    assert capsys.readouterr().err.splitlines()[-1] == (
        "files.read: `exports`: 0 new files, 0 already read"
    )


def test_since_none_reads_everything_and_reports_it(root: Path) -> None:
    _write(root / "a.csv", b"id\n1\n", _MARK)
    files.read("exports", "*.csv", since=None)
    assert [f.name for f in context.current().files_read] == ["a.csv"]
    assert context.files_read_payload() == (
        b'{"version": 1, "watermark": null}\n'
        b'{"connection": "exports", "name": "a.csv", "size": 5, "modified": "'
        + _MARK.isoformat().encode()
        + b'", "etag": null}\n'
    )


def test_since_none_reads_even_the_recorded_files(root: Path) -> None:
    """F4: `since=None` filters nothing; the record applies only with a time."""
    _write(root / "a.csv", b"id\n1\n", _MARK)
    _record(_read(root / "a.csv", _MARK))
    assert files.read("exports", "*.csv", since=None).column("id").to_pylist() == [1]


def test_without_since_nothing_is_reported(root: Path) -> None:
    _write(root / "a.csv", b"id\n1\n", _MARK)
    files.read("exports", "*.csv")
    assert context.files_read_payload() is None


def test_a_file_is_recorded_only_once_its_read_succeeded(root: Path) -> None:
    """F6: an asset that catches the error and returns rows anyway records no unread file."""
    _write(root / "a.csv", b"id\n1\n", _MARK + dt.timedelta(hours=1))
    _write(root / "b.csv", b"id\nx\n", _MARK + dt.timedelta(hours=2))
    _record(context.ReadFile("exports", "x.csv", 1, _MARK))
    with pytest.raises(FileShapeError):
        files.read("exports", "*.csv", since=_MARK, schema={"id": pl.Int64})
    assert context.current().files_read == []


def test_a_seeded_call_without_a_file_to_read_still_reports_them(root: Path) -> None:
    _write(root / "before.csv", b"id\n1\n", _MARK - dt.timedelta(hours=1))
    _record()
    assert files.read("exports", "*.csv", since=_MARK).num_rows == 0
    assert [f.name for f in context.current().files_read] == ["before.csv"]


def test_an_hourly_asset_is_not_refused_for_the_files_it_already_read(root: Path) -> None:
    """An hourly asset with a 24 h lookback: max_files counts the files to read, not the window.

    Scaled down from 500 files an hour (12,500 already read, 500 new, `max_files=10_000`):
    50 an hour, 1,250 already read, 50 new and `max_files=50`, the same ratio.
    """
    hour = dt.timedelta(hours=1)
    recorded = []
    for n in range(25 * 50):
        modified = _MARK - (n // 50) * hour - dt.timedelta(seconds=n % 50)
        _write(root / f"{n}.csv", b"id\n1\n", modified)
        recorded.append(_read(root / f"{n}.csv", modified))
    for n in range(50):
        _write(root / f"new{n}.csv", b"id\n2\n", _MARK + dt.timedelta(seconds=n + 1))
    _record(*recorded)
    table = files.read("exports", "*.csv", since=_MARK, max_files=50)
    assert table.num_rows == 50


def test_more_files_to_read_than_max_files_names_the_window_and_the_cap(root: Path) -> None:
    for n in range(3):
        _write(root / f"{n}.csv", b"id\n1\n", _MARK - dt.timedelta(hours=1))
    _record(_read(root / "0.csv", _MARK - dt.timedelta(hours=1)))
    files.read("exports", "*.csv", since=_MARK, max_files=2)  # 2 to read, 1 already read
    _record(context.ReadFile("exports", "x.csv", 1, _MARK))
    with pytest.raises(CapExceeded) as caught:
        files.read("exports", "*.csv", since=_MARK, max_files=2)
    assert str(caught.value) == (
        "`exports`: 3 files matching '*.csv' are new or late inside the 24 h lookback window, "
        "more than max_files (2); raise max_files= or narrow the pattern"
    )


def test_a_run_whose_names_pass_the_byte_budget_keeps_the_newest_that_fit(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Long names never make the server refuse the record: the newest that fit are kept."""
    long = "日" * 80
    for n in range(3):
        _write(root / f"{long}{n}.csv", b"id\n1\n", _MARK + dt.timedelta(seconds=n))
    files.read("exports", "*.csv", since=None)
    line = len(context._line(context.current().files_read[0].to_json()))
    monkeypatch.setattr(context, "RECORD_BUDGET_BYTES", 2 * line + 10)
    payload = context.files_read_payload()
    assert payload is not None
    names = [json.loads(entry).get("name") for entry in payload.splitlines()[1:]]
    assert names == [f"{long}1.csv", f"{long}2.csv"]
    assert capsys.readouterr().err.splitlines()[-1] == (
        "files.read: this run read 3 files with since=; Lakana records the newest 2 (at most "
        "100000 files and 0 MiB of names), and the next run takes the older ones as read; see "
        "'A busy table'"
    )


@pytest.mark.parametrize(
    ("lookback", "window", "advice"),
    [
        (
            dt.timedelta(hours=2),
            "inside the 2 h lookback window",
            "pass a shorter lookback= or narrow the pattern",
        ),
        (None, "after since=", "narrow the pattern"),
    ],
)
def test_more_files_inside_the_window_than_a_call_checks_names_the_lookback(
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    lookback: dt.timedelta | None,
    window: str,
    advice: str,
) -> None:
    monkeypatch.setattr(context, "MAX_FILES_READ", 2)
    monkeypatch.setattr(files, "_INSIDE_FACTOR", 1)
    for n in range(3):
        _write(root / f"{n}.csv", b"id\n1\n", _MARK + dt.timedelta(seconds=n + 1))
    if lookback is not None:
        _record(*(_read(root / f"{n}.csv", _MARK + dt.timedelta(seconds=n + 1)) for n in range(3)))
    with pytest.raises(CapExceeded) as caught:
        if lookback is None:
            files.read("exports", "*.csv", since=_MARK, max_files=1)
        else:
            files.read("exports", "*.csv", since=_MARK, max_files=1, lookback=lookback)
    assert str(caught.value) == (
        f"`exports`: 3 files match '*.csv' {window} (already read or not), more than the 2 a "
        f"call checks; {advice}"
    )


def test_a_run_that_reads_more_than_the_record_takes_keeps_the_newest(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A big first run or backfill is never refused: the record keeps the newest files."""
    monkeypatch.setattr(context, "MAX_FILES_READ", 2)
    monkeypatch.setattr(context, "CONNECTION_RESERVE", 0)
    for n in range(3):
        _write(root / f"{n}.csv", b"id\n1\n", _MARK + dt.timedelta(seconds=n))
    assert files.read("exports", "*.csv", since=None).num_rows == 3
    files.read("exports", "0.csv", since=None)  # the same file again counts once
    payload = context.files_read_payload()
    assert payload is not None
    names = [json.loads(line).get("name") for line in payload.splitlines()[1:]]
    assert names == ["1.csv", "2.csv"]
    assert capsys.readouterr().err.splitlines()[-1] == (
        "files.read: this run read 3 files with since=; Lakana records the newest 2 (at most 2 "
        "files and 60 MiB of names), and the next run takes the older ones as read; see "
        "'A busy table'"
    )


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"lookback": dt.timedelta(hours=1)}, "lookback= needs since=; pass since=ctx.watermark()"),
        (
            {"since": _MARK, "lookback": 24},
            "lookback= takes a datetime.timedelta, such as timedelta(hours=24), not int",
        ),
        (
            {"since": _MARK, "lookback": dt.timedelta(hours=-1)},
            "lookback= cannot be negative; pass timedelta(0) to turn the lookback off",
        ),
        (
            {"since": _MARK, "lookback": dt.timedelta(days=31)},
            "lookback= is at most 30 days, not 31 days, 0:00:00; for a file later than that, copy "
            "it into the folder again so that it gets a new time",
        ),
    ],
)
def test_a_wrong_lookback_is_refused_naming_the_fix(
    root: Path, kwargs: dict[str, object], message: str
) -> None:
    with pytest.raises(UsageError) as caught:
        files.read("exports", "*.csv", **kwargs)  # ty: ignore[invalid-argument-type]
    assert str(caught.value) == message


def test_the_lookback_is_named_in_minutes_or_seconds(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _record(context.ReadFile("exports", "x.csv", 1, _MARK))
    files.read("exports", "*.csv", since=_MARK, lookback=dt.timedelta(minutes=90))
    files.read("exports", "*.csv", since=_MARK, lookback=dt.timedelta(seconds=1.5))
    lines = capsys.readouterr().err.splitlines()
    assert "inside the 90 min lookback" in lines[-2]
    assert "inside the 1.5 s lookback" in lines[-1]


def test_a_name_lakana_cannot_store_is_refused_before_any_file_is_read(root: Path) -> None:
    """Non-UTF-8 bytes in a local name arrive as lone surrogates; the record cannot hold them.

    APFS (macOS) refuses such a name, so there the test is skipped;
    `test_ingest_read_set.py` covers the refusal itself on every platform.
    """
    try:
        with open(os.fsencode(root) + b"/bad\xff.csv", "wb") as handle:
            handle.write(b"id\n1\n")
    except OSError as exc:  # EILSEQ on APFS
        pytest.skip(f"this filesystem refuses a name that is not UTF-8 ({exc.strerror})")
    with pytest.raises(FileShapeError) as caught:
        files.read("exports", "*.csv", since=None)
    assert str(caught.value) == (
        "`exports`: names a file Lakana cannot store ('bad\\udcff.csv'): its name holds a NUL "
        "character or is not valid UTF-8; rename the file; Lakana stores file names as UTF-8 text"
    )
    assert files.read("exports", "*.csv").num_rows == 1  # without since= nothing is recorded


def test_a_local_file_read_counts_its_bytes_once(root: Path) -> None:
    _write(root / "a.csv", b"id\n" + b"x" * 1231)  # 1234 bytes

    files.read("exports", "a.csv")

    assert _usage.bytes_read() == 1234
