"""A compaction reads each manifest once, and keeping what it read changes nothing it writes."""

from __future__ import annotations

import os
import random
import uuid
from collections.abc import Callable, Iterable, Iterator, Mapping
from concurrent.futures import Future
from pathlib import Path
from typing import cast
from unittest import mock

import pyarrow as pa
import pytest
from compaction_test_helpers import live_files, ref_of, rows_of
from pyiceberg.avro import file as avro_file
from pyiceberg.catalog.memory import InMemoryCatalog
from pyiceberg.exceptions import ValidationException
from pyiceberg.io import FileIO, InputFile
from pyiceberg.manifest import (
    DataFile,
    DataFileContent,
    FileFormat,
    ManifestFile,
    read_manifest_list,
)
from pyiceberg.partitioning import PartitionField, PartitionSpec
from pyiceberg.schema import Schema
from pyiceberg.table.metadata import TableMetadata
from pyiceberg.table.update import AddSnapshotUpdate
from pyiceberg.table.update.snapshot import _OverwriteFiles
from pyiceberg.transforms import IdentityTransform
from pyiceberg.typedef import Record
from pyiceberg.types import LongType, NestedField, StringType
from pyiceberg.utils.concurrent import ExecutorFactory

from lakana_core.auth import PrincipalRef
from lakana_core.catalog import compaction, datafiles, rewrite
from lakana_core.catalog import service as service_module
from lakana_core.catalog.compaction import ReplaceFiles, stage_compaction
from lakana_core.catalog.datafiles import (
    CheckedManifests,
    FetchedFile,
    KeptManifests,
    ManifestLengthError,
)
from lakana_core.catalog.rewrite import CompactionStopped, files_in_order
from lakana_core.catalog.service import CatalogService
from lakana_core.config import StorageConfig
from lakana_core.models import WriteMode

REF = ref_of("gold.t")


class _AtOnce:
    """An executor that runs everything in the caller's thread, in order."""

    def submit(self, run: Callable[..., object], *args: object) -> Future[object]:
        """Run a function.

        Parameters
        ----------
        run
            The function.
        *args
            Its arguments.

        Returns
        -------
        Future
            Done.
        """
        done: Future[object] = Future()
        done.set_result(run(*args))
        return done

    def map(self, run: Callable[..., object], *args: Iterable[object]) -> Iterator[object]:
        """Run a function for each element.

        Parameters
        ----------
        run
            The function.
        *args
            Its arguments.

        Returns
        -------
        Iterator
            What it gave.
        """
        return map(run, *args)


def _manifest(path: str, length: int) -> ManifestFile:
    """Describe a manifest as a manifest list does.

    Parameters
    ----------
    path
        Its path.
    length
        Its length.

    Returns
    -------
    ManifestFile
        The description.
    """
    return mock.Mock(manifest_path=path, manifest_length=length)


@pytest.fixture
def table(catalog: CatalogService, principal: PrincipalRef, tmp_path: Path) -> CatalogService:
    """Provide `gold.t`: 5 loads, so 5 data files and 5 manifests.

    Parameters
    ----------
    catalog
        The catalog.
    principal
        The acting principal.
    tmp_path
        The storage root.

    Returns
    -------
    CatalogService
        The catalog.
    """
    storage = StorageConfig(scheme="file", root=f"file://{tmp_path / 'lake'}")
    catalog.create_environment(principal, name="dev", storage=storage)
    catalog.create_table(principal, REF, schema=Schema(NestedField(1, "id", LongType())))
    for one in range(5):
        rows = pa.table({"id": [one]})
        catalog.write_batches(
            principal,
            REF,
            mode=WriteMode.APPEND,
            schema=rows.schema,
            batches=iter(rows.to_batches()),
        )
    return catalog


def _opened(manifests: list[ManifestFile], read: mock.Mock) -> list[int]:
    """Count how often each manifest was read from storage.

    Parameters
    ----------
    manifests
        The manifests.
    read
        The spy on `_read_whole`.

    Returns
    -------
    list of int
        One number each.
    """
    paths = [
        manifest.manifest_path
        for manifest, file_io in (call.args for call in read.call_args_list)
        if not isinstance(file_io, CheckedManifests)  # which reads through the same function
    ]
    return [paths.count(manifest.manifest_path) for manifest in manifests]


@pytest.mark.parametrize(
    ("beside_rows", "staging", "times"), [(2**21, 2**24, 1), (9_000, 2**24, 2), (0, 0, 3)]
)
def test_a_manifest_is_read_once_unless_there_is_no_room(
    table: CatalogService, principal: PrincipalRef, beside_rows: int, staging: int, times: int
) -> None:
    before = table.load_table(principal, REF)
    snapshot = before.metadata.current_snapshot()
    assert snapshot is not None
    manifests = snapshot.manifests(table._storage.for_environment("dev").file_io)
    with (
        mock.patch.object(service_module, "KEPT_MANIFEST_BYTES", beside_rows),
        mock.patch.object(compaction, "STAGING_BYTES", staging),
        mock.patch.object(datafiles, "_read_whole", side_effect=datafiles._read_whole) as read,
    ):
        table.compact(principal, REF)
    assert _opened(manifests, read) == [times] * 5
    after = table.load_table(principal, REF)
    assert len(live_files(table, after)) == 1
    assert sorted(rows_of(table, after).column("id").to_pylist()) == [0, 1, 2, 3, 4]


def _staged(
    metadata: TableMetadata,
    io: FileIO,
    kept: KeptManifests,
    *,
    removed: list[DataFile],
    added: list[DataFile],
) -> dict[str, bytes]:
    """Stage one compaction with ids and times that are always the same.

    Parameters
    ----------
    metadata
        The table's metadata.
    io
        Its storage, a local directory.
    kept
        The manifests that are known.
    removed
        The files that are swapped out.
    added
        The files that take their place.

    Returns
    -------
    dict
        The new manifests and the manifest list by path, which are removed again, and the update.
    """
    metadata_dir = Path(metadata.location.removeprefix("file://")) / "metadata"
    earlier = set(metadata_dir.iterdir())
    chance = random.Random(7)
    with (
        mock.patch.object(uuid, "uuid4", lambda: uuid.UUID(int=chance.getrandbits(128))),
        mock.patch.object(avro_file, "os", mock.Mock(wraps=os, urandom=chance.randbytes)),
        mock.patch.object(ExecutorFactory, "get_or_create", _AtOnce),
        mock.patch("time.time", lambda: 2e9),
    ):
        _, updates = stage_compaction(
            metadata, "metadata.json", io, removed=removed, added=added, kept=kept
        )
    add = updates[0]
    assert isinstance(add, AddSnapshotUpdate)
    written = {}
    for path in sorted(set(metadata_dir.iterdir()) - earlier):
        written[f"file://{path}"] = path.read_bytes()
        path.unlink()
    return {**written, "update": add.model_dump_json().encode()}


def _by_pyiceberg(
    metadata: TableMetadata, io: FileIO, *, removed: list[DataFile], added: list[DataFile]
) -> dict[str, bytes]:
    """Stage the same with pyiceberg's own step, from manifests that are read each time.

    Parameters
    ----------
    metadata
        As for `_staged`.
    io
        As for `_staged`.
    removed
        As for `_staged`.
    added
        As for `_staged`.

    Returns
    -------
    dict
        As `_staged`.
    """
    with (
        mock.patch.object(compaction, "STAGING_BYTES", 0),
        mock.patch.object(ReplaceFiles, "_deleted_entries", _OverwriteFiles._deleted_entries),
    ):
        return _staged(metadata, io, KeptManifests(), removed=removed, added=added)


def test_what_is_written_is_the_same_to_the_byte(
    table: CatalogService, principal: PrincipalRef
) -> None:
    loaded = table.load_table(principal, REF)
    io = table._storage.for_environment("dev").file_io
    kept = KeptManifests(2**20)
    files_in_order(loaded.metadata, io, "gold.t", lambda path: True, lambda: False, kept)
    snapshot = loaded.metadata.current_snapshot()
    assert snapshot is not None
    manifests = snapshot.manifests(io)
    # Three files are left as they are: their manifests are in the new list too.
    files = live_files(table, loaded)
    removed, added = files[:2], files[:1]
    with mock.patch.object(datafiles, "_read_whole", side_effect=datafiles._read_whole) as read:
        with_kept = _staged(loaded.metadata, io, kept, removed=removed, added=added)
    assert _opened(manifests, read) == [0] * 5
    assert len(with_kept) > 2
    assert with_kept == _by_pyiceberg(loaded.metadata, io, removed=removed, added=added)


def _entries(written: dict[str, bytes]) -> dict[str, tuple[int, list[str]]]:
    """Parse the manifests that were written.

    Parameters
    ----------
    written
        What `_staged` gave.

    Returns
    -------
    dict
        The partition spec and the sorted entries of each, by its path. pyiceberg writes the
        entries that stay from a set, so their order says nothing.
    """
    (listed,) = (path for path in written if "/snap-" in path)
    return {
        manifest.manifest_path: (
            manifest.partition_spec_id,
            sorted(
                repr(
                    (
                        entry.status,
                        entry.snapshot_id,
                        entry.sequence_number,
                        entry.file_sequence_number,
                        # Statistics are parsed when they are first looked at.
                        [
                            dict(value) if isinstance(value, Mapping) else value
                            for value in entry.data_file._data
                        ],
                    )
                )
                for entry in manifest.fetch_manifest_entry(
                    cast(FileIO, FetchedFile(written[manifest.manifest_path])),
                    discard_deleted=False,
                )
            ),
        )
        for manifest in read_manifest_list(cast(InputFile, FetchedFile(written[listed])))
    }


def test_two_partition_specs_and_manifests_of_which_a_part_stays(tmp_path: Path) -> None:
    catalog = InMemoryCatalog("test", warehouse=f"file://{tmp_path}")
    catalog.create_namespace("gold")
    schema = Schema(
        NestedField(1, "id", LongType()),
        NestedField(2, "place", StringType()),
        NestedField(3, "half", LongType()),
    )
    by_place = PartitionSpec(PartitionField(2, 1000, IdentityTransform(), "place"))
    table = catalog.create_table("gold.t", schema, partition_spec=by_place)
    rows = pa.table({"id": [1, 2, 3], "place": ["a", "b", "c"], "half": [0, 1, 0]})
    table.append(rows)
    with table.update_spec() as change:
        change.add_field("half", IdentityTransform(), "half")
    table.append(rows)
    metadata, io, kept = table.metadata, table.io, KeptManifests(2**20)
    files = files_in_order(metadata, io, "gold.t", lambda path: True, lambda: False, kept)
    assert [file.spec_id for file in files] == [0, 0, 0, 1, 1, 1]

    removed, added = [*files[:2], *files[3:5]], files[3:4]  # one file of each manifest stays
    ours = _staged(metadata, io, kept, removed=removed, added=added)
    theirs = _by_pyiceberg(metadata, io, removed=removed, added=added)
    assert ours["update"] == theirs["update"]
    assert _entries(ours) == _entries(theirs)
    counts = sorted((spec, len(entries)) for spec, entries in _entries(ours).values())
    # For each spec what stays and what goes, and the new file.
    assert counts == [(0, 1), (0, 2), (1, 1), (1, 1), (1, 2)]


def test_a_file_that_the_table_does_not_have_cannot_be_swapped_out(
    table: CatalogService, principal: PrincipalRef
) -> None:
    loaded = table.load_table(principal, REF)
    (first, *_) = live_files(table, loaded)
    stranger = DataFile.from_args(
        content=DataFileContent.DATA,
        file_path="file:///elsewhere",
        file_format=FileFormat.PARQUET,
        partition=Record(),
        record_count=1,
        file_size_in_bytes=1,
    )
    stranger.spec_id = first.spec_id
    with pytest.raises(ValidationException, match="elsewhere"):
        stage_compaction(
            loaded.metadata,
            loaded.metadata_location,
            table._storage.for_environment("dev").file_io,
            removed=[stranger],
            added=[first],
        )


def test_a_manifest_of_another_length_is_refused_when_listing(
    table: CatalogService, principal: PrincipalRef
) -> None:
    loaded = table.load_table(principal, REF)
    snapshot = loaded.metadata.current_snapshot()
    assert snapshot is not None
    io = table._storage.for_environment("dev").file_io
    path = Path(snapshot.manifests(io)[2].manifest_path.removeprefix("file://"))
    path.write_bytes(path.read_bytes()[:-1])
    with pytest.raises(ManifestLengthError):
        files_in_order(
            loaded.metadata, io, "gold.t", lambda path: True, lambda: False, KeptManifests(2**20)
        )


def test_listing_stops_between_two_manifests(
    table: CatalogService, principal: PrincipalRef
) -> None:
    real = rewrite.entries_in
    with (
        mock.patch.object(rewrite, "entries_in", side_effect=real) as parsed,
        pytest.raises(CompactionStopped),
    ):
        table.compact(principal, REF, should_stop=lambda: parsed.called)
    assert parsed.call_count == 1


def test_what_is_kept_stays_below_the_limit() -> None:
    kept = KeptManifests(10)
    first, second, third = (_manifest(name, 5) for name in "abc")
    for manifest in (first, second, third, first):
        kept.put(manifest, b"12345")
    assert [kept.get(one) for one in (first, second, third)] == [b"12345", b"12345", None]
    with kept.with_room(15) as more:
        more.put(third, b"12345")
        assert more.get(first) == more.get(third) == b"12345"
    assert more.get(first) is more.get(third) is None
    assert kept.get(third) is None  # the smaller one did not grow


def test_a_kept_manifest_serves_only_the_length_that_is_stated() -> None:
    kept = KeptManifests(10)
    kept.put(_manifest("a", 5), b"12345")
    assert kept.get(_manifest("a", 6)) is None
