"""Copy the rows of a table's small data files into fewer files of normal size.

What needs no session: which tables can be compacted, which files are taken, the copy itself with
its proof (`same_rows`), and the report. `CatalogService.compact` runs the passes and commits.

A file is small when its rows would take less than a quarter of the target in memory. The target
is that of every streamed write (`write_limits.target_file_bytes`), at most `LARGEST_TARGET`,
because one target is held in memory. It is a size in memory, not on disk: a table that compresses
well has finished files of every size on disk. What a row takes is measured, and the snapshot of a
compaction keeps it for the next one (`ROW_BYTES`).
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import closing
from dataclasses import asdict, dataclass, field
from types import MappingProxyType
from typing import Any

import pyarrow as pa
from pyiceberg.io import FileIO
from pyiceberg.manifest import DataFile, DataFileContent
from pyiceberg.table.metadata import TableMetadata

from lakana_core.catalog.datafiles import KeptManifests, entries_in, manifest_contents
from lakana_core.catalog.keep_values import conversion
from lakana_core.catalog.page_headers import UnclearPages
from lakana_core.catalog.row_compare import different_column
from lakana_core.catalog.same_rows import (
    difference,
    read_facts,
    refuse_difference,
    refuse_wrong_statement,
)
from lakana_core.catalog.small_batches import LargeInMemory, read_small_batches
from lakana_core.catalog.stated_bounds import StatedBounds
from lakana_core.catalog.write_limits import (
    DEFAULT_WRITE_BIN_BYTES,
    for_writing,
    target_file_bytes,
)
from lakana_core.catalog.writes import DataFileWriter, refuse_unwritable
from lakana_core.compaction_mark import compaction_of, row_bytes_of
from lakana_core.errors import LakanaError, UnsupportedTableError

PASS_BYTES = 2 * 1024 * 1024 * 1024
"""How much one pass reads, in memory size: it ends after the file that reaches this."""

PASS_FILES = 1_000
"""How many files one pass takes at most."""

KEPT_MANIFEST_BYTES = 2 * 1024 * 1024
"""The most bytes of manifests in memory beside the rows, so that they are not read twice: about
350 loads of a table with 16 columns, fewer with more columns. If a table has more, none is kept."""

PASS_FIELDS = 100_000
"""How many fields the files of a pass have together at most, two files aside. Each costs memory of
its own, however few rows a file has."""

LARGEST_TARGET = DEFAULT_WRITE_BIN_BYTES
"""The largest file a compaction writes, in memory size, whatever size the table asks for."""

_SMALL_PART = 4
"""A file is small below this part of the target size."""

_MEASURED = 3
"""How many files are read to learn what a row takes in memory."""

_NEWER_FORMAT = (
    "{table!r} has Iceberg format version {version}, whose rows have ids that a compaction would "
    "have to keep. Lakana cannot do that yet."
)
_DELETE_FILES = (
    "{table!r} has row-level delete files: some rows in its data files are deleted, and a "
    "compaction would have to leave them out. Lakana cannot do that yet. Write all rows of the "
    "table again (an overwrite) to get rid of them."
)
_FOREIGN_FILES = (
    "{table!r} has a data file outside its own location, or lists one twice, so its files stay "
    "as they are."
)
_LARGE_IN_MEMORY = (
    "Left as they are, because each takes more memory than a whole new file may: {count} small "
    "files."
)
_UNCLEAR = (
    "Left as they are, because their pages do not tell how much memory they take: {count} small "
    "files."
)


@dataclass(frozen=True)
class CompactionReport:
    """What a compaction did, or for a dry run would do.

    Parameters
    ----------
    dry_run
        Whether nothing was changed.
    files_before
        How many small files it took that were there when it began.
    files_after
        How many files took their place; for a dry run an estimate.
    rows
        How many rows they hold.
    bytes_before
        The size of the small files.
    bytes_after
        The size of the files that took their place; 0 for a dry run.
    snapshots
        The snapshots committed, one for each pass.
    note
        Why it did nothing or stopped early, if it did. Never compare it.
    conflict
        Whether it gave way to somebody who writes to the table: worth another try later.
    """

    dry_run: bool
    files_before: int = 0
    files_after: int = 0
    rows: int = 0
    bytes_before: int = 0
    bytes_after: int = 0
    snapshots: tuple[int, ...] = ()
    note: str | None = None
    conflict: bool = False

    def to_json(self) -> dict[str, Any]:
        """Give the report as it is stored on the run.

        Returns
        -------
        dict
            Its fields; `snapshots` as a list.
        """
        return {**asdict(self), "snapshots": list(self.snapshots)}


@dataclass
class Progress:
    """What a compaction has done so far.

    Parameters
    ----------
    dry_run
        Whether nothing is changed.
    taken
        The replaced files that were there when it began, by path.
    ours
        The files that hold their rows now.
    snapshots
        The snapshots committed.
    left_out
        The files that were not copied (`Copied`).
    """

    dry_run: bool
    taken: dict[str, DataFile] = field(default_factory=dict)
    ours: dict[str, DataFile] = field(default_factory=dict)
    snapshots: list[int] = field(default_factory=list)
    left_out: dict[str, str] = field(default_factory=dict)

    def committed(self, snapshot_id: int, copied: Copied) -> None:
        """Note a pass.

        Parameters
        ----------
        snapshot_id
            Its snapshot.
        copied
            Its files.
        """
        for file in copied.replaced:
            if self.ours.pop(file.file_path, None) is None:
                self.taken[file.file_path] = file
        self.ours |= {file.file_path: _without_columns(file) for file in copied.files}
        self.snapshots.append(snapshot_id)
        self.left_out |= copied.left_out

    def report(self, note: str | None = None, *, conflict: bool = False) -> CompactionReport:
        """Report it.

        Parameters
        ----------
        note
            Why it ends here. The files left out are added to it.
        conflict
            Whether somebody else came first.

        Returns
        -------
        CompactionReport
            The report.
        """
        why = list(self.left_out.values())
        notes = [text.format(count=why.count(text)) for text in sorted(set(why))]
        note = " ".join(filter(None, [note, *notes])) or None
        return CompactionReport(
            dry_run=self.dry_run,
            files_before=len(self.taken),
            files_after=len(self.ours),
            rows=sum(file.record_count for file in self.taken.values()),
            bytes_before=sum(file.file_size_in_bytes for file in self.taken.values()),
            bytes_after=sum(file.file_size_in_bytes for file in self.ours.values()),
            snapshots=tuple(self.snapshots),
            note=note,
            conflict=conflict,
        )


class CompactionStopped(LakanaError):
    """A compaction was asked to stop and did, between two commits.

    Parameters
    ----------
    report
        What it had done by then. It stays, and a later run continues.
    """

    def __init__(self, report: CompactionReport) -> None:
        super().__init__("The compaction was stopped before it finished.")
        self.report = report


class CompactionFailed(LakanaError):
    """A compaction failed after it had committed something.

    Without a commit the error itself is raised. Here it is the cause.

    Parameters
    ----------
    report
        What was committed before. It stays.
    cause
        What went wrong then.
    """

    def __init__(self, report: CompactionReport, cause: Exception) -> None:
        why = str(cause) if isinstance(cause, LakanaError) else "It failed."
        super().__init__(
            f"{why} Before that, the compaction had replaced {report.files_before} files, and "
            "that stays."
        )
        self.report = report


class NothingGained(Exception):
    """The files taken fill more than half as many new ones.

    Parameters
    ----------
    row_bytes
        How many bytes a row takes in memory, measured until then; `None` if none was copied.
    left_out
        The files that were not copied (`Copied`).
    copied
        How many files were copied until then.
    """

    def __init__(
        self,
        row_bytes: int | None,
        left_out: Mapping[str, str] = MappingProxyType({}),
        copied: int = 0,
    ) -> None:
        super().__init__("Not worth a compaction.")
        self.row_bytes, self.left_out, self.copied = row_bytes, left_out, copied

    @property
    def goes_on(self) -> bool:
        """Whether another try has fewer files to look at, so that trying comes to an end."""
        return self.copied < 2 and bool(self.left_out)


class StopRequested(Exception):
    """The copy was asked to stop."""


@dataclass(frozen=True)
class Copied:
    """The files of one pass.

    Parameters
    ----------
    replaced
        The files whose rows they hold.
    files
        The new files.
    row_bytes
        How many bytes a row took in memory.
    left_out
        The files that were not copied: path to the note that says why, with a place for their
        number. Each is small on disk, but fills more than a whole new file in memory, or does not
        tell what it takes.
    """

    replaced: Sequence[DataFile]
    files: list[DataFile]
    row_bytes: int
    left_out: Mapping[str, str] = field(default_factory=dict)


def refuse_uncompactable(metadata: TableMetadata, table: str) -> None:
    """Refuse a table that cannot be compacted, by its metadata alone.

    Parameters
    ----------
    metadata
        The table's metadata.
    table
        Its dotted name.

    Raises
    ------
    UnsupportedTableError
        If its format version is above 2.
    ValidationError
        If Lakana cannot write its files (`writes.refuse_unwritable`), or a number in its write
        properties is none (`write_limits.for_writing`).
    """
    if metadata.format_version > 2:
        raise UnsupportedTableError(
            _NEWER_FORMAT.format(table=table, version=metadata.format_version)
        )
    refuse_unwritable(metadata)
    for_writing(metadata)


def compaction_target(metadata: TableMetadata) -> int:
    """Say how many bytes of Arrow data the files that a compaction writes should hold.

    Parameters
    ----------
    metadata
        The table's metadata.

    Returns
    -------
    int
        `write_limits.target_file_bytes`, at most `LARGEST_TARGET`.
    """
    return target_file_bytes(metadata, LARGEST_TARGET)


def _asking(should_stop: Callable[[], bool]) -> Callable[[], None]:
    """Turn the question whether to stop into a step that ends the work.

    Parameters
    ----------
    should_stop
        The question.

    Returns
    -------
    Callable
        Raises `StopRequested` when the answer is `True`.
    """

    def go_on() -> None:
        if should_stop():
            raise StopRequested

    return go_on


def files_in_order(
    metadata: TableMetadata,
    file_io: FileIO,
    table: str,
    is_own: Callable[[str], bool],
    should_stop: Callable[[], bool],
    kept: KeptManifests,
) -> list[DataFile]:
    """List a table's live data files, the oldest first.

    Parameters
    ----------
    metadata
        The table's metadata.
    file_io
        Reads the table's storage.
    table
        Its dotted name.
    is_own
        Whether a path lies in the table's own location. No other is opened or copied: that would
        give the table's readers rows that are not the table's.
    should_stop
        Asked before each manifest.
    kept
        Gets the manifests for the commit (`compaction.stage_compaction`), if it has room for all.

    Returns
    -------
    list of DataFile
        The files in the order of the commits that added them, so that what was loaded together
        stays together.

    Raises
    ------
    UnsupportedTableError
        If the table has a live row-level delete file, a file that is not its own, or a file
        that is listed twice.
    StopRequested
        If `should_stop` answered `True`.
    """
    go_on = _asking(should_stop)
    snapshot = metadata.current_snapshot()
    if snapshot is None:
        return []
    if not is_own(snapshot.manifest_list):
        raise UnsupportedTableError(_FOREIGN_FILES.format(table=table))
    found: list[tuple[int, DataFile]] = []
    manifests = snapshot.manifests(file_io)
    if not all(is_own(manifest.manifest_path) for manifest in manifests):  # before one is read
        raise UnsupportedTableError(_FOREIGN_FILES.format(table=table))
    fit = sum(manifest.manifest_length for manifest in manifests) <= kept.limit
    with closing(manifest_contents(manifests, file_io)) as contents:
        for manifest in manifests:
            go_on()
            content = next(contents)
            if fit:
                kept.put(manifest, content)
            for entry in entries_in(manifest, content):
                if entry.data_file.content != DataFileContent.DATA:
                    raise UnsupportedTableError(_DELETE_FILES.format(table=table))
                found.append((entry.sequence_number or 0, _without_columns(entry.data_file)))
    found.sort(key=lambda one: one[0])
    files = [file for _, file in found]
    paths = {file.file_path for file in files}
    if len(paths) != len(files) or not all(map(is_own, paths)):
        raise UnsupportedTableError(_FOREIGN_FILES.format(table=table))
    return files


def _without_columns(file: DataFile) -> DataFile:
    """Describe a data file without what is stated about its columns.

    Of a table with thousands of columns that would be most of the memory that a list of its files
    takes. Neither the copy nor the commit, which reads the manifests itself, goes by it.

    Parameters
    ----------
    file
        The file, from a manifest.

    Returns
    -------
    DataFile
        The same file.
    """
    short = DataFile.from_args(
        content=file.content,
        file_path=file.file_path,
        file_format=file.file_format,
        partition=file.partition,
        record_count=file.record_count,
        file_size_in_bytes=file.file_size_in_bytes,
    )
    short.spec_id = file.spec_id
    return short


def small_files(files: Sequence[DataFile], row_bytes: int, target: int) -> list[DataFile]:
    """Pick the small ones among data files.

    Parameters
    ----------
    files
        The files.
    row_bytes
        How many bytes a row takes in memory.
    target
        How many a file should hold.

    Returns
    -------
    list of DataFile
        Those below a quarter of the target, in memory and also on disk: a row can take far more
        in one file than in the others.
    """
    return [
        file
        for file in files
        if max(file.record_count * row_bytes, file.file_size_in_bytes) * _SMALL_PART < target
    ]


def files_of_a_pass(fields: int) -> int:
    """Say how many files one pass may take.

    Parameters
    ----------
    fields
        How many fields the table has.

    Returns
    -------
    int
        `PASS_FILES`, or fewer for a table with many fields (`PASS_FIELDS`), but at least 2.
    """
    return min(PASS_FILES, max(2, PASS_FIELDS // max(1, fields)))


def choose(
    files: Sequence[DataFile], row_bytes: int, target: int, fields: int = 1
) -> list[DataFile]:
    """Choose the files of the next pass.

    Parameters
    ----------
    files
        The table's live files, in the order of `files_in_order`.
    row_bytes
        How many bytes a row takes in memory.
    target
        How many a file should hold.
    fields
        How many fields the table has.

    Returns
    -------
    list of DataFile
        The first small files, up to `PASS_BYTES` and `files_of_a_pass`. Empty when that would not
        at least halve their number, so that compacting a table twice does nothing the second time.
    """
    taken: list[DataFile] = []
    total, most = 0, files_of_a_pass(fields)
    for file in small_files(files, row_bytes, target):
        size = file.record_count * row_bytes
        if len(taken) == most or (taken and total + size > PASS_BYTES):
            break
        taken.append(file)
        total += size
    if not any(file.record_count for file in taken) or 2 * expected_files(total, target) > len(
        taken
    ):
        return []
    return taken


def refuse_uncopyable(
    files: Sequence[DataFile],
    metadata: TableMetadata,
    file_io: FileIO,
    table: str,
    should_stop: Callable[[], bool],
) -> None:
    """Refuse a table before its first pass if a later one could not copy its files.

    Parameters
    ----------
    files
        The files of the later passes.
    metadata
        The table's metadata.
    file_io
        Reads its storage.
    table
        Its dotted name.
    should_stop
        Asked for each file.

    Raises
    ------
    UnsupportedTableError
        If the rows of one cannot be converted or compared (`same_rows.read_facts`).
    StopRequested
        If `should_stop` answered `True`.
    """
    go_on = _asking(should_stop)
    step = files_of_a_pass(len(metadata.schema().field_ids))
    for start in range(0, len(files), step):
        go_on()
        read_facts(files[start : start + step], metadata, file_io, table, go_on=go_on)


def expected_files(size: int, target: int) -> int:
    """Say how many files some rows fill.

    Parameters
    ----------
    size
        Their bytes in memory.
    target
        How many a file should hold.

    Returns
    -------
    int
        The number, at least 1.
    """
    return max(1, -(-size // target))


def row_bytes_known(metadata: TableMetadata) -> int | None:
    """Find what a row of a table took in memory when it was last compacted.

    Parameters
    ----------
    metadata
        The table's metadata.

    Returns
    -------
    int or None
        The bytes; `None` when no compaction is among the current snapshot and those before it.
    """
    snapshot = metadata.current_snapshot()
    seen: set[int] = set()
    while snapshot is not None and snapshot.snapshot_id not in seen:
        if compaction_of(snapshot) is not None and (known := row_bytes_of(snapshot)) is not None:
            return known
        seen.add(snapshot.snapshot_id)
        parent = snapshot.parent_snapshot_id
        snapshot = None if parent is None else metadata.snapshot_by_id(parent)
    return None


def measure_row_bytes(
    files: Sequence[DataFile],
    metadata: TableMetadata,
    file_io: FileIO,
    table: str,
    should_stop: Callable[[], bool],
) -> int | None:
    """Measure what a row of a table takes in memory, by reading its smallest files.

    Of `_MEASURED` files the lowest counts. A size that is too low costs a copy, which measures
    again; one that is too high, from one untypical file, would make every other file seem large.

    Parameters
    ----------
    files
        The table's live files.
    metadata
        Its metadata.
    file_io
        Reads its storage.
    table
        Its dotted name.
    should_stop
        Asked before each batch.

    Returns
    -------
    int or None
        The bytes, at least 1; `None` when no file could tell.

    Raises
    ------
    UnsupportedTableError
        If the rows of a file cannot be converted (`same_rows.read_facts`).
    StopRequested
        If `should_stop` answered `True`.
    """
    go_on, target = _asking(should_stop), compaction_target(metadata)
    found: list[int] = []
    with_rows = sorted((file for file in files if file.record_count), key=_on_disk)
    for file in with_rows[:_MEASURED]:
        (facts,) = read_facts([file], metadata, file_io, table)
        if facts.memory + facts.filled > target:
            continue
        size = 0
        try:
            for batch in _batches(metadata, file_io, file, target, go_on, facts.filled):
                go_on()
                size += batch.nbytes
                if size > target:
                    break
            else:
                found.append(_per_row(size, file.record_count))
        except (LargeInMemory, UnclearPages):
            continue
    return min(found, default=None)


def _on_disk(file: DataFile) -> int:
    """Give the size of a file.

    Parameters
    ----------
    file
        The file.

    Returns
    -------
    int
        Its bytes on disk.
    """
    return file.file_size_in_bytes


def _per_row(size: int, rows: int) -> int:
    """Divide, and round up.

    Parameters
    ----------
    size
        The bytes of some rows.
    rows
        How many they are.

    Returns
    -------
    int
        The bytes of one, at least 1.
    """
    return max(1, -(-size // max(1, rows)))


def _batches(
    metadata: TableMetadata,
    file_io: FileIO,
    file: DataFile,
    limit: int,
    go_on: Callable[[], None],
    filled: int,
) -> Iterator[pa.RecordBatch]:
    """Read a data file in small batches, with the table's current columns.

    Parameters
    ----------
    metadata
        The table's metadata.
    file_io
        Reads its storage.
    file
        The file, which no delete file applies to and `read_facts` has not refused.
    limit
        How many bytes it may take in memory (`read_small_batches`).
    go_on
        As there.
    filled
        The bytes that the columns take which the file lacks (`same_rows.FileFacts`).

    Yields
    ------
    pa.RecordBatch
        The rows.
    """
    schema = metadata.schema()
    convert = None
    wanted = {column.field_id for column in schema.fields}
    for batch in read_small_batches(file_io, file, wanted, limit, go_on, filled):
        convert = convert or conversion(schema, batch.schema, metadata)
        yield convert(batch)


def copy_rows(
    files: Sequence[DataFile],
    metadata: TableMetadata,
    file_io: FileIO,
    writer: DataFileWriter,
    table: str,
    should_stop: Callable[[], bool],
) -> Copied:
    """Write the rows of data files into new ones, and prove that they are the same.

    One replaced file and the file being written are in memory at a time. A replaced one that takes
    more than a whole new file is left out, by its footer or its pages before it is read if they
    tell. So is one whose pages do not add up. The others are copied. Everything that can be told
    from the files' footers is asked before the first new file is written. Afterwards the counts of
    the new footers are compared (`same_rows`), and then every value (`row_compare`),
    also with what the manifest is to state (`stated_bounds`).

    Parameters
    ----------
    files
        The files. The last ones are left for the next pass when `PASS_BYTES` are read before.
    metadata
        The table's metadata.
    file_io
        Reads and writes its storage.
    writer
        Writes the new files. Its `attempted_paths` are the caller's to delete on any error.
    table
        The table's dotted name.
    should_stop
        Asked for each file and each batch, while copying and while comparing.

    Returns
    -------
    Copied
        The new files, not committed.

    Raises
    ------
    UnsupportedTableError
        If the rows cannot be converted or compared, or the new files have others or would be
        described wrongly.
    NothingGained
        If there are more than half as many new files, or fewer than two files to copy.
    StopRequested
        If `should_stop` answered `True`.
    """
    go_on = _asking(should_stop)
    before = read_facts(files, metadata, file_io, table, go_on=go_on)
    size = rows = looked_at = 0
    replaced: list[int] = []
    left_out: dict[str, str] = {}
    target = compaction_target(metadata)

    def so_far() -> tuple[int | None, Mapping[str, str], int]:
        return _per_row(size, rows) if rows else None, left_out, len(replaced)

    def read() -> Iterator[pa.RecordBatch]:
        nonlocal size, rows, looked_at
        for number, file in enumerate(files):
            if looked_at >= PASS_BYTES:
                break
            facts = before[number]
            if facts.memory + facts.filled > target:
                left_out[file.file_path] = _LARGE_IN_MEMORY
                continue
            held: list[pa.RecordBatch] = []
            own = 0
            why = None
            try:
                for batch in _batches(metadata, file_io, file, target, go_on, facts.filled):
                    go_on()
                    held.append(batch)
                    own += batch.nbytes
                    if own > target:
                        why = _LARGE_IN_MEMORY
                        break
            except LargeInMemory:
                why = _LARGE_IN_MEMORY
            except UnclearPages:
                why = _UNCLEAR
            looked_at += own
            if why:
                left_out[file.file_path] = why
                continue
            replaced.append(number)
            for batch in held:
                size += batch.nbytes
                rows += batch.num_rows
                yield batch
        if len(replaced) < 2:
            raise NothingGained(*so_far())

    added = writer.write(read())
    if 2 * len(added) > len(replaced):
        raise NothingGained(*so_far())
    old, kept = [files[one] for one in replaced], [before[one] for one in replaced]
    after = read_facts(added, metadata, file_io, table, written=True, go_on=go_on)
    schema, bounds = metadata.schema(), StatedBounds(added)
    refuse_difference(kept, after, schema, table)
    column = different_column(old, added, schema, file_io, go_on, bounds.look, target)
    if column is not None:
        raise UnsupportedTableError(difference(table, column))
    refuse_wrong_statement(added, after, bounds, schema, table)
    return Copied(old, added, _per_row(size, rows), left_out)
