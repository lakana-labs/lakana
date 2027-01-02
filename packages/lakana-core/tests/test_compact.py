"""Compacting a table by hand: which files are taken, what is proven, and who comes first."""

from __future__ import annotations

import contextlib
import gc
import math
import uuid
from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from compaction_test_helpers import live_files, ref_of, rows_of
from core_test_helpers import ActionAllowList, _config
from pyiceberg.conversions import from_bytes, to_bytes
from pyiceberg.io import pyarrow as pyiceberg_arrow
from pyiceberg.io.pyarrow import schema_to_pyarrow
from pyiceberg.manifest import (
    DATA_FILE_TYPE,
    DataFile,
    DataFileContent,
    FileFormat,
    ManifestEntryStatus,
)
from pyiceberg.partitioning import PartitionField, PartitionSpec
from pyiceberg.schema import Schema
from pyiceberg.table import StaticTable
from pyiceberg.table.metadata import TableMetadata
from pyiceberg.table.update import SetPropertiesUpdate
from pyiceberg.table.update.schema import UpdateSchema
from pyiceberg.transforms import IdentityTransform
from pyiceberg.typedef import Record
from pyiceberg.types import (
    BinaryType,
    BooleanType,
    DateType,
    DecimalType,
    DoubleType,
    FixedType,
    FloatType,
    IcebergType,
    IntegerType,
    ListType,
    LongType,
    MapType,
    NestedField,
    PrimitiveType,
    StringType,
    StructType,
    TimestampType,
    TimestamptzType,
    TimeType,
    UUIDType,
)
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from lakana_core import heap
from lakana_core.auth import Action, PrincipalRef
from lakana_core.catalog import (
    rewrite,
    row_compare,
    same_rows,
    small_batches,
    write_limits,
    writes,
)
from lakana_core.catalog import service as service_module
from lakana_core.catalog.append import new_data_file_paths
from lakana_core.catalog.datafiles import MANIFEST_LENGTH, KeptManifests, ManifestLengthError
from lakana_core.catalog.page_headers import UnclearPages
from lakana_core.catalog.rewrite import (
    CompactionFailed,
    CompactionReport,
    CompactionStopped,
    NothingGained,
    choose,
    files_in_order,
    refuse_uncompactable,
)
from lakana_core.catalog.service import CatalogService
from lakana_core.catalog.stated_bounds import StatedBounds
from lakana_core.catalog.watermark import compute_watermark
from lakana_core.compaction_mark import compaction_of, row_bytes_of
from lakana_core.errors import (
    NotFoundError,
    PermissionDenied,
    UnsupportedTableError,
    ValidationError,
    WriteOutcomeUnknownError,
)
from lakana_core.models import (
    AuditEvent,
    AuditEventType,
    QueryOrigin,
    QueryRun,
    QueryRunStatus,
    WriteMode,
)
from lakana_core.runs.store import end_lost_runs
from lakana_core.storage.resolver import StorageResolver

T = "gold.t"
REF = ref_of(T)
_TARGET = 64 * 1024
"""A target size that a few thousand rows fill, for tests with more than one new file."""


class _Rows:
    """`gold.t` with a number `id` and other columns.

    Parameters
    ----------
    catalog
        The catalog.
    principal
        The acting principal.
    root
        The storage root.
    columns
        The type of each column besides `id`, by its name.
    target
        The table's target file size; `None` for Lakana's own.
    """

    def __init__(
        self,
        catalog: CatalogService,
        principal: PrincipalRef,
        root: Path,
        columns: dict[str, IcebergType],
        target: int | None,
    ) -> None:
        self.catalog, self.principal, self.root = catalog, principal, root
        fields = [NestedField(1, "id", LongType(), required=False)]
        fields += [
            NestedField(number, name, kind, required=False)
            for number, (name, kind) in enumerate(columns.items(), 2)
        ]
        catalog.create_table(
            principal,
            REF,
            schema=Schema(*fields),
            properties={} if target is None else {"write.target-file-size-bytes": str(target)},
        )

    def append(self, *rows: Mapping[str, object]) -> None:
        """Append rows, as one file.

        Parameters
        ----------
        *rows
            The rows; a column left out is NULL.
        """
        schema = schema_to_pyarrow(self.metadata().schema(), include_field_ids=False)
        self.catalog.append(self.principal, REF, pa.Table.from_pylist(list(rows), schema=schema))

    def ids(self, *ids: int) -> None:
        """Append rows that have an id and nothing else, one file for each.

        Parameters
        ----------
        *ids
            The ids.
        """
        for one in ids:
            self.append({"id": one})

    def setting(self, name: str, value: str) -> None:
        """Set a property of the table, as an Iceberg client does.

        Parameters
        ----------
        name
            The property.
        value
            Its value.
        """
        self.catalog.commit_table(
            self.principal,
            REF,
            requirements=[],
            updates=[SetPropertiesUpdate(updates={name: value})],
        )

    def change(self, change: Callable[[UpdateSchema], object]) -> None:
        """Change the columns, as an Iceberg client does.

        Parameters
        ----------
        change
            What to do to the schema.
        """
        loaded = self.catalog.load_table(self.principal, REF)
        transaction = StaticTable.from_metadata(loaded.metadata_location).transaction()
        with transaction.update_schema() as schema:
            change(schema)
        self.catalog.commit_table(
            self.principal,
            REF,
            requirements=transaction._requirements,
            updates=transaction._updates,
        )

    def compact(self, **options: object) -> CompactionReport:
        """Compact the table.

        Parameters
        ----------
        **options
            Further arguments of `CatalogService.compact`.

        Returns
        -------
        CompactionReport
            The report.
        """
        return self.catalog.compact(self.principal, REF, **options)  # ty: ignore[invalid-argument-type]

    def metadata(self) -> TableMetadata:
        """Load the table.

        Returns
        -------
        TableMetadata
            Its metadata now.
        """
        return self.catalog.load_table(self.principal, REF).metadata

    def rows(self, snapshot_id: int | None = None) -> list[str]:
        """Read whole rows, in an order of their own.

        Parameters
        ----------
        snapshot_id
            An older snapshot; `None` for the current one.

        Returns
        -------
        list of str
            Each row in Python's notation, so that NaN equals NaN and NULL differs from empty.
        """
        found = rows_of(self.catalog, self.catalog.load_table(self.principal, REF), snapshot_id)
        return sorted(map(str, found.to_pylist()))

    def files(self) -> list[DataFile]:
        """List the live data files.

        Returns
        -------
        list of DataFile
            The files.
        """
        return live_files(self.catalog, self.catalog.load_table(self.principal, REF))

    def on_disk(self) -> set[str]:
        """List every file of the table except its metadata versions.

        Returns
        -------
        set of str
            The names.
        """
        return {
            path.name
            for path in self.root.rglob("*")
            if path.is_file() and not path.name.endswith(".metadata.json")
        }


@pytest.fixture
def make(
    catalog: CatalogService,
    principal: PrincipalRef,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[..., _Rows]:
    """Provide what creates `gold.t`, whose files may be as small as it asks for.

    Parameters
    ----------
    catalog
        The catalog.
    principal
        The acting principal.
    tmp_path
        The storage root.
    monkeypatch
        Takes the lower limit of the target size away.

    Returns
    -------
    Callable
        Takes the columns and a target size, gives the `_Rows`.
    """
    monkeypatch.setattr(write_limits, "SMALLEST_WRITE_BIN_BYTES", 1)
    catalog.create_environment(principal, name="dev", storage=_config(tmp_path))

    def create(target: int | None = None, **columns: IcebergType) -> _Rows:
        return _Rows(catalog, principal, tmp_path, columns, target)

    return create


def _before_the_commit(*races: Callable[[], object]) -> AbstractContextManager[object]:
    """Let something happen each time a pass is staged and before it commits.

    Parameters
    ----------
    *races
        What happens, one for each time.

    Returns
    -------
    contextmanager
        The patch.
    """
    real, waiting = service_module.stage_compaction, list(races)

    def staged(*args: object, **kwargs: object) -> object:
        result = real(*args, **kwargs)  # ty: ignore[invalid-argument-type]
        if waiting:
            waiting.pop(0)()
        return result

    return mock.patch.object(service_module, "stage_compaction", side_effect=staged)


# What stays.

_STRUCT = StructType(
    NestedField(0, "a", LongType(), required=False),
    NestedField(0, "my-b", StringType(), required=False),
)
_EVERY_TYPE: dict[str, tuple[IcebergType, list[object]]] = {
    "flag": (BooleanType(), [True, False]),
    "small": (IntegerType(), [-1, 2**31 - 1]),
    "big": (LongType(), [-(2**63), 5]),
    "single": (FloatType(), [math.nan, -0.0]),
    "double": (DoubleType(), [math.inf, math.nan]),
    "money": (DecimalType(9, 2), [Decimal("-1.50"), Decimal("7.25")]),
    "exact": (DecimalType(38, 5), [Decimal("1.00001"), Decimal("-9.00000")]),
    "day": (DateType(), [date(1, 1, 1), date(2026, 12, 31)]),
    "clock": (TimeType(), [datetime(2026, 1, 1, 3, 4, 5, 6).time(), datetime(2026, 1, 1).time()]),
    "local": (TimestampType(), [datetime(1900, 1, 1), datetime(2026, 1, 1, 0, 0, 0, 1)]),
    "instant": (TimestamptzType(), [datetime(1960, 1, 1, tzinfo=UTC)] * 2),
    "text": (StringType(), ["", "ä" * 5_000]),
    "raw": (BinaryType(), [b"\xff" * 20, b""]),
    "fixed": (FixedType(3), [b"abc", b"\x00\x00\x00"]),
    "key": (UUIDType(), [uuid.UUID(int=1).bytes, uuid.UUID(int=2**128 - 1).bytes]),
    "struct": (_STRUCT, [{"a": 1, "my-b": None}, {"a": None, "my-b": None}]),
    "numbers": (ListType(0, LongType(), False), [[], [1, None, 3]]),
    "structs": (ListType(0, _STRUCT, False), [[None, {"a": 1, "my-b": "x"}], []]),
    "deep": (ListType(0, ListType(0, _STRUCT, False), False), [[None, []], [[None]]]),
    "map": (MapType(0, StringType(), 0, _STRUCT, False), [[], [("k", None)]]),
}


@pytest.mark.parametrize("column", _EVERY_TYPE)
def test_every_kind_of_value_stays_with_its_row(make: Callable[..., _Rows], column: str) -> None:
    kind, (one, other) = _EVERY_TYPE[column]
    table = make(v=kind)
    table.append({"id": 1, "v": one}, {"id": 2, "v": other})
    table.append({"id": 3, "v": None})
    table.append({"id": 4, "v": other}, {"id": 5, "v": one})
    before, old = table.rows(), table.metadata().current_snapshot()
    assert old is not None
    report = table.compact()
    assert (report.files_before, report.files_after, report.rows) == (3, 1, 5)
    assert table.rows() == before
    assert table.rows(old.snapshot_id) == before
    now = table.metadata().current_snapshot()
    assert now is not None and report.snapshots == (now.snapshot_id,)
    assert compaction_of(now) is not None


def test_columns_that_changed_since_a_file_was_written_read_the_same(
    make: Callable[..., _Rows],
) -> None:
    items = ListType(0, _STRUCT, False)
    table = make(n=IntegerType(), f=FloatType(), gone=StringType(), l=items, s=_STRUCT)
    item = {"a": 1, "my-b": "x"}
    table.append({"id": 1, "n": 5, "f": 0.5, "gone": "g", "l": [item, None], "s": item})
    table.append({"id": 2, "n": None, "f": math.nan, "l": [], "s": None}, {"id": 3})

    def changes(schema: UpdateSchema) -> None:
        schema.update_column("n", LongType())
        schema.update_column("f", DoubleType())
        schema.delete_column("gone")
        schema.rename_column("l.element.a", "c")
        schema.add_column("late", StringType())
        schema.add_column(("l", "added"), StringType())
        schema.add_column(("s", "added"), LongType())

    table.change(changes)
    table.append({"id": 4, "n": 2**40, "f": 0.1, "l": [{"c": 2, "added": "y"}], "late": "z"})
    before = table.rows()
    assert table.compact().files_after == 1
    assert table.rows() == before


def test_a_struct_whose_fields_were_all_replaced_keeps_its_rows(
    make: Callable[..., _Rows],
) -> None:
    only = StructType(NestedField(0, "a", LongType(), required=False))
    table = make(l=ListType(0, only, False), s=only)
    table.append({"id": 1, "l": [{"a": 1}, {"a": 2}], "s": {"a": 1}}, {"id": 2, "l": []})

    def changes(schema: UpdateSchema) -> None:
        for column in ("l", "s"):
            schema.add_column((column, "b"), LongType())
            schema.delete_column((column, "a") if column == "s" else ("l", "element", "a"))

    table.change(changes)
    table.ids(3)
    before = table.rows()
    assert table.compact().files_after == 1
    assert table.rows() == before


def _loads(table: _Rows, count: int, rows: int = 4) -> None:
    """Append small files.

    Parameters
    ----------
    table
        The table.
    count
        How many.
    rows
        The rows of each.
    """
    for number in range(count):
        table.append(*({"id": 1000 * number + one} for one in range(rows)))


def test_files_that_are_not_small_keep_their_entry(make: Callable[..., _Rows]) -> None:
    table = make(_TARGET)
    data = pa.table({"id": pa.array(range(20_000), pa.int64())})
    table.catalog.write_batches(
        table.principal,
        REF,
        mode=WriteMode.APPEND,
        schema=data.schema,
        batches=data.to_batches(max_chunksize=500),
    )
    one_manifest = table.files()
    assert len(one_manifest) == 3
    small = min(one_manifest, key=lambda file: file.record_count)
    assert small.record_count * 8 * 4 >= _TARGET  # not small yet
    first = table.metadata().current_snapshot()
    _loads(table, 6)
    before = table.rows()
    report = table.compact()
    assert (report.files_before, report.files_after) == (6, 1)
    assert table.rows() == before
    assert {file.file_path for file in one_manifest} < {file.file_path for file in table.files()}
    assert first is not None
    _entries_of_others_are_untouched(table)


def _entries_of_others_are_untouched(table: _Rows) -> None:
    """Check that the last snapshot names only its own files as added.

    Parameters
    ----------
    table
        The table.
    """
    io = table.catalog._storage.for_environment("dev").file_io
    now = table.metadata().current_snapshot()
    assert now is not None and now.summary is not None
    own = new_data_file_paths(now, io)
    assert now.summary["added-data-files"] == str(len(own))
    for manifest in now.manifests(io):
        for entry in manifest.fetch_manifest_entry(io, discard_deleted=True):
            if entry.data_file.file_path in own:
                continue
            assert entry.snapshot_id != now.snapshot_id
            assert entry.sequence_number != now.sequence_number
            if manifest.added_snapshot_id == now.snapshot_id:
                assert entry.status == ManifestEntryStatus.EXISTING


def test_a_file_that_shares_its_manifest_with_a_small_one_keeps_its_entry(
    make: Callable[..., _Rows],
) -> None:
    table = make(_TARGET)
    data = pa.table({"id": pa.array(range(8_700), pa.int64())})
    table.catalog.write_batches(
        table.principal,
        REF,
        mode=WriteMode.APPEND,
        schema=data.schema,
        batches=data.to_batches(max_chunksize=100),
    )
    large, small = sorted(table.files(), key=lambda file: -file.record_count)
    table.ids(9_000)
    before = table.rows()
    report = table.compact()
    assert (report.files_before, report.files_after) == (2, 1)
    paths = {file.file_path for file in table.files()}
    assert large.file_path in paths and small.file_path not in paths
    assert table.rows() == before
    _entries_of_others_are_untouched(table)


# Which files.


def _file(rows: int, number: int = 0, size: int = 0) -> DataFile:
    """Describe a data file.

    Parameters
    ----------
    rows
        How many rows it has.
    number
        Part of its name.
    size
        Its bytes on disk.

    Returns
    -------
    DataFile
        The file.
    """
    return DataFile.from_args(
        content=DataFileContent.DATA,
        file_path=f"file:///{number}",
        file_format=FileFormat.PARQUET,
        partition=None,
        record_count=rows,
        file_size_in_bytes=size,
    )


@pytest.mark.parametrize(
    ("files", "chosen"),
    [
        pytest.param([(24, 0), (25, 0), (1, 0)], [0, 2], id="below_a_quarter"),
        pytest.param([(24, 0)], [], id="one_alone"),
        pytest.param([(1, 25), (1, 24), (1, 0)], [1, 2], id="large_on_disk"),
        pytest.param([(0, 0), (0, 0)], [], id="no_rows"),
        pytest.param([(0, 0), (3, 0)], [0, 1], id="one_without_rows"),
        pytest.param([], [], id="no_files"),
    ],
)
def test_small_files_are_taken_in_order(files: list[tuple[int, int]], chosen: list[int]) -> None:
    listed = [_file(rows, number, size) for number, (rows, size) in enumerate(files)]
    assert choose(listed, 1, 100) == [listed[number] for number in chosen]


def test_a_pass_takes_no_more_than_its_limits() -> None:
    files = [_file(20, number) for number in range(10)]
    with mock.patch.object(rewrite, "PASS_FILES", 4):
        assert choose(files, 1, 100) == files[:4]
    with mock.patch.object(rewrite, "PASS_BYTES", 119):
        assert choose(files, 1, 100) == files[:5]
    with mock.patch.object(rewrite, "PASS_FIELDS", 1_000):
        assert choose(files, 1, 100, 250) == files[:4]
        assert choose(files, 1, 100, 5_000) == files[:2]


@pytest.mark.parametrize("rows", [1, 7, 24, 60])
def test_choosing_again_and_again_ends(rows: int) -> None:
    files = [_file(1 + (number * rows) % 97, number) for number in range(500)]
    passes = 0
    with mock.patch.object(rewrite, "PASS_FILES", 40):
        while taken := choose(files, 1, 100):
            left = sum(file.record_count for file in taken)
            added = []
            while left > 0:
                added.append(_file(min(left, 100), len(files) + len(added)))
                left -= 100
            assert 2 * len(added) <= len(taken)
            files = [file for file in files if file not in taken] + added
            passes += 1
    assert passes < 50
    assert sum(file.record_count < 25 for file in files) <= 1


def test_a_compacted_table_is_left_alone(make: Callable[..., _Rows]) -> None:
    table = make(_TARGET)
    _loads(table, 9, rows=1_500)
    report = table.compact()
    assert (report.files_before, report.files_after) == (9, 2)
    location = table.catalog.load_table(table.principal, REF).metadata_location
    again = table.compact()
    assert again == CompactionReport(dry_run=False)
    assert table.catalog.load_table(table.principal, REF).metadata_location == location


def test_a_compaction_goes_on_until_nothing_is_left(make: Callable[..., _Rows]) -> None:
    table = make()
    table.ids(*range(7))
    before = table.rows()
    with mock.patch.object(rewrite, "PASS_FILES", 3):
        report = table.compact()
    assert (report.files_before, report.files_after, report.rows) == (7, 1, 7)
    assert len(report.snapshots) == 3
    assert report.bytes_after == table.files()[0].file_size_in_bytes
    assert table.rows() == before
    parent = table.metadata().snapshots[-1]
    for snapshot_id in reversed(report.snapshots):
        assert parent.snapshot_id == snapshot_id and compaction_of(parent) is not None
        assert parent.parent_snapshot_id is not None
        parent = next(
            one
            for one in table.metadata().snapshots
            if one.snapshot_id == parent.parent_snapshot_id
        )


def test_an_incremental_load_goes_on_from_the_same_value(make: Callable[..., _Rows]) -> None:
    table = make()
    table.ids(7, 3, 5)
    io = table.catalog._storage.for_environment("dev").file_io
    before = compute_watermark(table.metadata(), io, "id")
    assert before is not None and before.value == 7
    assert table.compact().files_after == 1
    assert compute_watermark(table.metadata(), io, "id") == before


def test_rows_stay_in_the_order_of_the_loads(make: Callable[..., _Rows]) -> None:
    table = make()
    table.ids(3, 1, 2, 9, 4)
    table.compact()
    [file] = table.files()
    assert pq.read_table(file.file_path.removeprefix("file://"))["id"].to_pylist() == [
        3,
        1,
        2,
        9,
        4,
    ]


def test_the_size_of_a_row_is_kept_for_the_next_compaction(make: Callable[..., _Rows]) -> None:
    table = make()
    table.ids(1, 2)
    table.compact()
    now = table.metadata().current_snapshot()
    assert now is not None and row_bytes_of(now) == 9  # and the bits that mark NULL
    table.ids(3)
    with mock.patch.object(service_module, "measure_row_bytes", side_effect=AssertionError):
        assert table.compact().files_after == 1


@pytest.mark.parametrize("count", [2, 6])
def test_files_that_only_seem_small_stay(make: Callable[..., _Rows], count: int) -> None:
    """The smallest file has a short text, the others long ones that take little room on disk."""
    table = make(_TARGET, v=StringType())
    table.append({"id": 0, "v": "a"})
    for number in range(1, count + 1):
        table.append({"id": number, "v": "b" * 70_000})
    snapshot, on_disk = table.metadata().current_snapshot_id, table.on_disk()
    with mock.patch.object(writes, "write_file", side_effect=AssertionError):
        report = table.compact()
    assert report.note is not None and f"{count} small files" in report.note
    assert (report.files_before, report.snapshots) == (0, ())
    assert table.metadata().current_snapshot_id == snapshot
    assert table.on_disk() == on_disk


def test_files_that_nearly_fill_a_new_one_stay(make: Callable[..., _Rows]) -> None:
    """Two of them fill a new file, which leaves more than half as many of an odd number."""
    table = make(_TARGET, v=StringType())
    for number in range(7):
        table.append({"id": number, "v": "b" * 60_000})
    on_disk = table.on_disk()
    with (
        mock.patch.object(service_module, "measure_row_bytes", return_value=9),
        mock.patch.object(writes, "write_file", side_effect=writes.write_file) as write,
    ):
        assert table.compact() == CompactionReport(dry_run=False)
    assert write.call_count == 4
    assert table.on_disk() == on_disk


def test_a_compaction_that_gains_nothing_is_not_tried_for_ever(
    make: Callable[..., _Rows],
) -> None:
    table = make()
    table.ids(1, 2)
    tries = [NothingGained(1)] * 3
    with mock.patch.object(service_module, "copy_rows", side_effect=tries) as copy:
        assert table.compact() == CompactionReport(dry_run=False)
    assert copy.call_count == 3


def test_a_dry_run_only_tells(make: Callable[..., _Rows]) -> None:
    table = make()
    table.ids(1, 2, 3)
    snapshot, on_disk = table.metadata().current_snapshot_id, table.on_disk()
    report = table.compact(dry_run=True)
    assert (report.dry_run, report.files_before, report.files_after, report.rows) == (True, 3, 1, 3)
    assert report.snapshots == () and report.bytes_before > 0
    assert table.metadata().current_snapshot_id == snapshot
    assert table.on_disk() == on_disk


# Which tables.


def test_a_table_without_rows_has_nothing_to_compact(make: Callable[..., _Rows]) -> None:
    assert make().compact() == CompactionReport(dry_run=False)


def test_the_right_to_maintain_is_asked_before_anything_else(
    make: Callable[..., _Rows], session: Session
) -> None:
    table = make()
    refused = CatalogService(session, StorageResolver(session), ActionAllowList(Action.READ_TABLE))
    for ref in (REF, ref_of("gold.missing")):
        with pytest.raises(PermissionDenied):
            refused.compact(table.principal, ref)
    with pytest.raises(NotFoundError):
        table.catalog.compact(table.principal, ref_of("gold.missing"))


def test_only_managed_tables_are_compacted(make: Callable[..., _Rows]) -> None:
    table = make()
    table.catalog.create_or_replace_view(
        table.principal, ref_of("gold.v"), sql="SELECT 1 AS id", references=[], columns=[]
    )
    with pytest.raises(ValidationError, match="is a view or an external table"):
        table.catalog.compact(table.principal, ref_of("gold.v"))


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"format_version": 3}, "format version 3"),
        ({"properties": {"write.format.default": "orc"}}, "writes orc"),
        (
            {
                "partition_specs": [
                    PartitionSpec(PartitionField(1, 1000, IdentityTransform(), "id"), spec_id=0)
                ]
            },
            "partitioned",
        ),
    ],
)
def test_a_table_that_lakana_cannot_write_is_refused(
    make: Callable[..., _Rows], changes: dict[str, object], message: str
) -> None:
    table = make()
    metadata = table.metadata().model_copy(update=changes)
    with pytest.raises((UnsupportedTableError, ValidationError), match=message):
        refuse_uncompactable(metadata, T)


def test_a_number_that_is_none_in_a_write_property_is_refused_before_anything_is_read(
    make: Callable[..., _Rows],
) -> None:
    table = make()
    table.ids(1, 2)
    table.setting("write.parquet.page-row-limit", "many")
    with (
        mock.patch.object(service_module, "files_in_order", side_effect=AssertionError),
        pytest.raises(ValidationError, match=r"write\.parquet\.page-row-limit is not a whole"),
    ):
        table.compact(dry_run=True)


@pytest.mark.parametrize(
    ("stated", "target"), [(None, 128), (1, 4), (64, 64), (1024, 128)], ids=str
)
def test_the_target_size_has_the_limits_of_a_streamed_write(
    catalog: CatalogService,
    principal: PrincipalRef,
    tmp_path: Path,
    stated: int | None,
    target: int,
) -> None:
    catalog.create_environment(principal, name="dev", storage=_config(tmp_path))
    size = None if stated is None else stated * 1024**2
    table = _Rows(catalog, principal, tmp_path, {}, size)
    assert rewrite.compaction_target(table.metadata()) == target * 1024**2


def _entry(path: str, content: DataFileContent = DataFileContent.DATA) -> mock.Mock:
    """Describe a manifest's entry.

    Parameters
    ----------
    path
        The path of its file.
    content
        What the file holds.

    Returns
    -------
    Mock
        The entry.
    """
    file = mock.Mock(content=content, file_path=path)
    return mock.Mock(data_file=file, sequence_number=1)


@pytest.mark.parametrize(
    ("entries", "message"),
    [
        ([_entry("own/a"), _entry("own/d", DataFileContent.POSITION_DELETES)], "row-level delete"),
        ([_entry("own/a"), _entry("own/d", DataFileContent.EQUALITY_DELETES)], "row-level delete"),
        ([_entry("own/a"), _entry("other/a")], "outside its own location"),
        ([_entry("own/a"), _entry("own/a")], "lists one twice"),
    ],
)
def test_a_table_whose_files_cannot_be_copied_is_refused(
    entries: list[mock.Mock], message: str
) -> None:
    snapshot = mock.Mock(manifest_list="own/list")
    snapshot.manifests.return_value = [mock.Mock(manifest_path="own/m", manifest_length=0)]
    metadata = mock.Mock()
    metadata.current_snapshot.return_value = snapshot
    with (
        mock.patch.object(rewrite, "manifest_contents", return_value=(one for one in [b""])),
        mock.patch.object(rewrite, "entries_in", return_value=entries),
        pytest.raises(UnsupportedTableError, match=message),
    ):
        files_in_order(
            metadata,
            mock.Mock(),
            T,
            lambda path: path.startswith("own/"),
            lambda: False,
            KeptManifests(),
        )


@pytest.mark.parametrize("outside", ["manifest_list", "manifest"])
def test_a_manifest_outside_the_table_is_not_opened(outside: str) -> None:
    snapshot = mock.Mock(manifest_list="other/l" if outside == "manifest_list" else "own/l")
    snapshot.manifests.return_value = [mock.Mock(manifest_path="other/m")]
    metadata = mock.Mock()
    metadata.current_snapshot.return_value = snapshot
    with (
        mock.patch.object(rewrite, "manifest_contents", side_effect=AssertionError),
        pytest.raises(UnsupportedTableError, match="outside its own location"),
    ):
        files_in_order(
            metadata,
            mock.Mock(),
            T,
            lambda path: path.startswith("own/"),
            lambda: False,
            KeptManifests(),
        )
    assert snapshot.manifests.called == (outside == "manifest")


@pytest.mark.parametrize("column", ["unpublished_run_id", "kept_run_id"])
def test_a_table_whose_checks_did_not_pass_waits(
    make: Callable[..., _Rows], session: Session, column: str
) -> None:
    table = make()
    table.ids(1, 2)
    real = CatalogService._find_table

    def found(self: CatalogService, ref: object) -> object:
        namespace, row = real(self, ref)  # ty: ignore[invalid-argument-type]
        attributes = {"unpublished_run_id": None, "kept_run_id": None, column: uuid.uuid4()}
        return namespace, mock.Mock(id=row.id, table_type=row.table_type, **attributes)

    with mock.patch.object(CatalogService, "_find_table", autospec=True, side_effect=found):
        report = table.compact()
    assert report.note is not None and "checks" in report.note
    assert (report.files_before, report.conflict, len(table.files())) == (0, False, 2)


def _maintainer(session: Session) -> CatalogService:
    """Provide the catalog for somebody who may maintain tables and not read them.

    Parameters
    ----------
    session
        The session.

    Returns
    -------
    CatalogService
        The catalog.
    """
    return CatalogService(session, StorageResolver(session), ActionAllowList(Action.MAINTAIN_TABLE))


@pytest.mark.parametrize("column", ["unpublished_run_id", "kept_run_id"])
def test_the_state_of_the_checks_is_told_to_readers_alone(
    make: Callable[..., _Rows], session: Session, column: str
) -> None:
    table = make()
    table.ids(1, 2)
    real = CatalogService._find_table

    def found(self: CatalogService, ref: object) -> object:
        namespace, row = real(self, ref)  # ty: ignore[invalid-argument-type]
        attributes = {"unpublished_run_id": None, "kept_run_id": None, column: uuid.uuid4()}
        return namespace, mock.Mock(id=row.id, table_type=row.table_type, **attributes)

    with mock.patch.object(CatalogService, "_find_table", autospec=True, side_effect=found):
        report = _maintainer(session).compact(table.principal, REF)
    assert report.note == "gold.t cannot be compacted now. The reason needs READ on the table."


@pytest.mark.parametrize("stage", ["before", "after"])
def test_columns_are_named_to_readers_alone(
    make: Callable[..., _Rows], session: Session, stage: str
) -> None:
    table = make(hidden=LongType())
    table.append({"id": 1, "hidden": 1})
    table.append({"id": 2, "hidden": 2})
    if stage == "before":
        path = table.files()[0].file_path.removeprefix("file://")
        pq.write_table(pq.read_table(path), path, write_statistics=["id"])
    wrong = _changed("hidden", lambda value: 5)
    with mock.patch.object(rewrite, "_batches", side_effect=wrong):
        with pytest.raises(UnsupportedTableError, match="`hidden`"):
            table.compact()
        with pytest.raises(UnsupportedTableError, match="needs READ") as refused:
            _maintainer(session).compact(table.principal, REF)
    assert "hidden" not in str(refused.value)


# Who comes first.


def _query(
    table: _Rows,
    session: Session,
    status: QueryRunStatus,
    request: dict[str, object] | None = None,
    created_at: datetime | None = None,
) -> uuid.UUID:
    """Record a write into the table, or its maintenance.

    Parameters
    ----------
    table
        The table.
    session
        The session.
    status
        Whether it waits or runs.
    request
        What maintenance is asked for; `None` for a write.
    created_at
        When it was asked for.

    Returns
    -------
    UUID
        The run.
    """
    namespace, _ = table.catalog._find_table(REF)
    run = QueryRun(
        id=uuid.uuid4(),
        environment_id=namespace.environment_id,
        principal_id=table.principal.id,
        sql_text="select 1",
        status=status,
        origin=QueryOrigin.WRITE if request is None else QueryOrigin.MAINTENANCE,
        write_mode=WriteMode.APPEND if request is None else WriteMode.MAINTAIN,
        target_name=T,
        maintenance=None if request is None else {"request": request},
        **({} if created_at is None else {"created_at": created_at}),
    )
    session.add(run)
    session.commit()
    return run.id


@pytest.mark.parametrize("status", [QueryRunStatus.QUEUED, QueryRunStatus.RUNNING])
def test_a_load_that_waits_or_runs_comes_first(
    make: Callable[..., _Rows], session: Session, status: QueryRunStatus
) -> None:
    table = make()
    table.ids(1, 2)
    run = _query(table, session, status)
    on_disk = table.on_disk()
    report = table.compact()
    assert report.conflict and report.note is not None and "A load of" in report.note
    assert table.on_disk() == on_disk
    assert table.compact(run_id=run).files_after == 1


def test_a_load_that_begins_meanwhile_comes_first(
    make: Callable[..., _Rows], session: Session
) -> None:
    table = make()
    table.ids(1, 2)
    on_disk = table.on_disk()
    with _before_the_commit(lambda: _query(table, session, QueryRunStatus.QUEUED)):
        report = table.compact()
    assert report.conflict and report.note is not None and "A load of" in report.note
    assert table.on_disk() == on_disk


@pytest.mark.parametrize("status", [QueryRunStatus.QUEUED, QueryRunStatus.RUNNING])
@pytest.mark.parametrize(
    ("request_", "dry_run", "text"),
    [
        ({"keep_days": 7}, False, "Maintenance of"),
        ({"keep_days": 7}, True, None),
        ({"operation": "compact"}, False, "Another compaction of"),
        ({"operation": "compact"}, True, None),
    ],
    ids=["maintenance", "its dry run", "compaction", "its dry run too"],
)
def test_what_changes_the_table_comes_first_and_a_dry_run_does_not(
    make: Callable[..., _Rows],
    session: Session,
    status: QueryRunStatus,
    request_: dict[str, object],
    dry_run: bool,
    text: str | None,
) -> None:
    table = make()
    table.ids(1, 2)
    _query(table, session, status, {**request_, "dry_run": dry_run})
    report = table.compact()
    assert report.conflict == (text is not None)
    assert (report.note or "").startswith(text or "")
    assert len(table.files()) == (2 if text else 1)


@pytest.mark.parametrize("asked", [(0, 1), (1, 0), (0, 0)], ids=["earlier", "later", "at once"])
def test_of_two_compactions_that_run_together_the_one_asked_for_first_goes_on(
    make: Callable[..., _Rows], session: Session, asked: tuple[int, int]
) -> None:
    """The one that begins first has copied its files when the other one begins."""
    table = make()
    table.ids(1, 2, 3)
    begin = datetime(2027, 1, 1, tzinfo=UTC)
    outer, inner = (
        _query(
            table,
            session,
            QueryRunStatus.RUNNING,
            {"operation": "compact", "dry_run": False},
            begin + timedelta(seconds=seconds),
        )
        for seconds in asked
    )
    reports = {}

    def meanwhile() -> None:
        reports[inner] = table.compact(run_id=inner)
        session.execute(
            update(QueryRun).where(QueryRun.id == inner).values(status=QueryRunStatus.SUCCEEDED)
        )
        session.commit()

    with _before_the_commit(meanwhile):
        reports[outer] = table.compact(run_id=outer)
    if inner not in reports:  # the outer one gave way before it copied anything
        meanwhile()
    first = min((outer, inner), key=lambda run: (asked[run == inner], run))
    last = inner if first == outer else outer
    assert (reports[first].files_before, reports[first].conflict) == (3, False)
    assert (reports[last].files_before, reports[last].conflict) == (0, True)
    assert (len(table.files()), len(table.rows()), _unused(table)) == (1, 3, set())


def test_a_compaction_goes_on_after_one_whose_worker_was_lost(
    make: Callable[..., _Rows], session: Session
) -> None:
    """Nothing runs a lost one again by itself, and it holds up the next one only until it ends."""
    table = make()
    table.ids(1, 2, 3)
    now = datetime.now(UTC)
    request: dict[str, object] = {"operation": "compact", "dry_run": False}
    lost = _query(table, session, QueryRunStatus.RUNNING, request, now - timedelta(hours=1))
    assert table.compact().conflict
    assert end_lost_runs(session, now, 60) == 1
    ended = session.get_one(QueryRun, lost, populate_existing=True)
    assert ended.status is QueryRunStatus.FAILED
    assert ended.error_message is not None and "running it again is safe" in ended.error_message
    assert table.compact().files_after == 1


def test_a_load_that_commits_first_is_kept_and_compacted(make: Callable[..., _Rows]) -> None:
    table = make()
    table.ids(1, 2)
    with _before_the_commit(lambda: table.ids(3)):
        report = table.compact()
    assert (report.files_before, report.files_after, report.conflict) == (3, 1, False)
    assert len(table.rows()) == 3
    assert _unused(table) == set()


def test_a_compaction_that_loses_to_another_one_has_nothing_left(
    make: Callable[..., _Rows],
) -> None:
    table = make()
    table.ids(1, 2, 3)
    with _before_the_commit(lambda: table.compact()):
        report = table.compact()
    assert report == CompactionReport(dry_run=False)
    marks = [one for one in table.metadata().snapshots if compaction_of(one) is not None]
    assert (len(marks), len(table.files()), len(table.rows())) == (1, 1, 3)
    assert _unused(table) == set()


def test_a_compaction_gives_up_after_three_loads(make: Callable[..., _Rows]) -> None:
    table = make()
    table.ids(1, 2)
    with _before_the_commit(*(lambda one=one: table.ids(one) for one in (3, 4, 5))):
        report = table.compact()
    assert report.conflict and report.snapshots == ()
    assert len(table.files()) == len(table.rows()) == 5
    assert _unused(table) == set()


def _unused(table: _Rows) -> set[str]:
    """List files on disk that no snapshot names.

    Parameters
    ----------
    table
        The table.

    Returns
    -------
    set of str
        Their names.
    """
    io = table.catalog._storage.for_environment("dev").file_io
    known: set[str] = set()
    for snapshot in table.metadata().snapshots:
        known.add(snapshot.manifest_list)
        for manifest in snapshot.manifests(io):
            known.add(manifest.manifest_path)
            known |= {
                entry.data_file.file_path
                for entry in manifest.fetch_manifest_entry(io, discard_deleted=False)
            }
    return table.on_disk() - {path.rsplit("/", 1)[-1] for path in known}


# What goes wrong.


@pytest.mark.parametrize("fails_at", [1, 2, 3])
def test_a_failed_copy_leaves_no_file_behind(make: Callable[..., _Rows], fails_at: int) -> None:
    table = make(_TARGET)
    _loads(table, 14, rows=1_500)
    on_disk, before = table.on_disk(), table.rows()
    write_file, written = writes.write_file, []

    def failing(*args: object) -> object:
        written.append(1)
        files = list(write_file(*args))  # ty: ignore[invalid-argument-type]
        if len(written) == fails_at:
            raise OSError("the store is gone")
        return iter(files)

    with (
        mock.patch.object(writes, "write_file", side_effect=failing),
        pytest.raises(OSError, match="the store is gone"),
    ):
        table.compact()
    assert len(written) == fails_at
    assert (table.on_disk(), table.rows()) == (on_disk, before)


def test_a_commit_whose_answer_is_lost_counts(make: Callable[..., _Rows], session: Session) -> None:
    table = make()
    table.ids(1, 2)
    real = session.commit

    def commit() -> None:
        real()
        raise OSError("the connection dropped")

    with mock.patch.object(session, "commit", side_effect=commit):
        report = table.compact()
    assert (report.files_before, report.files_after) == (2, 1)
    assert len(table.rows()) == 2
    assert _unused(table) == set()


def test_a_compaction_that_is_stopped_keeps_what_it_committed(
    make: Callable[..., _Rows],
) -> None:
    table = make()
    table.ids(*range(7))

    with (
        mock.patch.object(rewrite, "PASS_FILES", 3),
        mock.patch.object(service_module, "copy_rows", side_effect=rewrite.copy_rows) as copy,
        pytest.raises(CompactionStopped) as stopped,
    ):
        table.compact(should_stop=lambda: copy.call_count == 2)
    report = stopped.value.report
    assert (report.files_before, report.files_after, len(report.snapshots)) == (3, 1, 1)
    assert len(table.files()) == 5
    assert _unused(table) == set()
    assert table.compact().files_after == 1


def test_memory_goes_back_at_once_while_files_are_copied(make: Callable[..., _Rows]) -> None:
    table = make()
    table.ids(*range(7))
    waits = [1000]
    arrow = SimpleNamespace(jemalloc_set_decay_ms=waits.append)
    during: list[int] = []
    trimmed = mock.Mock()

    with (
        mock.patch.object(rewrite, "PASS_FILES", 3),
        mock.patch.object(heap, "pa", arrow),
        mock.patch.object(service_module, "trim_freed", trimmed),
    ):
        report = table.compact(should_stop=lambda: during.append(waits[-1]) or False)
    assert set(during) == {0}
    assert waits[-1] == 1000
    assert trimmed.call_count == len(report.snapshots) > 1


def test_footers_do_not_add_up_with_the_files(
    make: Callable[..., _Rows], monkeypatch: pytest.MonkeyPatch
) -> None:
    table = make()
    table.ids(*range(18))
    monkeypatch.setattr(heap, "_FOOTERS_AT_ONCE", 1)
    alive: list[int] = []

    def count() -> bool:
        alive.append(sum(type(one) is pq.FileMetaData for one in gc.get_objects(generation=0)))
        return False

    gc.collect()
    gc.disable()  # what the collector would do by itself depends on everything else
    try:
        table.compact(should_stop=count)
    finally:
        gc.enable()
    assert max(alive) < 15  # those in use: several are read at the same time


@pytest.mark.parametrize("dry_run", [False, True])
def test_a_compaction_can_be_stopped_while_it_reads_footers(
    make: Callable[..., _Rows], dry_run: bool
) -> None:
    table = make()
    table.ids(*range(5))
    real = same_rows.read_file_metadata
    with (
        mock.patch.object(service_module, "measure_row_bytes", return_value=9),
        mock.patch.object(same_rows, "read_file_metadata", side_effect=real) as read,
        mock.patch.object(rewrite.DataFileWriter, "write", side_effect=AssertionError),
        pytest.raises(CompactionStopped),
    ):
        table.compact(dry_run=dry_run, should_stop=lambda: read.called)


def test_a_comparison_can_be_stopped(make: Callable[..., _Rows]) -> None:
    table = make()
    table.ids(1, 2)
    on_disk = table.on_disk()
    real = rewrite.different_column
    with (
        mock.patch.object(rewrite, "different_column", side_effect=real) as compared,
        pytest.raises(CompactionStopped),
    ):
        table.compact(should_stop=lambda: compared.called)
    assert table.on_disk() == on_disk


def test_the_files_are_listed_once_unless_somebody_else_commits(
    make: Callable[..., _Rows],
) -> None:
    table = make()
    table.ids(*range(9))
    before = table.rows()
    with (
        mock.patch.object(rewrite, "PASS_FILES", 3),
        mock.patch.object(service_module, "files_in_order", side_effect=files_in_order) as listed,
    ):
        assert len(table.compact().snapshots) == 4
        assert listed.call_count == 1
        assert table.rows() == before
        table.ids(*range(10, 16))
        with _before_the_commit(lambda: None, lambda: table.ids(16)):
            assert len(table.compact().snapshots) > 1
        assert listed.call_count == 3
    assert (len(table.files()), len(table.rows())) == (1, 16)
    assert _unused(table) == set()


def test_an_error_after_a_pass_tells_what_was_committed(make: Callable[..., _Rows]) -> None:
    table = make()
    table.ids(*range(7))
    before = table.rows()
    real, calls = rewrite.copy_rows, []

    def copy(*args: object) -> object:
        calls.append(1)
        if len(calls) == 2:
            raise OSError("s3://secret/path is gone")
        return real(*args)  # ty: ignore[invalid-argument-type]

    with (
        mock.patch.object(rewrite, "PASS_FILES", 3),
        mock.patch.object(service_module, "copy_rows", side_effect=copy),
        pytest.raises(CompactionFailed) as failed,
    ):
        table.compact()
    report = failed.value.report
    assert isinstance(failed.value.__cause__, OSError) and "secret" not in str(failed.value)
    assert (report.files_before, report.files_after, report.rows) == (3, 1, 3)
    assert report.snapshots == (table.metadata().current_snapshot_id,)
    assert table.rows() == before
    assert _unused(table) == set()


def test_a_damaged_manifest_after_a_pass_is_named(make: Callable[..., _Rows]) -> None:
    table = make()
    table.ids(*range(7))
    listings = [files_in_order, mock.Mock(side_effect=ManifestLengthError("own/secret.avro"))]
    with (
        mock.patch.object(rewrite, "PASS_FILES", 3),
        mock.patch.object(
            service_module, "files_in_order", side_effect=lambda *args: listings.pop(0)(*args)
        ),
        _before_the_commit(lambda: None, lambda: table.ids(50)),
        pytest.raises(CompactionFailed) as failed,
    ):
        table.compact()
    said = MANIFEST_LENGTH.format(table="'gold.t'")
    assert str(failed.value).startswith(said) and "secret" not in str(failed.value)
    assert isinstance(failed.value.__cause__, UnsupportedTableError)
    assert len(failed.value.report.snapshots) == 1


def _audited(session: Session) -> list[dict[str, object]]:
    """Read the details of the audit entries of compactions.

    Parameters
    ----------
    session
        Database session.

    Returns
    -------
    list of dict
        The details, in no order.
    """
    found = session.scalars(
        select(AuditEvent).where(AuditEvent.event_type == AuditEventType.TABLE_COMPACTED)
    )
    return [dict(event.detail) for event in found]


def test_every_pass_is_audited_whatever_happens_after_it(
    make: Callable[..., _Rows], session: Session
) -> None:
    table = make()
    table.ids(*range(7))
    run_id = uuid.uuid4()
    with (
        mock.patch.object(rewrite, "PASS_FILES", 3),
        mock.patch.object(service_module, "copy_rows", side_effect=rewrite.copy_rows) as copy,
        pytest.raises(CompactionStopped),
    ):
        table.compact(should_stop=lambda: copy.call_count == 3, run_id=run_id)
    session.rollback()  # what is only in the session does not count
    passes = _audited(session)
    assert {one["snapshot_id"] for one in passes} == {
        snapshot.snapshot_id for snapshot in table.metadata().snapshots[-2:]
    }
    assert [(one["files_before"], one["files_after"], one["rows"]) for one in passes] == [
        (3, 1, 3),
        (3, 1, 3),
    ]
    assert {(one["outcome"], one["reason"], one["run_id"]) for one in passes} == {
        ("committed", "requested", str(run_id))
    }


def test_what_was_not_committed_is_not_audited(
    make: Callable[..., _Rows], session: Session
) -> None:
    table = make()
    table.ids(1, 2, 3)
    table.compact(dry_run=True)
    with (
        mock.patch.object(service_module, "_COMPACTION_TRIES", 1),
        _before_the_commit(lambda: table.ids(4)),
    ):
        assert table.compact().conflict
    assert _audited(session) == []


def test_a_commit_with_an_unknown_outcome_is_audited_as_unknown(
    make: Callable[..., _Rows], session: Session
) -> None:
    table = make()
    table.ids(1, 2, 3)

    def lost(catalog: CatalogService, *_: object, **__: object) -> None:
        catalog._commit_sent = True
        raise OSError("the connection is gone")

    with (
        mock.patch.object(CatalogService, "commit_table", autospec=True, side_effect=lost),
        mock.patch.object(CatalogService, "_commit_landed", side_effect=OSError("still gone")),
        pytest.raises(WriteOutcomeUnknownError, match="No row has changed either way"),
    ):
        table.compact()
    session.rollback()
    (entry,) = _audited(session)
    assert (entry["outcome"], entry["files_before"], entry["files_after"]) == ("unknown", 3, 1)
    assert len(_unused(table)) > 0  # the files may be the table's own, so they are kept


def _changed(column: str, change: Callable[[object], object]) -> Callable[..., object]:
    """Read data files with something wrong in one column.

    Parameters
    ----------
    column
        The column.
    change
        What happens to each of its values.

    Returns
    -------
    Callable
        The stand-in for `rewrite._batches`.
    """
    real = rewrite._batches

    def read(*args: object) -> Iterator[pa.RecordBatch]:
        for batch in real(*args):  # ty: ignore[invalid-argument-type]
            index = batch.schema.get_field_index(column)
            field = batch.schema.field(index)
            values = [change(value) for value in batch.column(index).to_pylist()]
            yield batch.set_column(index, field, pa.array(values, field.type))

    return read


_WRONG: dict[str, tuple[IcebergType, list[object], dict[object, object]]] = {
    "a_value_becomes_null": (LongType(), [1, 2, 3], {2: None}),
    "a_null_becomes_a_value": (LongType(), [1, None, 3], {None: 2}),
    "the_highest_value_changes": (LongType(), [1, 2, 3], {3: 2}),
    "the_lowest_text_changes": (StringType(), ["a", "b"], {"a": "A"}),
    "a_text_becomes_null": (StringType(), ["", "a"], {"": None}),
    "nan_becomes_a_number": (DoubleType(), [math.nan, 1.0], {"nan": 1.0}),
    "a_zero_loses_its_sign": (DoubleType(), [-0.0, 1.0], {"-0.0": 0.0}),
    "a_null_list_becomes_empty": (ListType(0, LongType(), False), [None, [1]], {None: []}),
    "a_null_struct_becomes_one_of_nulls": (_STRUCT, [None, {"a": 1, "my-b": "x"}], {None: {}}),
    "a_null_element_becomes_a_struct": (
        ListType(0, _STRUCT, False),
        [[None], [{"a": 1, "my-b": "x"}]],
        {"[None]": [{"a": None}]},
    ),
    "a_value_in_a_map_changes": (
        MapType(0, StringType(), 0, LongType(), False),
        [[("a", 1), ("b", 2)]],
        {"[('a', 1), ('b', 2)]": [("a", 2), ("b", 1)]},
    ),
    "a_key_in_a_map_changes": (
        MapType(0, StringType(), 0, LongType(), False),
        [[("a", 1)]],
        {"[('a', 1)]": [("b", 1)]},
    ),
    "an_element_is_lost": (
        ListType(0, LongType(), False),
        [[1, 2], [2, 1]],
        {"[1, 2]": [1], "[2, 1]": [2]},
    ),
    "a_value_in_a_struct_is_lost": (
        _STRUCT,
        [{"a": 1, "my-b": "x"}],
        {"{'a': 1, 'my-b': 'x'}": {"a": 1, "my-b": None}},
    ),
}
"""The type of a column, its values, and what the copy makes of some; those of a list, struct
or fraction by their Python notation."""


@pytest.mark.parametrize("case", _WRONG)
def test_a_copy_that_changed_something_is_never_committed(
    make: Callable[..., _Rows], case: str
) -> None:
    kind, values, changes = _WRONG[case]

    def copied(value: object) -> object:
        return changes.get(str(value) if isinstance(value, (list, dict, float)) else value, value)

    table = make(v=kind)
    table.append(*({"id": 1, "v": value} for value in values))
    table.append({"id": 1, "v": values[0]})
    on_disk, before = table.on_disk(), table.rows()
    with (
        mock.patch.object(rewrite, "_batches", side_effect=_changed("v", copied)),
        pytest.raises(UnsupportedTableError, match="values of the column `v`") as refused,
    ):
        table.compact()
    assert "gold.t" in str(refused.value)
    assert (table.on_disk(), table.rows()) == (on_disk, before)


def test_a_copy_that_lost_a_row_is_never_committed(make: Callable[..., _Rows]) -> None:
    table = make()
    table.append({"id": 1}, {"id": 2}, {"id": 3})
    table.ids(4)
    on_disk = table.on_disk()
    real = rewrite._batches
    with (
        mock.patch.object(
            rewrite,
            "_batches",
            side_effect=lambda *args: (
                batch.slice(0, max(1, batch.num_rows - 1)) for batch in real(*args)
            ),
        ),
        pytest.raises(UnsupportedTableError, match="number of rows"),
    ):
        table.compact()
    assert table.on_disk() == on_disk


def test_the_counts_of_the_footers_are_compared_as_well(make: Callable[..., _Rows]) -> None:
    table = make(v=LongType())
    table.append({"id": 1, "v": 1}, {"id": 2, "v": 2})
    table.ids(3)
    changed = _changed("v", lambda value: None)
    with (
        mock.patch.object(rewrite, "_batches", side_effect=changed),
        mock.patch.object(rewrite, "different_column", side_effect=AssertionError),
        pytest.raises(UnsupportedTableError, match="values of the column `v`"),
    ):
        table.compact()


def test_values_that_changed_places_are_never_committed(make: Callable[..., _Rows]) -> None:
    """Every count, and the lowest and the highest value, are what they were."""
    table = make(v=LongType())
    table.append(*({"id": number, "v": number} for number in range(6)))
    table.append({"id": 6, "v": 6})
    swapped: dict[object, object] = {2: 3, 3: 2}
    on_disk, before = table.on_disk(), table.rows()
    changed = _changed("v", lambda value: swapped.get(value, value))
    with (
        mock.patch.object(rewrite, "_batches", side_effect=changed),
        pytest.raises(UnsupportedTableError, match="values of the column `v`"),
    ):
        table.compact()
    assert (table.on_disk(), table.rows()) == (on_disk, before)


_NO_BOUNDS = "write.metadata.metrics.default"


@pytest.mark.parametrize("mode", ["none", "counts"])
def test_values_are_compared_when_no_manifest_states_bounds(
    make: Callable[..., _Rows], mode: str
) -> None:
    table = make(v=LongType())
    table.setting(_NO_BOUNDS, mode)
    for number in range(4):
        table.append({"id": number, "v": number + 1})
    assert not any(file.lower_bounds for file in table.files())
    before = table.rows()
    changed = _changed("v", lambda value: value * 100)  # ty: ignore[unsupported-operator]
    with (
        mock.patch.object(rewrite, "_batches", side_effect=changed),
        pytest.raises(UnsupportedTableError, match="values of the column `v`"),
    ):
        table.compact()
    assert table.rows() == before
    assert table.compact().files_after == 1
    assert table.rows() == before


@pytest.mark.parametrize(("first", "then"), [(None, "none"), ("none", "full"), ("full", "counts")])
def test_files_may_state_other_bounds_than_the_table_asks_for_now(
    make: Callable[..., _Rows], first: str | None, then: str
) -> None:
    table = make(v=StringType())
    if first is not None:
        table.setting(_NO_BOUNDS, first)
    table.append({"id": 1, "v": "a" * 40})
    table.append({"id": 2, "v": "b"})
    table.setting(_NO_BOUNDS, then)
    before = table.rows()
    assert table.compact().files_after == 1
    assert table.rows() == before


@pytest.mark.parametrize("nanoseconds", [0, 1])
def test_a_file_of_another_writer_is_compared_by_value(
    make: Callable[..., _Rows], nanoseconds: int
) -> None:
    """It has other types for the same values. A time that a copy would cut is refused."""
    table = make(t=StringType(), at=TimestampType(), l=ListType(0, LongType(), False))
    moment = datetime(1960, 1, 1, 0, 0, 0, 7)
    for number in range(3):
        table.append(*({"id": number, "t": "a", "at": moment, "l": [1, None]} for _ in range(5)))
    before = table.rows()
    path = table.files()[0].file_path.removeprefix("file://")
    data = pq.read_table(path)
    times = pa.array([time.value + nanoseconds for time in data["at"].cast("timestamp[ns]")])
    other = {
        "id": data["id"].cast(pa.int32()),
        "t": data["t"].dictionary_encode(),
        "at": times.cast(pa.timestamp("ns")),
        "l": data["l"].cast(pa.list_(data.schema.field("l").type.value_field)),
    }
    fields = [data.schema.field(name).with_type(array.type) for name, array in other.items()]
    pq.write_table(pa.table(list(other.values()), pa.schema(fields)), path, row_group_size=2)
    if nanoseconds:
        with pytest.raises(UnsupportedTableError, match="values of the column `at`"):
            table.compact()
        assert len(table.files()) == 3
    else:
        assert table.compact().files_after == 1
        assert table.rows() == before


def test_a_fault_in_the_conversion_itself_is_found(make: Callable[..., _Rows]) -> None:
    """The comparison reads both sides without it."""
    table = make(v=LongType())
    table.append({"id": 1, "v": 1}, {"id": 2, "v": 2})
    table.append({"id": 3, "v": 3})
    before = table.rows()
    real = pyiceberg_arrow._to_requested_schema

    def convert(*args: object, **others: object) -> pa.RecordBatch:
        batch = real(*args, **others)  # ty: ignore[invalid-argument-type]
        index = batch.schema.get_field_index("v")
        more = pa.array([one + 1 for one in batch.column(index).to_pylist()], pa.int64())
        return batch.set_column(index, batch.schema.field(index), more)

    with (
        mock.patch.object(pyiceberg_arrow, "_to_requested_schema", side_effect=convert),
        pytest.raises(UnsupportedTableError, match="values of the column `v`"),
    ):
        table.compact()
    assert table.rows() == before


def test_a_comparison_takes_a_few_rows_at_a_time(make: Callable[..., _Rows]) -> None:
    table = make(v=StringType())
    _loads(table, 3, rows=50)
    table.append({"id": 1, "v": "x" * 1_000})
    before, real = table.rows(), row_compare._pieces
    sides: list[list[int]] = []

    def pieces(*args: object) -> Iterator[object]:
        sizes: list[int] = []
        sides.append(sizes)
        for piece in real(*args):  # ty: ignore[invalid-argument-type]
            sizes.append(piece.rows)
            yield piece

    with (
        mock.patch.object(small_batches, "BATCH_BYTES", 10_500),
        mock.patch.object(row_compare, "_pieces", side_effect=pieces),
    ):
        assert table.compact().files_after == 1
    assert [sum(sizes) for sizes in sides] == [151, 151]
    assert max(min(sides, key=max)) == 10  # the file with the long text
    assert table.rows() == before


# What a pass may take.


def test_a_long_row_of_an_earlier_compaction_does_not_hide_small_files(
    make: Callable[..., _Rows],
) -> None:
    table = make(v=StringType())
    table.append({"id": 0, "v": "x" * 60_000})
    table.append({"id": 0})
    assert table.compact().files_after == 1  # stores 30 kB a row
    for number in range(1, 5):  # each of them seems to take 60 MB
        table.append(*({"id": number, "v": "a"} for _ in range(2_000)))
    before = table.rows()
    report = table.compact()
    assert (report.files_before, report.files_after) == (5, 1)
    assert table.rows() == before


def test_a_compaction_holds_no_more_than_its_own_limit(make: Callable[..., _Rows]) -> None:
    table = make(2**40)
    _loads(table, 9, rows=1_500)
    before = table.rows()
    with (
        mock.patch.object(rewrite, "LARGEST_TARGET", _TARGET),
        mock.patch.object(writes, "write_file", side_effect=writes.write_file) as write,
    ):
        report = table.compact()
        assert table.compact() == CompactionReport(dry_run=False)
    assert (report.files_before, report.files_after, write.call_count) == (9, 2, 2)
    assert table.rows() == before
    _loads(table, 1, rows=9_000)
    assert max(file.record_count for file in table.files()) == 9_000  # another write is as asked


def test_a_pass_ends_when_it_has_read_enough(make: Callable[..., _Rows]) -> None:
    """The smallest file has no text, so the others are larger than expected."""
    table = make(v=StringType())
    table.append({"id": 0})
    for number in range(1, 9):
        table.append({"id": number, "v": "b" * 10_000})
    before = table.rows()
    with (
        mock.patch.object(rewrite, "PASS_BYTES", 25_000),
        mock.patch.object(service_module, "choose", side_effect=choose) as chosen,
    ):
        report = table.compact()
    assert chosen.call_args_list[1].args[1] < 100  # bytes a row takes, as far as known then
    first = next(
        one for one in table.metadata().snapshots if one.snapshot_id == report.snapshots[0]
    )
    assert first.summary is not None and first.summary["deleted-data-files"] == "4"
    assert table.rows() == before


@pytest.mark.parametrize("large", [{1}, {4}, {0, 3, 8}])
def test_a_file_that_is_large_in_memory_is_left_out(
    make: Callable[..., _Rows], large: set[int]
) -> None:
    table = make(v=StringType())
    for number in range(9):
        table.append({"id": number, "v": chr(97 + number) * (70_000 if number in large else 10)})
    before = table.rows()
    with mock.patch.object(rewrite, "LARGEST_TARGET", _TARGET):
        report = table.compact()
    assert (report.files_before, report.files_after) == (9 - len(large), 1)
    assert report.note is not None and f"{len(large)} small files" in report.note
    assert len(table.files()) == len(large) + 1
    assert table.rows() == before
    assert _unused(table) == set()


@pytest.mark.parametrize(
    ("low", "high", "right"),
    [
        ("aaa", "aab", True),
        ("aaaab", "aab", True),
        ("aaaac", "aab", False),
        ("aaa", "aaaab", False),
        ("aaa", "aaa", False),
    ],
)
def test_a_cut_bound_has_to_lie_outside_a_long_text(low: str, high: str, right: bool) -> None:
    kind, field = StringType(), NestedField(1, "v", StringType(), required=False)
    file = DataFile.from_args(
        lower_bounds={1: to_bytes(kind, low)}, upper_bounds={1: to_bytes(kind, high)}
    )
    bounds = StatedBounds([file])
    bounds.look(0, 1, pa.array(["aaaab" + "b" * 1_000, "aaaab"]))
    assert bounds.is_right(0, field) is right


def test_a_file_that_is_large_in_memory_is_not_read_to_its_end(make: Callable[..., _Rows]) -> None:
    table = make(v=StringType())
    table.append(*({"id": number, "v": "b" * 30_000} for number in range(9)))
    table.ids(10, 11)
    sizes, real = [], rewrite._batches

    def read(*args: object) -> Iterator[pa.RecordBatch]:
        for batch in real(*args):  # ty: ignore[invalid-argument-type]
            for row in range(batch.num_rows):
                sizes.append(batch.slice(row, 1).nbytes)
                yield batch.slice(row, 1)

    with (
        mock.patch.object(rewrite, "LARGEST_TARGET", _TARGET),
        mock.patch.object(service_module, "measure_row_bytes", return_value=9),
        mock.patch.object(rewrite, "_batches", side_effect=read),
    ):
        assert table.compact().files_after == 1
    assert _TARGET < sum(sizes) < _TARGET + 40_000


@pytest.mark.parametrize("honest", [True, False], ids=["by its footer", "by its pages"])
@pytest.mark.parametrize("measured", [True, False])
def test_no_value_is_read_of_a_file_that_states_it_is_large_in_memory(
    make: Callable[..., _Rows], measured: bool, honest: bool
) -> None:
    """All columns count together."""
    columns = {f"v{number}": StringType() for number in range(6)}
    table = make(**columns)
    table.append(*({"id": 1, **dict.fromkeys(columns, "b" * 500)} for _ in range(40)))
    table.ids(10, 11, 12)
    path = str(max(table.files(), key=lambda file: file.record_count).file_path)
    path = path.removeprefix("file://")
    held = pq.read_table(path)
    pq.write_table(held, path, use_dictionary=False, compression="zstd")
    before, read = table.rows(), []
    real = pq.ParquetFile.iter_batches

    def counting(self: pq.ParquetFile, *args: object, **options: object) -> object:
        read.append(self.metadata.num_rows)
        return real(self, *args, **options)

    known = contextlib.nullcontext()
    if not measured:
        known = mock.patch.object(service_module, "measure_row_bytes", return_value=9)
    trusted = contextlib.nullcontext()
    if not honest:
        trusted = mock.patch.object(same_rows, "least_bytes", return_value=0)
    with (
        mock.patch.object(rewrite, "LARGEST_TARGET", _TARGET),
        mock.patch.object(pq.ParquetFile, "iter_batches", counting),
        known,
        trusted,
    ):
        report = table.compact()
    assert read and 40 not in read
    assert (report.files_before, report.files_after) == (3, 1)
    assert report.note is not None and "1 small files" in report.note
    assert table.rows() == before


def _numbers(schema: UpdateSchema) -> None:
    for number in range(100):
        schema.add_column(f"n{number}", LongType())


@pytest.mark.parametrize(
    "add",
    [
        _numbers,
        lambda schema: schema.add_column("f", FixedType(800)),
        lambda schema: schema.add_column(("l", "f"), FixedType(800)),
        lambda schema: schema.add_column(
            "s", StructType(NestedField(90, "f", FixedType(800), required=False))
        ),
    ],
    ids=["many numbers", "fixed length", "in a list", "in a struct"],
)
def test_columns_that_a_file_lacks_count_as_if_it_had_them(
    make: Callable[..., _Rows], add: Callable[[UpdateSchema], object]
) -> None:
    entry = StructType(NestedField(50, "x", LongType(), required=False))
    table = make(l=ListType(51, entry, element_required=False))
    for files in (1_000, 1, 1, 400):
        table.append(*({"id": number, "l": [{"x": 1}]} for number in range(files)))
    table.change(add)
    before, sizes, real = table.rows(), [], rewrite._batches

    def read(*args: object) -> Iterator[pa.RecordBatch]:
        for batch in real(*args):  # ty: ignore[invalid-argument-type]
            sizes.append(batch.nbytes)
            yield batch

    with (
        mock.patch.object(small_batches, "BATCH_BYTES", 40_000),
        mock.patch.object(small_batches, "_ARRAY_BYTES", 0),
        mock.patch.object(rewrite, "LARGEST_TARGET", 600_000),
        mock.patch.object(service_module, "measure_row_bytes", return_value=9),
        mock.patch.object(rewrite, "_batches", side_effect=read),
    ):
        report = table.compact()
    assert (report.files_before, report.files_after) == (3, 1)
    assert report.note is not None and "new file may: 1 small files." in report.note
    assert max(sizes) < 45_000
    assert table.rows() == before


@pytest.mark.parametrize(
    "kind",
    [
        BooleanType(),
        IntegerType(),
        DoubleType(),
        TimestampType(),
        DecimalType(5, 2),
        UUIDType(),
        FixedType(40),
        StringType(),
        BinaryType(),
        ListType(5, FixedType(40), element_required=False),
        MapType(5, StringType(), 6, LongType(), value_required=False),
        StructType(
            NestedField(7, "a", LongType(), required=False),
            NestedField(8, "b", FixedType(3), required=False),
        ),
    ],
    ids=str,
)
def test_what_a_null_takes_is_what_arrow_takes_for_it(kind: IcebergType) -> None:
    rows = 8_000
    held = pa.nulls(rows, schema_to_pyarrow(kind)).nbytes
    assert held <= rows * same_rows.null_bits(kind) / 8 + 100 <= 2 * held


def test_a_file_whose_pages_do_not_add_up_is_left_out(make: Callable[..., _Rows]) -> None:
    table = make(v=StringType())
    for number in range(4):
        table.append({"id": number, "v": "b" * (70_000 if number == 3 else 10)})
    odd = str(table.files()[1].file_path)
    real, before = small_batches._by_headers, table.rows()

    def headers(data: memoryview, *args: object) -> object:
        if bytes(data) == Path(odd.removeprefix("file://")).read_bytes():
            raise UnclearPages
        return real(data, *args)  # ty: ignore[invalid-argument-type]

    with (
        mock.patch.object(rewrite, "LARGEST_TARGET", _TARGET),
        mock.patch.object(small_batches, "_by_headers", side_effect=headers),
        mock.patch.object(service_module, "measure_row_bytes", return_value=9),
    ):
        report = table.compact()
    assert (report.files_before, report.files_after) == (2, 1)
    assert report.note is not None and "they take: 1 small files." in report.note
    assert "new file may: 1 small files." in report.note and odd not in report.note
    assert odd in {file.file_path for file in table.files()} and table.rows() == before


def test_many_files_that_are_large_in_memory_do_not_hide_the_others(
    make: Callable[..., _Rows],
) -> None:
    """More passes than there are tries end without anything to copy."""
    table = make(v=StringType())
    for number in range(10):
        table.append({"id": number, "v": "b" * 70_000})
    table.ids(10, 11)
    before = table.rows()
    with (
        mock.patch.object(rewrite, "LARGEST_TARGET", _TARGET),
        mock.patch.object(rewrite, "PASS_FILES", 2),
        mock.patch.object(service_module, "measure_row_bytes", return_value=9),
    ):
        report = table.compact()
    assert (report.files_before, report.files_after, len(table.files())) == (2, 1, 11)
    assert table.rows() == before


# What the manifest states of the new files.


def _stating(**changes: Mapping[int, object]) -> AbstractContextManager[object]:
    """Let the entries of new files state something else.

    Parameters
    ----------
    **changes
        By the entry's field, what to state for some of the table's fields.

    Returns
    -------
    contextmanager
        The patch.
    """
    real, names = writes.write_file, [one.name for one in DATA_FILE_TYPE[2].fields]

    def write(*args: object) -> Iterator[DataFile]:
        for file in real(*args):  # ty: ignore[invalid-argument-type]
            for name, values in changes.items():
                file[names.index(name)] = {**(getattr(file, name) or {}), **values}
            yield file

    return mock.patch.object(writes, "write_file", side_effect=write)


_LONG_TEXT = "x" * 30
_STATED: dict[str, tuple[PrimitiveType, list[object], str, object, bool]] = {
    "highest_number": (LongType(), [10, 40], "upper_bounds", 20, False),
    "higher_number": (LongType(), [10, 40], "upper_bounds", 41, False),
    "lowest_number": (LongType(), [10, 40], "lower_bounds", 11, False),
    "right_number": (LongType(), [10, 40], "upper_bounds", 40, True),
    "only_null": (LongType(), [None, None], "upper_bounds", 40, False),
    "day": (DateType(), [date(1960, 1, 1), date(2026, 1, 2)], "upper_bounds", 20_454, False),
    "right_day": (DateType(), [date(1960, 1, 1), date(1970, 1, 3)], "upper_bounds", 2, True),
    "time": (TimestamptzType(), [datetime(1970, 1, 1, tzinfo=UTC)] * 2, "lower_bounds", 1, False),
    "right_time": (
        TimestamptzType(),
        [datetime(1970, 1, 1, tzinfo=UTC)] * 2,
        "lower_bounds",
        0,
        True,
    ),
    "money": (DecimalType(9, 2), [Decimal("1.50")] * 2, "upper_bounds", Decimal("1.49"), False),
    "nan_left_out": (DoubleType(), [math.nan, 1.5], "upper_bounds", 1.5, True),
    "nan_in_the_way": (DoubleType(), [math.nan, 1.5], "upper_bounds", 1.0, False),
    "nan_as_a_bound": (DoubleType(), [math.nan, 1.5], "upper_bounds", math.nan, True),
    "zero": (DoubleType(), [0.0, -0.0], "lower_bounds", 0.0, True),
    "cut_text": (StringType(), [_LONG_TEXT] * 2, "upper_bounds", "x" * 15 + "y", True),
    "text_cut_too_low": (StringType(), [_LONG_TEXT] * 2, "upper_bounds", "x" * 16, False),
    "lowest_text": (StringType(), ["b", "c"], "lower_bounds", "bb", False),
    "bytes": (BinaryType(), [b"\x80", b"\x01"], "upper_bounds", b"\x7f", False),
}
"""A column's type and values, what its entry is made to state, and whether that is right."""


@pytest.mark.parametrize("case", _STATED)
def test_an_entry_that_does_not_fit_the_values_is_never_committed(
    make: Callable[..., _Rows], case: str
) -> None:
    kind, values, side, bound, right = _STATED[case]
    table = make(v=kind)
    for number, value in enumerate(values):
        table.append({"id": number, "v": value})
    on_disk, before = table.on_disk(), table.rows()
    with _stating(**{side: {2: to_bytes(kind, bound)}}):
        if right:
            assert table.compact().files_after == 1
        else:
            with pytest.raises(
                UnsupportedTableError, match=r"column `v`.* queries could miss rows"
            ):
                table.compact()
            assert table.on_disk() == on_disk
    assert table.rows() == before


@pytest.mark.parametrize("name", ["value_counts", "null_value_counts"])
def test_an_entry_with_other_counts_than_the_file_is_never_committed(
    make: Callable[..., _Rows], name: str
) -> None:
    table = make(v=LongType())
    table.append({"id": 1, "v": 1})
    table.append({"id": 2})
    with _stating(**{name: {2: 0}}), pytest.raises(UnsupportedTableError, match="could miss rows"):
        table.compact()


def test_each_of_several_new_files_is_checked_by_its_own_values(
    make: Callable[..., _Rows],
) -> None:
    table = make(_TARGET)
    _loads(table, 9, rows=1_500)
    assert table.compact().files_after == 2
    ends = {
        tuple(from_bytes(LongType(), side[1]) for side in (file.lower_bounds, file.upper_bounds))
        for file in table.files()
    }
    assert len(ends) == 2


# Files that a copy would change.


def _late(schema: UpdateSchema) -> None:
    """Add the column `late` with a default value.

    Parameters
    ----------
    schema
        The change.
    """
    schema.add_column("late", LongType(), default_value=7)


@pytest.mark.parametrize("dry_run", [False, True])
def test_a_file_without_a_column_that_has_a_default_is_not_copied(
    make: Callable[..., _Rows], dry_run: bool
) -> None:
    """Queries read NULL there. Nor is any other file, also when that one's turn is later."""
    table = make()
    table.ids(1, 2, 3)
    table.change(_late)
    on_disk = table.on_disk()
    with (
        mock.patch.object(rewrite, "PASS_FILES", 2),
        mock.patch.object(rewrite.DataFileWriter, "write", side_effect=AssertionError),
        pytest.raises(UnsupportedTableError, match="does not have the column `late`"),
    ):
        table.compact(dry_run=dry_run)
    assert table.on_disk() == on_disk


def test_files_that_have_the_column_with_a_default_are_compacted(
    make: Callable[..., _Rows],
) -> None:
    table = make()
    table.change(_late)
    table.append({"id": 1, "late": 5})
    table.append({"id": 2})
    before = table.rows()
    assert table.compact().files_after == 1
    assert table.rows() == before


@pytest.mark.parametrize("value", [7, None])
def test_a_file_without_a_former_partition_column_is_copied_only_if_that_is_null(
    make: Callable[..., _Rows], value: int | None
) -> None:
    table = make()
    table.ids(1, 2)
    files, metadata = table.files(), table.metadata()
    column = NestedField(9, "v", LongType(), required=False)
    schema = Schema(*metadata.schema().fields, column, schema_id=metadata.current_schema_id)
    spec = PartitionSpec(PartitionField(9, 1000, IdentityTransform(), "v"), spec_id=5)
    for file in files:
        file[3] = Record(value)
        file.spec_id = 5
    specs = [*metadata.partition_specs, spec]
    metadata = metadata.model_copy(update={"schemas": [schema], "partition_specs": specs})
    io = table.catalog._storage.for_environment("dev").file_io
    writer = writes.DataFileWriter(metadata, io, max_rows=None)
    if value is None:
        [new] = rewrite.copy_rows(files, metadata, io, writer, T, lambda: False).files
        found = pq.read_table(new.file_path.removeprefix("file://"))
        assert found["v"].to_pylist() == [None, None]
        return
    with pytest.raises(UnsupportedTableError, match="does not have the column `v`"):
        rewrite.copy_rows(files, metadata, io, writer, T, lambda: False)
    assert writer.attempted_paths == []


def test_a_value_filled_in_inside_a_column_is_refused_before_the_copy(
    make: Callable[..., _Rows],
) -> None:
    table = make(s=_STRUCT)
    table.append({"id": 1, "s": {"a": 1}})
    metadata = table.metadata()
    [identifier, column] = metadata.schema().fields
    assert isinstance(column.field_type, StructType)
    inside = NestedField(50, "late", LongType(), required=False, initial_default=7)
    kind = StructType(*column.field_type.fields, inside)
    schema = Schema(identifier, NestedField(column.field_id, "s", kind, required=False))
    changed = metadata.model_copy(update={"schemas": [schema]})
    io = table.catalog._storage.for_environment("dev").file_io
    writer = writes.DataFileWriter(changed, io, max_rows=None)
    with pytest.raises(
        UnsupportedTableError, match="does not have the column `s`, or a field inside"
    ):
        rewrite.copy_rows(table.files(), changed, io, writer, T, lambda: False)
    assert writer.attempted_paths == []


def test_a_file_without_field_ids_is_refused_before_the_copy(make: Callable[..., _Rows]) -> None:
    table = make()
    table.ids(1, 2)
    table.setting("schema.name-mapping.default", '[{"field-id": 1, "names": ["id"]}]')
    path = Path(table.files()[0].file_path.removeprefix("file://"))
    pq.write_table(
        pq.read_table(path).replace_schema_metadata().cast(pa.schema({"id": "int64"})), path
    )
    with (
        mock.patch.object(rewrite.DataFileWriter, "write", side_effect=AssertionError),
        pytest.raises(UnsupportedTableError, match="which column of the table"),
    ):
        table.compact()


@pytest.mark.parametrize(("pass_files", "dry_run"), [(1_000, False), (2, False), (2, True)])
def test_a_file_that_does_not_state_its_nulls_is_not_copied(
    make: Callable[..., _Rows], pass_files: int, dry_run: bool
) -> None:
    """Nor is any other file, also when it is only the turn of a later pass."""
    table = make(v=LongType())
    table.ids(3, 4)
    table.append({"id": 1, "v": 1})
    table.append({"id": 2, "v": 2})
    path = next(
        path for path in table.root.rglob("*.parquet") if pq.read_table(path)["id"][0].as_py() == 2
    )
    pq.write_table(pq.read_table(path), path, write_statistics=["id"])
    on_disk = table.on_disk()
    with (
        mock.patch.object(rewrite, "PASS_FILES", pass_files),
        mock.patch.object(rewrite.DataFileWriter, "write", side_effect=AssertionError),
        pytest.raises(UnsupportedTableError, match="how many values and nulls its column `v`"),
    ):
        table.compact(dry_run=dry_run)
    assert table.on_disk() == on_disk


@pytest.mark.parametrize("wrong", ["rows", "not_parquet"])
def test_a_file_that_is_not_what_its_manifest_says_is_not_copied(
    make: Callable[..., _Rows], wrong: str
) -> None:
    table = make()
    table.ids(1, 2)
    path = Path(table.files()[0].file_path.removeprefix("file://"))
    if wrong == "rows":
        kept = pq.read_table(path)
        pq.write_table(pa.concat_tables([kept, kept]), path)
    else:
        path.write_bytes(b"x" * 100)
    with pytest.raises(UnsupportedTableError, match="could not be read"):
        table.compact()
