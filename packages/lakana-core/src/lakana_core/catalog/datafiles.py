"""Listing the data files of an Iceberg table's current snapshot, or of a named one.

This is generic Iceberg manifest-walking logic — it belongs beside
`catalog/metadata.py`, not in `lakana-worker`, so any future caller that needs a
table's current files (not only the query executor) reuses the same function
rather than re-implementing manifest traversal.
"""

from __future__ import annotations

import contextlib
import functools
import io
import itertools
import sys
import threading
import weakref
from collections import OrderedDict, deque
from collections.abc import Callable, Generator, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import cast

from pyiceberg.io import FileIO, InputFile, OutputFile
from pyiceberg.manifest import (
    DataFileContent,
    ManifestEntry,
    ManifestFile,
    read_manifest_list,
)
from pyiceberg.table.metadata import TableMetadata

from lakana_core.errors import CheckedSnapshotGoneError, UnsupportedTableError, ValidationError

SNAPSHOT_NOT_IN_METADATA = "The snapshot to read is no longer in the table's metadata."
"""The text of `CheckedSnapshotGoneError` when `list_data_files` is asked for a snapshot the
metadata does not hold.

It names no table, because the listing knows none. `CatalogService.load_table_at_check` looks
for the snapshot first and words the refusal with the table's name, so this one is reached only
by a caller that lists from metadata it did not get from there.
"""


MANIFEST_READERS = 8
"""How many manifests of one snapshot are fetched side by side from an object store."""

_FETCHED_AHEAD = 2 * MANIFEST_READERS
"""The most manifests that are fetched and not yet parsed."""

_FETCHED_AHEAD_BYTES = 16 * 1024 * 1024
"""The most bytes of them, so that large manifests are read one after the other. It holds whatever
length a manifest list states, because no more than that is read (`_read_whole`)."""

_ENTRY_BYTES = 400
"""What a manifest in `ManifestCache` takes besides its paths and their tuple, rounded up."""


class ManifestLengthError(Exception):
    """A manifest's length differs from the one its manifest list states.

    The text names no file and no table, because the listing knows only paths: a caller that knows
    the table says which one it is, in the words of `MANIFEST_LENGTH`.
    """


MANIFEST_LENGTH = (
    "Table {table} cannot be read: a manifest (a file of Iceberg metadata) of the snapshot to read "
    "does not have the length its manifest list states. The file is damaged or was replaced; "
    "restore it from a backup of the storage."
)
"""What a query, a write or a maintenance run that meets `ManifestLengthError` is answered."""


class ManifestCache:
    """The live data files of manifests that were read before, bounded by bytes.

    Iceberg never changes a manifest once it is written, so what one names can be kept. Only
    that is kept: no metadata file, no manifest list, no refusal and no failure, so a manifest
    with a delete file, or one that cannot be read or does not have its stated length, is read
    again each time. What a caller may see is never decided here: `list_data_files` checks the
    path of every manifest first, known or not, and its callers authorize and check the data files
    on every call.

    `nested_fields` keeps what it learns from a manifest here too, under a name of its own, so one
    bound holds for both.

    The least recently used ones go first. Threads may share one cache.

    Parameters
    ----------
    max_bytes
        The most memory the entries take, by the size of their strings and containers.
    """

    def __init__(self, max_bytes: int) -> None:
        self._max_bytes = max_bytes
        self._bytes = 0
        self._lock = threading.Lock()
        self._files: OrderedDict[tuple[object, ...], tuple[tuple[str, ...], int]] = OrderedDict()

    @staticmethod
    def _key(access: bytes, manifest: ManifestFile) -> tuple[object, ...]:
        """Name a manifest, and everything that decides who can open it.

        The length and the adding snapshot that the manifest list states are part of the name: a
        second line of defence against a writer that puts another file at the same place.

        Parameters
        ----------
        access
            See `ManifestMemory`.
        manifest
            The manifest, as the manifest list describes it.

        Returns
        -------
        tuple
            The key.
        """
        return (
            access,
            manifest.manifest_path,
            manifest.manifest_length,
            manifest.added_snapshot_id,
        )

    @staticmethod
    def _size(manifest: ManifestFile, files: tuple[str, ...]) -> int:
        """Measure the memory an entry takes.

        Parameters
        ----------
        manifest
            The manifest, whose path is part of the key.
        files
            Its live data files.

        Returns
        -------
        int
            Bytes.
        """
        strings = sum(map(sys.getsizeof, files)) + sys.getsizeof(manifest.manifest_path)
        return _ENTRY_BYTES + sys.getsizeof(files) + strings

    def get(self, access: bytes, manifest: ManifestFile) -> tuple[str, ...] | None:
        """Look up the live data files of a manifest.

        Parameters
        ----------
        access
            See `ManifestMemory`.
        manifest
            The manifest.

        Returns
        -------
        tuple of str or None
            Their paths, or `None` when they are not known.
        """
        key = self._key(access, manifest)
        with self._lock:
            entry = self._files.get(key)
            if entry is None:
                return None
            self._files.move_to_end(key)
            return entry[0]

    def put(self, access: bytes, manifest: ManifestFile, files: tuple[str, ...]) -> None:
        """Keep the live data files of a manifest that was read to its end.

        Parameters
        ----------
        access
            See `ManifestMemory`.
        manifest
            The manifest.
        files
            Their paths.
        """
        key = self._key(access, manifest)
        size = self._size(manifest, files)
        with self._lock:
            replaced = self._files.pop(key, None)
            if replaced is not None:
                self._bytes -= replaced[1]
            self._files[key] = (files, size)
            self._bytes += size
            while self._bytes > self._max_bytes:
                _, (_, dropped) = self._files.popitem(last=False)
                self._bytes -= dropped


@dataclass(frozen=True)
class ManifestMemory:
    """A cache of manifests, for one way of opening them.

    Parameters
    ----------
    cache
        The cache.
    access
        Stands for everything that decides whether the reader's storage can open a manifest: the
        environment, its storage and its credentials (`ResolvedStorage.access_digest`). What was
        read with one is not known to another.
    """

    cache: ManifestCache
    access: bytes


class _LiveDeleteError(Exception):
    """A manifest names a live delete file."""


def _read_whole(manifest: ManifestFile, file_io: FileIO) -> bytes:
    """Read a manifest, and refuse one whose length differs from the stated one.

    Every manifest is read here, local or remote, before anything of it is parsed or kept. At most
    one byte more than stated is read, so the stated length bounds the memory it takes.

    Parameters
    ----------
    manifest
        The manifest, as the manifest list describes it.
    file_io
        Reads it.

    Returns
    -------
    bytes
        Its content.

    Raises
    ------
    ManifestLengthError
        If the file is shorter or longer than the manifest list states.
    """
    stated = manifest.manifest_length
    pieces: list[bytes] = []
    left = stated + 1
    with file_io.new_input(manifest.manifest_path).open() as file:
        # In pieces: a reader may set aside as much memory as it is asked for, and the stated
        # length may be far more than there is.
        while left > 0 and (piece := file.read(min(left, _FETCHED_AHEAD_BYTES))):
            pieces.append(piece)
            left -= len(piece)
    if left != 1:
        raise ManifestLengthError("A manifest's length differs from the one its list states.")
    return b"".join(pieces)


def _read_manifest(
    manifest: ManifestFile, content: bytes, memory: ManifestMemory | None
) -> tuple[str, ...]:
    """Parse the live data files of one manifest, and remember them.

    Parameters
    ----------
    manifest
        The manifest.
    content
        All its bytes (`_read_whole`).
    memory
        Where to keep the answer.

    Returns
    -------
    tuple of str
        Their paths.

    Raises
    ------
    _LiveDeleteError
        If it names a live delete file.
    """
    paths = []
    fetched = cast("FileIO", FetchedFile(content))
    for entry in manifest.fetch_manifest_entry(fetched, discard_deleted=True):
        # `discard_deleted=True` already excludes `DELETED`-status entries, so a delete manifest
        # whose entries are all superseded reaches here as an empty list and never trips this.
        # Checked on the entry's own `data_file.content`, not the manifest's `content` field, so a
        # delete entry is caught regardless of which manifest happens to carry it.
        if entry.data_file.content != DataFileContent.DATA:
            raise _LiveDeleteError
        paths.append(entry.data_file.file_path)
    files = tuple(paths)
    if memory is not None:
        memory.cache.put(memory.access, manifest, files)
    return files


class KeptManifests:
    """The bytes of manifests that were read and checked, for one caller that needs them again.

    Iceberg never changes a manifest once it is written. Above the limit nothing more is kept,
    and a manifest that is not kept is read again.

    Parameters
    ----------
    limit
        The most bytes to keep.
    """

    def __init__(self, limit: int = 0) -> None:
        self.limit = limit
        self._contents: dict[str, bytes] = {}
        self._size = 0
        self._lock = threading.Lock()

    @contextlib.contextmanager
    def with_room(self, limit: int) -> Generator[KeptManifests]:
        """Know the same manifests for a while, with room for more. This one stays as it is.

        Parameters
        ----------
        limit
            The most bytes to keep there.

        Yields
        ------
        KeptManifests
            The other one. It is empty afterwards: pyiceberg's objects refer to each other, so
            whatever holds it may stay long after its last use.
        """
        more = KeptManifests(limit)
        more._contents, more._size = dict(self._contents), self._size
        try:
            yield more
        finally:
            more._contents, more._size = {}, 0

    def get(self, manifest: ManifestFile) -> bytes | None:
        """Give what was kept of a manifest.

        Parameters
        ----------
        manifest
            The manifest, as the manifest list describes it.

        Returns
        -------
        bytes or None
            Its content; `None` if it was not kept or had another length than is stated now.
        """
        content = self._contents.get(manifest.manifest_path)
        return content if content and len(content) == manifest.manifest_length else None

    def put(self, manifest: ManifestFile, content: bytes) -> None:
        """Keep a manifest, if there is room.

        Parameters
        ----------
        manifest
            The manifest.
        content
            All its bytes (`_read_whole`).
        """
        with self._lock:
            known = len(self._contents.get(manifest.manifest_path, b""))
            size = self._size - known + len(content)
            if size <= self.limit:
                self._contents[manifest.manifest_path], self._size = content, size


class FetchedFile:
    """One file in memory, with as much of a `FileIO` as reading a manifest needs.

    Parameters
    ----------
    content
        The file's bytes.
    """

    def __init__(self, content: bytes) -> None:
        self._content = content

    def new_input(self, location: str) -> FetchedFile:
        """Give the file, whatever it is called.

        Parameters
        ----------
        location
            Not looked at.

        Returns
        -------
        FetchedFile
            This one.
        """
        return self

    def open(self, seekable: bool = True) -> io.BytesIO:
        """Open it.

        Parameters
        ----------
        seekable
            Not looked at.

        Returns
        -------
        io.BytesIO
            The bytes.
        """
        return io.BytesIO(self._content)


def may_hold_live_files(manifest: ManifestFile) -> bool:
    """Say whether a manifest can hold a live file, by what its manifest list states.

    A write leaves out the manifests for which this is `False`, as pyiceberg's own append does,
    and a commit that states so for a manifest with live files is refused. Both ask here.

    Parameters
    ----------
    manifest
        The manifest, as the manifest list describes it.

    Returns
    -------
    bool
        `False` if neither added nor existing files are stated. A count that is left out, as
        format version 1 allows, says nothing, so it counts as `True`.
    """
    return manifest.has_added_files() or manifest.has_existing_files()


def manifest_entries(manifest: ManifestFile, file_io: FileIO) -> list[ManifestEntry]:
    """Read the live entries of a manifest, and refuse one that does not have its stated length.

    Every place that decides from a manifest what is read, kept or deleted reads it through here,
    or through `CheckedManifests` when pyiceberg does the reading.

    Parameters
    ----------
    manifest
        The manifest, as the manifest list describes it.
    file_io
        Reads it.

    Returns
    -------
    list of ManifestEntry
        Every entry that is not `DELETED`.

    Raises
    ------
    ManifestLengthError
        If the file is shorter or longer than the manifest list states.
    """
    return entries_in(manifest, _read_whole(manifest, file_io))


def entries_in(manifest: ManifestFile, content: bytes) -> list[ManifestEntry]:
    """Parse the live entries of a manifest.

    Parameters
    ----------
    manifest
        The manifest, as the manifest list describes it.
    content
        All its bytes, of the stated length (`manifest_contents`).

    Returns
    -------
    list of ManifestEntry
        Every entry that is not `DELETED`.
    """
    fetched = cast("FileIO", FetchedFile(content))
    return manifest.fetch_manifest_entry(fetched, discard_deleted=True)


class CheckedManifests(FileIO):
    """A `FileIO` for pyiceberg's scans and writes that refuses a manifest of another length.

    pyiceberg opens a manifest by its path alone. This knows the length that a snapshot's manifest
    list states for each, and reads those as `manifest_entries` does. Any other file, a data file
    or a manifest the write itself has just written, goes to the `FileIO` behind it.

    It does not own that `FileIO`: the caller does, and so decides when its clients close.

    Parameters
    ----------
    file_io
        The environment's `FileIO`. The caller holds it for as long as it uses this object.
    metadata
        The table's metadata; its current snapshot is the one that is scanned or built on.
    kept
        What is known of its manifests, and where to keep those that are read. By default every
        one is read each time pyiceberg opens it.
    """

    def __init__(
        self, file_io: FileIO, metadata: TableMetadata, kept: KeptManifests | None = None
    ) -> None:
        super().__init__(file_io.properties)
        self._owned_elsewhere = weakref.ref(file_io)
        self._snapshot = metadata.current_snapshot()
        self._kept = kept or KeptManifests()

    @property
    def _file_io(self) -> FileIO:
        """The `FileIO` behind this one.

        Returns
        -------
        FileIO
            The caller's.

        Raises
        ------
        RuntimeError
            If the caller let go of it.
        """
        file_io = self._owned_elsewhere()
        if file_io is None:
            raise RuntimeError("the FileIO behind this table was let go of before its last use")
        return file_io

    @functools.cached_property
    def _list(self) -> bytes:
        """The snapshot's manifest list, read once however often pyiceberg opens it.

        Returns
        -------
        bytes
            Its content; empty for a table without a snapshot.
        """
        if self._snapshot is None:
            return b""
        with self._file_io.new_input(self._snapshot.manifest_list).open() as file:
            return file.read()

    @functools.cached_property
    def _stated(self) -> dict[str, ManifestFile]:
        """The manifests of the snapshot by their paths.

        Returns
        -------
        dict
            Empty for a table without a snapshot.
        """
        if self._snapshot is None:
            return {}
        listed = read_manifest_list(cast("InputFile", FetchedFile(self._list)))
        return {manifest.manifest_path: manifest for manifest in listed}

    def new_input(self, location: str) -> InputFile:
        """Open a file for reading.

        Parameters
        ----------
        location
            Its URI.

        Returns
        -------
        InputFile
            For a manifest of the snapshot, its checked content.

        Raises
        ------
        ManifestLengthError
            If it is a manifest that is shorter or longer than the manifest list states.
        """
        if self._snapshot is not None and location == self._snapshot.manifest_list:
            return cast("InputFile", FetchedFile(self._list))
        manifest = self._stated.get(location)
        if manifest is None:
            return self._file_io.new_input(location)
        content = self._kept.get(manifest)
        if content is None:
            content = _read_whole(manifest, self._file_io)
            self._kept.put(manifest, content)
        return cast("InputFile", FetchedFile(content))

    def new_output(self, location: str) -> OutputFile:
        """Open a file for writing.

        Parameters
        ----------
        location
            Its URI.

        Returns
        -------
        OutputFile
            The file.
        """
        return self._file_io.new_output(location)

    def delete(self, location: str | InputFile | OutputFile) -> None:
        """Delete a file.

        Parameters
        ----------
        location
            The file.
        """
        self._file_io.delete(location)


def manifest_contents(manifests: Sequence[ManifestFile], file_io: FileIO) -> Generator[bytes]:
    """Read manifests in order: from an object store, several are fetched ahead.

    The threads only fetch. Parsing is Python code, and threads that parse as well wait for each
    other at every small read: that was slower than one manifest after the other
    (docs/agent/performance.md). Local files are not worth a thread.

    Parameters
    ----------
    manifests
        The manifests.
    file_io
        Reads them.

    Yields
    ------
    bytes
        The content of one manifest each. An error of a fetch is raised in that manifest's turn.
    """
    largest = max((manifest.manifest_length for manifest in manifests), default=0)
    ahead = min(_FETCHED_AHEAD, _FETCHED_AHEAD_BYTES // max(largest, 1), len(manifests))
    if ahead < 2 or manifests[0].manifest_path.startswith(("file:", "/")):
        for manifest in manifests:
            yield _read_whole(manifest, file_io)
        return
    pool = ThreadPoolExecutor(min(ahead, MANIFEST_READERS), "manifests")
    try:
        rest = iter(manifests)
        waiting = deque(
            pool.submit(_read_whole, each, file_io) for each in itertools.islice(rest, ahead)
        )
        while waiting:
            content = waiting.popleft().result()
            waiting.extend(
                pool.submit(_read_whole, each, file_io) for each in itertools.islice(rest, 1)
            )
            yield content
    finally:
        pool.shutdown(cancel_futures=True)


def _live_files(
    manifests: Sequence[ManifestFile], file_io: FileIO, memory: ManifestMemory | None
) -> Iterator[tuple[str, ...]]:
    """Give the live data files of each manifest, in order.

    Parameters
    ----------
    manifests
        The manifests, whose paths the caller has checked.
    file_io
        Reads those that are not known.
    memory
        What is known from earlier calls.

    Yields
    ------
    tuple of str
        The paths of one manifest. An error of a manifest is raised in its turn, so the first in
        the order of the list decides.
    """
    known = [
        None if memory is None else memory.cache.get(memory.access, manifest)
        for manifest in manifests
    ]
    missing = [each for each, files in zip(manifests, known, strict=True) if files is None]
    with contextlib.closing(manifest_contents(missing, file_io)) as contents:
        for manifest, files in zip(manifests, known, strict=True):
            yield _read_manifest(manifest, next(contents), memory) if files is None else files


@dataclass(frozen=True)
class _Refusals:
    """The texts of the three refusals of what a snapshot holds.

    Parameters
    ----------
    manifest_list
        The snapshot's manifest list lies outside the table's location.
    manifest
        One of its manifests does.
    delete_file
        It has a live row-level delete file.
    """

    manifest_list: str
    manifest: str
    delete_file: str


_OF_THE_CURRENT_SNAPSHOT = _Refusals(
    manifest_list="A table's current snapshot manifest list lies outside its location.",
    manifest="A table's manifest lies outside its location.",
    delete_file=(
        "A table's current snapshot has a live row-level delete file; "
        "Lakana's query engine does not apply deletes yet."
    ),
)
"""The refusals when the current snapshot is listed."""

_OF_A_NAMED_SNAPSHOT = _Refusals(
    manifest_list="The manifest list of the snapshot to read lies outside the table's location.",
    manifest="A manifest of the snapshot to read lies outside the table's location.",
    delete_file=(
        "The snapshot to read has a live row-level delete file; "
        "Lakana's query engine does not apply deletes yet."
    ),
)
"""The refusals when a named snapshot is listed: it need not be the current one."""


def list_data_files(
    metadata: TableMetadata,
    file_io: FileIO,
    *,
    is_valid_path: Callable[[str], bool] | None = None,
    snapshot_id: int | None = None,
    memory: ManifestMemory | None = None,
) -> list[str]:
    """List the absolute paths of every live data file in a table's current snapshot.

    With `snapshot_id`, the files of that snapshot instead: what the table held when the
    snapshot was written, whether or not a branch or a tag still names it.

    Parameters
    ----------
    metadata
        The table's current Iceberg metadata.
    file_io
        Used to read the snapshot's manifest list and manifests.
    is_valid_path
        Called on the manifest-list path of the snapshot that is listed, and again on
        every manifest's own path, before either is read. `None` (the default) skips the check, for
        a caller with no table location to confine against; `lakana_worker.pipeline` always
        supplies one, built from `lakana_core.storage.resolver.is_within_location`.
        A manifest is Iceberg's own metadata, not the catalog's, so nothing
        about a data file's own path being confined (checked separately, by
        every caller of this function) stops a manifest list or a manifest
        that itself lives outside the table's location from being read in
        the first place.
    snapshot_id
        The snapshot to list. `None` (the default) lists the current snapshot. A named
        snapshot is looked up among all the metadata holds, so one that only a tag keeps is
        found, also in a table that has no current snapshot. The same path checks and the same
        refusal of delete files apply to it.
    memory
        What earlier calls read, for a caller that lists often. The manifest list is read on
        every call all the same, with the caller's own credentials. `None` (the default) reads
        every manifest.

    Returns
    -------
    list of str
        Absolute URIs of every data file the listed snapshot references,
        excluding files a manifest marks as deleted. Empty if the table has no
        current snapshot (nothing has ever been written to it) and none is named.

    Raises
    ------
    CheckedSnapshotGoneError
        If `snapshot_id` is given and the metadata holds no such snapshot (maintenance removed
        it). The text names no table: `SNAPSHOT_NOT_IN_METADATA`.
    ValidationError
        If `is_valid_path` is given and rejects the manifest-list path of the
        snapshot that is listed (the current one, or the named one), or any
        manifest's own path.
    ManifestLengthError
        If a manifest is shorter or longer than the manifest list states. Nothing of it is parsed
        or kept.
    UnsupportedTableError
        If the snapshot that is listed has any live position- or equality-delete
        file. Applying deletes is out of scope for now; returning data
        files while silently ignoring the deletes that apply to them would
        return rows the writer meant removed, so this is refused outright
        rather than read wrong. A delete manifest whose entries are all
        `DELETED` (superseded, never live) does not trigger this.

    Notes
    -----
    The three refusals of what a snapshot holds are worded for the snapshot that was listed:
    the texts of the current snapshot are unchanged, and a named snapshot is never called the
    current one.
    """
    if snapshot_id is None:
        if metadata.current_snapshot_id is None:
            return []
        # `test_datafiles.py` only exercises the empty-snapshot branch above at
        # the pure-unit level (no catalog, no session); the manifest-walking
        # branch below is exercised through `lakana_worker.tests.test_pipeline`
        # instead, via `CatalogService.commit_table` against real pyiceberg
        # transactions and SQLite + a temp-directory storage root — a "unit"
        # tier test by this repo's marker convention (no testcontainers), even
        # though it is a heavier fixture than `test_datafiles.py`'s own.
        snapshot = next(
            s for s in metadata.snapshots if s.snapshot_id == metadata.current_snapshot_id
        )
    else:
        # Not through `current_snapshot_id`: a failed first build leaves a table without a
        # branch, and its snapshot is then held by a tag alone.
        named = metadata.snapshot_by_id(snapshot_id)
        if named is None:
            raise CheckedSnapshotGoneError(SNAPSHOT_NOT_IN_METADATA)
        snapshot = named
    texts = _OF_THE_CURRENT_SNAPSHOT if snapshot_id is None else _OF_A_NAMED_SNAPSHOT
    if is_valid_path is not None and not is_valid_path(snapshot.manifest_list):
        raise ValidationError(texts.manifest_list)
    # Not through `snapshot.manifests`, which answers from a cache of pyiceberg's that knows a
    # manifest by its path alone, whatever the environment and whatever this list says of it.
    manifests = list(read_manifest_list(file_io.new_input(snapshot.manifest_list)))
    valid = is_valid_path or (lambda path: True)
    readable = list(itertools.takewhile(lambda each: valid(each.manifest_path), manifests))
    try:
        paths = [path for files in _live_files(readable, file_io, memory) for path in files]
    except _LiveDeleteError:
        raise UnsupportedTableError(texts.delete_file) from None
    if len(readable) < len(manifests):
        # Nothing from it on was read. What stands before it was, so that a snapshot with two
        # reasons to refuse it is refused for the first.
        raise ValidationError(texts.manifest)
    return paths
