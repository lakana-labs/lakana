"""Snapshots that write the same rows into other files, and how the rest of Lakana knows them.

A compaction replaces small data files with fewer, larger ones. Its snapshot has the operation
``replace`` and the mark: three `lakana.*` properties that name the run that made it, the last
snapshot that changed rows and when that was committed. The last two stand there because the
snapshot they name may have expired. A fourth one is only a hint for the next compaction.

Only `CatalogService.commit_table` sets the mark, after `check_compaction` found that the commit is
nothing but a compaction, and `attempt_stamp.stamp_snapshots` removes every `lakana.*` property
another client sends. So whatever treats a snapshot as "the same rows as before" asks for the mark
(`compaction_of`), not for the operation, which every client writes itself. The one exception is
`rewrites_rows`: for a ``replace`` of another client it compares the files.
"""

from __future__ import annotations

import logging
import math
import uuid
from collections.abc import Callable, Mapping, Sequence
from contextlib import closing
from typing import Any

from pyiceberg.conversions import from_bytes
from pyiceberg.expressions import AlwaysTrue
from pyiceberg.io import FileIO
from pyiceberg.manifest import DataFile, ManifestEntry, ManifestEntryStatus
from pyiceberg.table import StaticTable
from pyiceberg.table.metadata import TableMetadata
from pyiceberg.table.refs import MAIN_BRANCH
from pyiceberg.table.snapshots import Operation, Snapshot, Summary
from pyiceberg.table.update import (
    AddSnapshotUpdate,
    SetSnapshotRefUpdate,
    TableRequirement,
    TableUpdate,
)
from pyiceberg.types import BinaryType, FixedType, NestedField, PrimitiveType, StringType

from lakana_core.catalog import field_ids
from lakana_core.catalog.datafiles import (
    CheckedManifests,
    KeptManifests,
    entries_in,
    manifest_contents,
)
from lakana_core.catalog.write_limits import for_writing
from lakana_core.catalog.writes import NoopCatalog, OverwriteLiveFiles
from lakana_core.compaction_mark import compaction_of, row_bytes_of
from lakana_core.errors import StorageUnavailableError, ValidationError
from lakana_core.stored_names import (
    COMPACTION,
    COMPACTION_ROW_BYTES,
    DATA_COMMITTED_AT,
    DATA_SNAPSHOT_ID,
)

logger = logging.getLogger(__name__)

STAGING_BYTES = 16 * 1024 * 1024
"""The most bytes of manifests kept while a snapshot is staged; no rows are in memory then. What is
read ahead (`datafiles.manifest_contents`) comes on top, and so does a manifest larger than this."""

COMPARE_DEADLINE_SECONDS = 5.0
"""How long one commit, or one walk through a table's snapshots, may compare manifests in all."""

_NOT_A_COMPACTION = "This commit is not a compaction: {reason}."


def last_data_snapshot(metadata: TableMetadata) -> Snapshot | None:
    """Find the newest snapshot of a table's current state that is no compaction of Lakana.

    Parameters
    ----------
    metadata
        The table's metadata.

    Returns
    -------
    Snapshot or None
        The current snapshot, or the one below the compactions on top; `None` without a current
        snapshot or when it has expired.
    """
    snapshot = metadata.current_snapshot()
    seen: set[int] = set()
    while snapshot is not None and snapshot.snapshot_id not in seen:
        if compaction_of(snapshot) is None:
            return snapshot
        seen.add(snapshot.snapshot_id)
        parent = snapshot.parent_snapshot_id
        snapshot = None if parent is None else metadata.snapshot_by_id(parent)
    return None


def only_compacted_since(metadata: TableMetadata, snapshot_id: int | None) -> bool:
    """Tell whether a table still holds exactly the rows of an earlier snapshot.

    Parameters
    ----------
    metadata
        The table's current metadata.
    snapshot_id
        The snapshot somebody read; `None` for a table that had none.

    Returns
    -------
    bool
        Whether `snapshot_id` is current, or every snapshot since is a compaction of Lakana. For
        `None` whether the table still has no snapshot: a compaction needs one to stand on, and a
        parent of `None` may also mean that the parent has expired.
    """
    if snapshot_id is None:
        return metadata.current_snapshot_id is None
    current = metadata.current_snapshot_id
    seen: set[int] = set()
    while current != snapshot_id:
        snapshot = None if current is None or current in seen else metadata.snapshot_by_id(current)
        mark = None if snapshot is None else compaction_of(snapshot)
        if snapshot is None or mark is None:
            return False
        if mark.data_snapshot_id == snapshot_id:
            return True  # also when a compaction in between has expired
        seen.add(snapshot.snapshot_id)
        current = snapshot.parent_snapshot_id
    return True


def check_compaction(metadata: TableMetadata, updates: Sequence[TableUpdate]) -> None:
    """Refuse a commit that claims to be a compaction and is more or something else.

    Parameters
    ----------
    metadata
        The table's current metadata.
    updates
        The commit's updates.

    Raises
    ------
    ValidationError
        Unless `updates` are one ``replace`` snapshot on top of the current one and `main` moved to
        it, under the current schema, with as many rows added as removed and the same total.
    """
    reason = _why_no_compaction(metadata, updates)
    if reason is not None:
        raise ValidationError(_NOT_A_COMPACTION.format(reason=reason))


def _why_no_compaction(metadata: TableMetadata, updates: Sequence[TableUpdate]) -> str | None:
    """Find what keeps a commit from being a compaction.

    Parameters
    ----------
    metadata
        The table's current metadata.
    updates
        The commit's updates.

    Returns
    -------
    str or None
        What is wrong, for `_NOT_A_COMPACTION`; `None` for a compaction.
    """
    alone = "it must add one snapshot, make it current and change nothing else"
    if len(updates) != 2:
        return alone
    added, moved = updates
    if not isinstance(added, AddSnapshotUpdate) or not isinstance(moved, SetSnapshotRefUpdate):
        return alone
    snapshot, parent = added.snapshot, metadata.current_snapshot()
    if (
        moved.ref_name != MAIN_BRANCH
        or moved.type != "branch"
        or moved.snapshot_id != snapshot.snapshot_id
    ):
        return "it must make its snapshot the current one"
    if parent is None or snapshot.parent_snapshot_id != parent.snapshot_id:
        return "its snapshot must follow the current one"
    if snapshot.schema_id != metadata.current_schema_id:
        return "its files must have the table's current columns"
    summary = snapshot.summary
    if summary is None or summary.operation != Operation.REPLACE:
        return "its snapshot must have the operation replace"
    written, removed = (_count(snapshot, f"{word}-records") for word in ("added", "deleted"))
    if written is None or written != removed:
        return "it must add as many rows as it removes"
    total = _count(snapshot, "total-records")
    if total is None or total != _count(parent, "total-records"):
        return "the table must keep its number of rows"
    return None


def _count(snapshot: Snapshot, name: str) -> int | None:
    """Read a number from a snapshot's summary.

    Parameters
    ----------
    snapshot
        The snapshot.
    name
        The entry.

    Returns
    -------
    int or None
        The number; `None` when the summary does not state one.
    """
    value = None if snapshot.summary is None else snapshot.summary[name]
    return int(value) if value is not None and value.isdecimal() else None


def compaction_stamp(
    metadata: TableMetadata, run_id: uuid.UUID, updates: Sequence[TableUpdate]
) -> dict[str, str]:
    """Build the mark of a compaction of a table's current snapshot.

    Parameters
    ----------
    metadata
        The table's metadata before the compaction; it has a current snapshot.
    run_id
        The maintenance run.
    updates
        The commit's updates, which `check_compaction` passed.

    Returns
    -------
    dict
        The summary properties. On top of another compaction they name the same last change
        of rows as that one does.
    """
    parent = metadata.current_snapshot()
    assert parent is not None  # nosec B101 -- `check_compaction` refused it
    before = compaction_of(parent)
    if before is None:
        data_snapshot_id, committed_ms = parent.snapshot_id, parent.timestamp_ms
    else:
        data_snapshot_id = before.data_snapshot_id
        committed_ms = round(before.data_committed_at.timestamp() * 1000)
    stamp = {
        COMPACTION.name: str(run_id),
        DATA_SNAPSHOT_ID.name: str(data_snapshot_id),
        DATA_COMMITTED_AT.name: str(committed_ms),
    }
    staged = next(update.snapshot for update in updates if isinstance(update, AddSnapshotUpdate))
    if (row_bytes := row_bytes_of(staged)) is not None:
        stamp[COMPACTION_ROW_BYTES.name] = str(row_bytes)
    return stamp


class ReplaceFiles(OverwriteLiveFiles):
    """pyiceberg's overwrite of named files, as a snapshot with the operation ``replace``.

    pyiceberg 0.12 computes the totals of a summary for an append, an overwrite and a delete only.
    Files that are swapped for others with the same rows count as an overwrite's do.
    """

    def _summary(self, snapshot_properties: Mapping[str, str] | None = None) -> Summary:
        """Compute the snapshot's summary.

        Parameters
        ----------
        snapshot_properties
            Further entries.

        Returns
        -------
        Summary
            An overwrite's counts and totals under the operation ``replace``.
        """
        self._operation = Operation.OVERWRITE
        try:
            counted = super()._summary(dict(snapshot_properties or {}))
        finally:
            self._operation = Operation.REPLACE
        return Summary(Operation.REPLACE, **counted.additional_properties)

    def _deleted_entries(self) -> list[ManifestEntry]:
        """List the entries of the files that are swapped out.

        As pyiceberg does, which parses in a thread for each processor: that takes longer, since
        parsing is Python code, and each of those threads keeps memory of its own from then on.
        Unlike pyiceberg, this skips no manifest by its partitions, which is right for the predicate
        of a compaction alone (always true), and doesn't ask whether an entry is a data file:
        `rewrite.files_in_order` has refused a snapshot with others.

        Returns
        -------
        list of ManifestEntry
            One for each, in the order of the manifests, with the status `DELETED`.
        """
        parent = self._transaction.table_metadata.snapshot_by_id(self._parent_snapshot_id or 0)
        manifests = [] if parent is None else parent.manifests(self._io)
        with closing(manifest_contents(manifests, self._io)) as contents:
            deleted = [
                ManifestEntry.from_args(
                    status=ManifestEntryStatus.DELETED,
                    snapshot_id=self._snapshot_id,
                    sequence_number=entry.sequence_number,
                    file_sequence_number=entry.file_sequence_number,
                    data_file=entry.data_file,
                )
                for manifest, content in zip(manifests, contents, strict=True)
                for entry in entries_in(manifest, content)
                if entry.data_file in self._deleted_data_files
            ]
        self._validate_required_deletes(deleted)
        return deleted


def stage_compaction(
    metadata: TableMetadata,
    metadata_location: str,
    file_io: FileIO,
    *,
    removed: Sequence[DataFile],
    added: Sequence[DataFile],
    row_bytes: int | None = None,
    kept: KeptManifests | None = None,
) -> tuple[Sequence[TableRequirement], Sequence[TableUpdate]]:
    """Stage the snapshot that swaps data files for others that hold the same rows.

    Parameters
    ----------
    metadata
        The table's current metadata.
    metadata_location
        Its metadata file; only an identifier here.
    file_io
        Reads the current manifests and writes the new ones.
    removed
        Live files of the current snapshot.
    added
        The files that take their place.
    row_bytes
        How many bytes a row took in memory, for the next compaction.
    kept
        The manifests that were read to choose the files. Each is opened twice here, so
        the others are kept as well, up to `STAGING_BYTES`.

    Returns
    -------
    tuple
        The requirements and the updates for `CatalogService.commit_table`.

    Raises
    ------
    ValidationError
        If a number in the table's write properties is none (`for_writing`).
    """
    with (kept or KeptManifests()).with_room(STAGING_BYTES) as known:
        static = StaticTable(
            identifier=("lakana", metadata_location),
            metadata=for_writing(metadata),
            metadata_location=metadata_location,
            io=CheckedManifests(file_io, metadata, known),
            catalog=NoopCatalog("lakana"),
        )
        tx = static.transaction()
        hint = {} if row_bytes is None else {COMPACTION_ROW_BYTES.name: str(row_bytes)}
        with ReplaceFiles(
            operation=Operation.REPLACE, transaction=tx, io=static.io, snapshot_properties=hint
        ) as swap:
            swap.delete_by_predicate(AlwaysTrue())
            for data_file in removed:
                swap.delete_data_file(data_file)
            for data_file in added:
                swap.append_data_file(data_file)
    return tx._requirements, tx._updates


def compare_deadline() -> float:
    """Tell when the comparisons that start now have to end.

    Returns
    -------
    float
        The time on the clock `field_ids._clock` reads, for every `rewrites_rows` of one commit or
        one walk through a table's snapshots.
    """
    return field_ids._clock() + COMPARE_DEADLINE_SECONDS


def rewrites_rows(
    snapshot: Snapshot,
    parent: Snapshot | None,
    metadata: TableMetadata,
    file_io: FileIO,
    table: str,
    deadline: float,
) -> bool:
    """Tell whether a snapshot only writes the rows of the one before it into other files.

    Parameters
    ----------
    snapshot
        The snapshot.
    parent
        The snapshot that was current before it; `None` when there was none or it is gone.
    metadata
        The table's metadata.
    file_io
        Reads the table's storage; not used unless the snapshot is a ``replace`` without the mark.
    table
        The table's dotted name, for the log.
    deadline
        When the comparisons have to end (`compare_deadline`). After it nothing is read.

    Returns
    -------
    bool
        `True` for a compaction of Lakana, and for another client's ``replace`` whose new files
        state the same contents as the files they stand for (`same_contents`). A ``replace``
        that cannot be compared counts as a change of rows.
    """
    if compaction_of(snapshot) is not None:
        return True
    if snapshot.summary is None or snapshot.summary.operation != Operation.REPLACE:
        return False
    if parent is None or field_ids._clock() >= deadline:
        return False
    totals = [_count(one, "total-records") for one in (snapshot, parent)]
    if None not in totals and totals[0] != totals[1]:
        return False
    try:
        exchanged = field_ids.exchanged_data_files(
            snapshot, parent, metadata, file_io, table, deadline
        )
    except (ValidationError, StorageUnavailableError, OSError) as exc:
        logger.warning(
            "The files of a replace snapshot could not be compared (%s).", type(exc).__name__
        )
        return False
    return exchanged is not None and same_contents(*exchanged, metadata.schema().fields, deadline)


_UNSTATED = object()
"""What a file's metadata does not say, although the file holds something to say it about."""

_UNREADABLE = object()
"""What a file states in a way that cannot be read here, such as in an older type of the column."""


def same_contents(
    added: Sequence[DataFile],
    removed: Sequence[DataFile],
    fields: Sequence[NestedField],
    deadline: float = math.inf,
) -> bool:
    """Compare what two sets of data files state about their rows, without reading the rows.

    Parameters
    ----------
    added
        The new files.
    removed
        The files they stand for.
    fields
        The table's columns.
    deadline
        When the comparison has to end (`compare_deadline`); after it the answer is `False`.

    Returns
    -------
    bool
        Whether both hold the same number of rows and, for each column that is not nested, the same
        number of nulls and of NaN values and the same lowest and highest value. The bounds of
        text and binary columns are left out, because every writer may shorten them in its own way.
        What no replaced file states is not compared, but where one does, every file on both sides
        must. NaN values have a rule of their own (`_same_nans`).
    """
    if sum(f.record_count for f in added) != sum(f.record_count for f in removed):
        return False
    for column in fields:
        if not isinstance(column.field_type, PrimitiveType):
            continue
        if field_ids._clock() >= deadline:
            return False
        if not _agree(added, removed, lambda file, one=column: _nulls(file, one.field_id), sum):
            return False
        if not _same_nans(added, removed, column.field_id):
            return False
        if isinstance(column.field_type, (StringType, BinaryType, FixedType)):
            continue
        for bounds, pick in (("lower_bounds", _lowest), ("upper_bounds", _highest)):
            if not _agree(
                added,
                removed,
                lambda file, one=column, name=bounds: _bound(file, one, name),
                pick,
            ):
                return False
    return True


def _lowest(values: list[Any]) -> object:
    """Find the lowest value.

    Parameters
    ----------
    values
        The values.

    Returns
    -------
    object
        It; `None` without values.
    """
    return min(values, default=None)


def _highest(values: list[Any]) -> object:
    """Find the highest value.

    Parameters
    ----------
    values
        The values.

    Returns
    -------
    object
        It; `None` without values.
    """
    return max(values, default=None)


def _agree(
    added: Sequence[DataFile],
    removed: Sequence[DataFile],
    read: Callable[[DataFile], object],
    combine: Callable[[list[Any]], object],
) -> bool:
    """Compare one number that data files state about a column.

    Parameters
    ----------
    added
        The new files.
    removed
        The files they stand for.
    read
        Reads it from a file: a value, `None` when the file has nothing to state it about,
        `_UNSTATED` or `_UNREADABLE`.
    combine
        Makes one value of those of several files, also of none.

    Returns
    -------
    bool
        Whether both sides state the same, or no replaced file states it.
    """
    before, after = [[read(file) for file in files] for files in (removed, added)]
    if all(value is None or value is _UNSTATED for value in before):
        return True
    if any(value is _UNSTATED or value is _UNREADABLE for value in [*before, *after]):
        return False
    sides = [[value for value in side if value is not None] for side in (before, after)]
    return combine(sides[0]) == combine(sides[1])


def _same_nans(added: Sequence[DataFile], removed: Sequence[DataFile], field_id: int) -> bool:
    """Compare the NaN values of a column.

    Lakana does not count them in the files it writes, and other writers do. So the files that a
    compaction replaces can state the count in part, after a load that followed an earlier one.

    Parameters
    ----------
    added
        The new files.
    removed
        The files they stand for.
    field_id
        The column.

    Returns
    -------
    bool
        Whether no file states a count; otherwise whether every new file states it and they add up
        to what the replaced files state, where an unstated count is taken as 0.
    """
    before, after = [[_nans(file, field_id) for file in files] for files in (removed, added)]
    if all(value is None or value is _UNSTATED for value in [*before, *after]):
        return True
    if any(value is _UNSTATED for value in after):
        return False
    sides = [[value for value in side if isinstance(value, int)] for side in (before, after)]
    return sum(sides[0]) == sum(sides[1])


def _lacks(file: DataFile, field_id: int) -> bool:
    """Tell whether a data file was written without a column.

    Parameters
    ----------
    file
        The file.
    field_id
        The column.

    Returns
    -------
    bool
        Whether the file counts the values of other columns and not of this one.
    """
    return bool(file.value_counts) and field_id not in file.value_counts


def _nulls(file: DataFile, field_id: int) -> object:
    """Read how many nulls a column has in a file.

    Parameters
    ----------
    file
        The file.
    field_id
        The column.

    Returns
    -------
    object
        The number, every row for a file without the column; `_UNSTATED` when it is not stated.
    """
    stated = (file.null_value_counts or {}).get(field_id)
    if stated is not None:
        return stated
    return file.record_count if _lacks(file, field_id) else _UNSTATED


def _nans(file: DataFile, field_id: int) -> object:
    """Read how many NaN values a column has in a file.

    Parameters
    ----------
    file
        The file.
    field_id
        The column.

    Returns
    -------
    object
        The number; `None` when the column has no value in the file, `_UNSTATED` when it is not
        stated.
    """
    stated = (file.nan_value_counts or {}).get(field_id)
    if stated is not None:
        return stated
    return None if _nulls(file, field_id) == file.record_count else _UNSTATED


def _bound(file: DataFile, column: NestedField, name: str) -> object:
    """Read the lowest or the highest value of a column in a file.

    Parameters
    ----------
    file
        The file.
    column
        The column.
    name
        ``lower_bounds`` or ``upper_bounds``.

    Returns
    -------
    object
        The value; `None` when the column has only nulls and NaN values in the file, `_UNSTATED`
        when it is not stated, `_UNREADABLE` when it is stated in another type.
    """
    raw = (getattr(file, name) or {}).get(column.field_id)
    if raw is None:
        counts = [_nulls(file, column.field_id), _nans(file, column.field_id)]
        without = sum(count for count in counts if isinstance(count, int))
        return None if without == file.record_count else _UNSTATED
    try:
        return from_bytes(column.field_type, raw)
    except Exception:  # an older, narrower type of the column: not comparable here
        return _UNREADABLE
