"""Tests for listing an Iceberg table's current data files."""

import gc
import io
import threading
import tracemalloc
from collections.abc import Callable
from pathlib import Path
from typing import cast

import pytest
from pyarrow.fs import LocalFileSystem
from pyiceberg.io import FileIO
from pyiceberg.io.pyarrow import PyArrowFile
from pyiceberg.manifest import (
    DataFile,
    DataFileContent,
    FileFormat,
    ManifestEntry,
    ManifestEntryStatus,
    ManifestFile,
    read_manifest_list,
    write_manifest,
    write_manifest_list,
)
from pyiceberg.partitioning import UNPARTITIONED_PARTITION_SPEC
from pyiceberg.schema import Schema
from pyiceberg.table.metadata import TableMetadata, new_table_metadata
from pyiceberg.table.snapshots import Snapshot
from pyiceberg.table.sorting import UNSORTED_SORT_ORDER
from pyiceberg.typedef import Record
from pyiceberg.types import LongType, NestedField
from sqlalchemy.orm import Session

from lakana_core.auth import AllowAllAuthorization
from lakana_core.bootstrap import ensure_bootstrap_principal
from lakana_core.catalog import datafiles
from lakana_core.catalog.datafiles import (
    KeptManifests,
    ManifestCache,
    ManifestLengthError,
    ManifestMemory,
    list_data_files,
)
from lakana_core.catalog.rewrite import StopRequested, files_in_order
from lakana_core.catalog.service import CatalogService
from lakana_core.config import StorageConfig
from lakana_core.errors import UnsupportedTableError, ValidationError
from lakana_core.identifiers import NamespacePath, TableRef
from lakana_core.storage.resolver import StorageResolver


def test_a_table_with_no_snapshot_has_no_data_files(tmp_path: Path, session: Session) -> None:
    """A table that has never been written to has no data to list."""
    catalog = CatalogService(session, StorageResolver(session), AllowAllAuthorization())
    # Persisted, not a bare `PrincipalRef`:
    # `create_environment` now records an `AuditEvent` whose `principal_id`
    # is a foreign key onto `principals.id`, enforced even though nullable.
    principal = ensure_bootstrap_principal(session, "admin")
    catalog.create_environment(
        principal,
        name="dev",
        storage=StorageConfig(scheme="file", root=f"file://{tmp_path}", options={}),
    )
    ref = TableRef(environment="dev", namespace=NamespacePath.from_parts(["gold"]), name="sales")
    created = catalog.create_table(
        principal, ref, schema=Schema(NestedField(1, "id", LongType(), required=True))
    )
    resolved = StorageResolver(session).for_environment("dev")

    assert list_data_files(created.metadata, resolved.file_io) == []


class _Store:
    """An object store on a local directory, which notes what is opened.

    Parameters
    ----------
    directory
        Where the files lie.
    """

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.opened: list[str] = []
        self.on_open: Callable[[], object] = lambda: None

    def new_output(self, location: str) -> PyArrowFile:
        """Give a file by its URL, to write or to read.

        Parameters
        ----------
        location
            The URL.

        Returns
        -------
        PyArrowFile
            The file.
        """
        name = location.rsplit("/", 1)[1]
        return PyArrowFile(location, str(self.directory / name), LocalFileSystem())

    def new_input(self, location: str) -> PyArrowFile:
        """Give a file to read, and note it.

        Parameters
        ----------
        location
            The URL.

        Returns
        -------
        PyArrowFile
            The file.
        """
        if not location.endswith("list.avro"):
            self.opened.append(location)
            self.on_open()
        return self.new_output(location)


_INSIDE = "s3://lake/t"


def _snapshot(store: _Store, *names: str) -> TableMetadata:
    """Write a table whose snapshot lists manifests with one entry each.

    Parameters
    ----------
    store
        Where to.
    *names
        One for each manifest, in the order of the list. ``delete`` holds a delete file,
        ``missing`` does not exist, and ``outside`` lies outside the table's location.

    Returns
    -------
    TableMetadata
        The table.
    """
    schema = Schema(NestedField(1, "id", LongType()))
    table = new_table_metadata(schema, UNPARTITIONED_PARTITION_SPEC, UNSORTED_SORT_ORDER, _INSIDE)
    manifests = []
    for name in names:
        place = "s3://lake/other" if name == "outside" else _INSIDE
        output = store.new_output(f"{place}/{name}.avro")
        content = DataFileContent.POSITION_DELETES if name == "delete" else DataFileContent.DATA
        file = DataFile.from_args(
            content=content,
            file_path=f"{_INSIDE}/{name}.parquet",
            file_format=FileFormat.PARQUET,
            partition=Record(),
            record_count=1,
            file_size_in_bytes=1,
        )
        with write_manifest(2, table.spec(), schema, output, 1, "null") as writer:
            writer.add(ManifestEntry.from_args(status=ManifestEntryStatus.ADDED, data_file=file))
        manifests.append(writer.to_manifest_file())
        if name == "missing":
            (store.directory / "missing.avro").unlink()
    listed = f"{_INSIDE}/list.avro"
    with write_manifest_list(2, store.new_output(listed), 1, None, 1, "null") as writer:
        writer.add_manifests(manifests)
    snapshot = Snapshot(snapshot_id=1, sequence_number=1, timestamp_ms=1, manifest_list=listed)
    return table.model_copy(update={"snapshots": [snapshot], "current_snapshot_id": 1})


def _list(table: TableMetadata, store: _Store, memory: ManifestMemory | None = None) -> list[str]:
    """List a table's files with the check of the location that every query makes.

    Parameters
    ----------
    table
        The table.
    store
        Where it lies.
    memory
        What is known.

    Returns
    -------
    list of str
        The names of the files.
    """
    paths = list_data_files(
        table,
        cast(FileIO, store),
        is_valid_path=lambda path: path.startswith(f"{_INSIDE}/"),
        memory=memory,
    )
    return [Path(path).stem for path in paths]


def test_manifests_are_fetched_side_by_side_and_listed_in_their_order(tmp_path: Path) -> None:
    names = [f"part{number}" for number in range(20)]
    store = _Store(tmp_path)
    table = _snapshot(store, *names)
    # Each fetch waits for a second one: one after the other would end in an error.
    store.on_open = threading.Barrier(2, timeout=20).wait
    assert _list(table, store) == names


def test_a_compaction_fetches_manifests_side_by_side_too(tmp_path: Path) -> None:
    names = [f"part{number}" for number in range(20)]
    store = _Store(tmp_path)
    table = _snapshot(store, *names)
    store.on_open = threading.Barrier(2, timeout=20).wait
    io, kept = cast(FileIO, store), KeptManifests(2**20)
    files = files_in_order(table, io, "gold.t", lambda path: True, lambda: False, kept)
    assert [Path(file.file_path).stem for file in files] == names
    assert sorted(store.opened) == sorted(f"{_INSIDE}/{name}.avro" for name in names)


def test_a_compaction_stops_between_manifests_that_are_fetched_side_by_side(
    tmp_path: Path,
) -> None:
    store = _Store(tmp_path)
    table = _snapshot(store, *(f"part{number}" for number in range(40)))
    asked: list[int] = []

    def third_time() -> bool:
        asked.append(len(asked))
        return len(asked) == 3

    with pytest.raises(StopRequested):
        files_in_order(
            table, cast(FileIO, store), "gold.t", lambda path: True, third_time, KeptManifests()
        )
    # Those that were asked for ahead of the third one at most, however fast they come.
    assert len(store.opened) <= 2 + datafiles._FETCHED_AHEAD


def test_large_manifests_are_read_one_after_the_other(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _Store(tmp_path)
    table = _snapshot(store, "a", "b", "c")
    monkeypatch.setattr(datafiles, "_FETCHED_AHEAD_BYTES", 1)
    threads: set[int] = set()
    store.on_open = lambda: threads.add(threading.get_ident())
    assert _list(table, store) == ["a", "b", "c"]
    assert threads == {threading.get_ident()}


@pytest.mark.parametrize(
    ("names", "error", "text"),
    [
        (("a", "delete", "outside"), UnsupportedTableError, "live row-level delete file"),
        (("a", "outside", "delete"), ValidationError, "manifest lies outside its location"),
        (("a", "missing", "delete"), FileNotFoundError, "missing"),
        (("a", "delete", "missing"), UnsupportedTableError, "live row-level delete file"),
    ],
)
def test_the_first_problem_in_the_list_is_the_one_that_is_told(
    tmp_path: Path, names: tuple[str, ...], error: type[Exception], text: str
) -> None:
    store = _Store(tmp_path)
    table = _snapshot(store, *names)
    memory = ManifestMemory(ManifestCache(100_000), b"access")
    for _ in range(2):  # the second time "a" is known
        with pytest.raises(error, match=text):
            _list(table, store, memory)
    assert not [path for path in store.opened if "outside" in path]


def test_known_manifests_take_no_more_than_their_room(tmp_path: Path) -> None:
    store = _Store(tmp_path)
    table = _snapshot(store, "a", "b", "c")
    room_for_two = ManifestMemory(ManifestCache(1_400), b"access")
    for _ in range(2):
        assert _list(table, store, room_for_two) == ["a", "b", "c"]
    opened = [Path(path).stem for path in store.opened]
    assert sorted(opened[:3]) == ["a", "b", "c"]  # side by side, so in any order
    assert opened[3:] == ["a"]  # the oldest went

    store.opened.clear()
    none = ManifestMemory(ManifestCache(100), b"access")
    for _ in range(2):
        assert _list(table, store, none) == ["a", "b", "c"]
    assert len(store.opened) == 6


def test_another_file_at_the_place_of_a_known_manifest_is_read(tmp_path: Path) -> None:
    store = _Store(tmp_path)
    memory = ManifestMemory(ManifestCache(100_000), b"access")
    assert _list(_snapshot(store, "a"), store, memory) == ["a"]
    table = _snapshot(store, "a-longer-name")
    (tmp_path / "a-longer-name.avro").rename(tmp_path / "a.avro")
    listed = cast(FileIO, store).new_input(f"{_INSIDE}/list.avro")
    (manifest,) = read_manifest_list(listed)
    manifest[0] = f"{_INSIDE}/a.avro"
    with write_manifest_list(2, store.new_output(listed.location), 1, None, 1, "null") as writer:
        writer.add_manifests([manifest])
    assert _list(table, store, memory) == ["a-longer-name"]


def _cuts(content: bytes) -> dict[str, bytes]:
    """Give a manifest of one block in lengths it does not have.

    Parameters
    ----------
    content
        The whole file.

    Returns
    -------
    dict
        What was done to it, and the result.
    """
    marker = content[-16:]
    return {
        "cut after the header": content[: content.index(marker) + 16],
        "cut inside the block": content[:-40],
        "cut before the last marker": content[:-16],
        "cut inside the last marker": content[:-7],
        "one byte short": content[:-1],
        "empty": b"",
        "one byte more": content + b"\0",
        "written twice": content * 2,
    }


@pytest.mark.parametrize("beside", [(), ("b", "c")], ids=["alone", "among others"])
def test_a_manifest_of_another_length_is_refused_and_never_kept(
    tmp_path: Path, beside: tuple[str, ...]
) -> None:
    store = _Store(tmp_path)
    table = _snapshot(store, "a", *beside)
    file = tmp_path / "a.avro"
    whole = file.read_bytes()
    memory = ManifestMemory(ManifestCache(100_000), b"access")
    for name, content in _cuts(whole).items():
        file.write_bytes(content)
        with pytest.raises(ManifestLengthError):
            _list(table, store, memory)
        file.write_bytes(whole)
        fresh = ManifestMemory(memory.cache, name.encode())
        assert _list(table, store, fresh) == ["a", *beside], name
    assert _list(table, store, memory) == ["a", *beside]


class _Large(io.BytesIO):
    """A file of 1 MB that notes how much of it was read.

    Parameters
    ----------
    taken
        Gets the length of every read.
    """

    def __init__(self, taken: list[int]) -> None:
        super().__init__(bytes(1_000_000))
        self._taken = taken

    def read(self, size: int | None = -1, /) -> bytes:
        """Read, and note it.

        Parameters
        ----------
        size
            The most bytes, all without it.

        Returns
        -------
        bytes
            They.
        """
        piece = super().read(size)
        self._taken.append(len(piece))
        return piece


@pytest.mark.parametrize("stated", [1, 0, -1, -2, 999_999])
def test_no_more_of_a_manifest_is_read_than_its_list_states(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stated: int
) -> None:
    """The memory of what is fetched ahead follows from the stated lengths, true or not."""
    store = _Store(tmp_path)
    table = _snapshot(store, *(f"part{number}" for number in range(40)))
    listed = store.new_output(f"{_INSIDE}/list.avro")
    manifests = list(read_manifest_list(listed))
    for manifest in manifests:
        manifest[1] = stated
    with write_manifest_list(2, listed, 1, None, 1, "null") as writer:
        writer.add_manifests(manifests)
    taken: list[int] = []
    open_real = PyArrowFile.open

    def opened(self: PyArrowFile, seekable: bool = True) -> object:
        return open_real(self, seekable) if "list" in self.location else _Large(taken)

    monkeypatch.setattr(PyArrowFile, "open", opened)
    with pytest.raises(ManifestLengthError):
        _list(table, store)
    assert sum(taken) <= datafiles._FETCHED_AHEAD * max(stated + 1, 0) * 2


def test_a_stated_length_far_beyond_the_file_takes_no_memory(tmp_path: Path) -> None:
    store = _Store(tmp_path)
    _snapshot(store, "a")
    (manifest,) = read_manifest_list(store.new_output(f"{_INSIDE}/list.avro"))
    manifest[1] = 2**62
    with pytest.raises(ManifestLengthError):
        datafiles._read_whole(manifest, cast(FileIO, store))


@pytest.mark.parametrize("name", ["p" * 1_000, "\N{GRINNING FACE}" * 240, "part-0001.parquet"])
@pytest.mark.parametrize("files", [0, 1, 100])
def test_the_room_of_the_known_manifests_is_real_memory(name: str, files: int) -> None:
    room = 500_000
    cache = ManifestCache(room)

    def fill() -> None:
        for number in range(3 * room // (400 + 60 * files)):
            manifest = ManifestFile.from_args(
                manifest_path=f"{_INSIDE}/{number}-{name}.avro",
                manifest_length=100_000 + number,
                added_snapshot_id=2**60 + number,
            )
            paths = tuple(f"{_INSIDE}/{number}/{each}-{name}" for each in range(files))
            cache.put(b"access", manifest, paths)

    tracemalloc.start()
    try:
        fill()
        gc.collect()
        used, _ = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert 0.6 * room < used < 1.1 * room
