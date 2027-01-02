"""Merge: update the rows whose key matches, insert the rest, in one governed commit.

The target's rows whose key the batch has are read into this process, at most
`LAKANA_RUN__MAX_HISTORY_OPEN_BYTES` of them (`_read_matching`). The steps after that are those of
pyiceberg's `Transaction.upsert` (`_upsert`): it compares them, rewrites the data files that hold
the matched rows and writes the updated and the new rows. It stages that as up to three snapshots,
each moving `main`, and the first of them is a table without the updated rows. `stage_upsert`
folds them into one snapshot on the target's current one, from the data files pyiceberg wrote, so
`CatalogService.merge` commits one snapshot through the governed compare-and-swap: a reader sees
the table before or after, never a half, and no in-between snapshot exists to travel back to. No
row is deleted.
"""

from __future__ import annotations

import logging
import threading
import uuid
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from typing import Literal

import pyarrow as pa
from pyiceberg.catalog.noop import NoopCatalog
from pyiceberg.expressions import BooleanExpression, Or
from pyiceberg.expressions.visitors import bind
from pyiceberg.io import FileIO
from pyiceberg.io.pyarrow import (
    ArrowScan,
    _read_all_delete_files,
    expression_to_pyarrow,
    schema_to_pyarrow,
)
from pyiceberg.manifest import DataFile
from pyiceberg.table import DataScan, FileScanTask, StaticTable, Transaction
from pyiceberg.table.metadata import TableMetadata
from pyiceberg.table.snapshots import Snapshot
from pyiceberg.table.update import AddSnapshotUpdate, TableRequirement, TableUpdate
from pyiceberg.table.upsert_util import create_match_filter, get_rows_to_update
from pyiceberg.utils.concurrent import ExecutorFactory

from lakana_core.catalog.append import new_data_file_paths, new_manifest_paths
from lakana_core.catalog.datafiles import CheckedManifests, manifest_entries
from lakana_core.catalog.keep_values import naming_table, refuse_same_names
from lakana_core.catalog.write_limits import for_writing
from lakana_core.catalog.writes import overwrite_files
from lakana_core.errors import ValidationError

logger = logging.getLogger(__name__)

COMPOSITE_KEY_MAX_ROWS = 5_000
"""Most rows a merge on a key of several columns takes per batch.

pyiceberg's upsert matches such a key with one filter term per row, and its time grows with the
square of the batch: 5,000 rows take about ten seconds, 20,000 more than five minutes. It also
grows with the table: each scan applies that filter to every row that file pruning cannot skip,
about 1.5 seconds per million such rows for a full batch (5,000 rows into 5 million took about
12 seconds), so the cap bounds the batch, not the whole cost.
"""

UUID_KEY_MESSAGE = (
    "key column `{column}` is a uuid, which a {write} key cannot be; cast it in the SELECT, for "
    "example `CAST({column} AS VARCHAR)`."
)
"""A uuid key column of a merge or a history write (`{write}`): pyarrow can neither group nor
filter on it (the spec's tag `u` is unused)."""


@dataclass(frozen=True)
class MergeAdvice:
    """What a refused merge tells its caller to do: each kind of caller sends its rows its own way.

    Parameters
    ----------
    repeats
        A key that repeats in the rows; formatted with ``key`` (the columns named),
        ``rows`` (the count), ``subset`` (the columns as Python strings) and ``columns`` (the
        bare names).
    too_many
        A key of several columns with more rows than `COMPOSITE_KEY_MAX_ROWS`; formatted with
        ``cap`` and ``rows``, both with thousands separators.
    holder
        The process whose memory a history write fills: ``"worker"`` for a SQL asset (the worker
        runs it), ``"server"`` for a caller of the REST API (the server holds the versions).
    empty_close
        An empty batch of a history write with `close_missing`, which would close every open
        version; formatted with ``table``. Each spells the option as its caller writes it.
    """

    repeats: str
    too_many: str
    holder: Literal["worker", "server"]
    empty_close: str


SDK_ADVICE = MergeAdvice(
    repeats=(
        "key {key} repeats in {rows} rows of this batch; make it unique "
        "(for example with `unique(subset=[{subset}], keep='last')`)"
    ),
    too_many=(
        "A merge on a key of several columns takes at most {cap} rows per batch, and this batch "
        "has {rows}. Merge on one key column (a column that holds the whole key), or send batches "
        "of at most {cap} rows."
    ),
    holder="server",
    empty_close=(
        "The batch is empty, and `close_missing` would close every open version of {table}; "
        "nothing was written. If the source really is empty, send this batch without "
        "`close_missing`."
    ),
)
"""For a caller of the SDK, the CLI or the REST API: it builds and sends the batches. A Python
asset's run is one, so the server cannot tell it from another SDK caller."""
SQL_ADVICE = MergeAdvice(
    repeats=(
        "key {key} repeats in {rows} rows of the asset's result; keep one row per key in its "
        "SELECT, for example with `QUALIFY ROW_NUMBER() OVER (PARTITION BY {columns} ORDER BY "
        "<the column that says which row is newest> DESC) = 1`"
    ),
    too_many=(
        "A merge on a key of several columns takes at most {cap} rows per run, and the asset's "
        "result has {rows}. Merge on one key column (a column that holds the whole key), or give "
        "the asset a `watermark:` so that each run merges only the rows changed since the last "
        "one; a first run reads every row, so load the history in parts of at most {cap} rows."
    ),
    holder="worker",
    empty_close=(
        "The asset's result is empty, and `close_missing: true` would close every open version "
        "of {table}; nothing was written. If the source really is empty, remove "
        "`close_missing:` for this run."
    ),
)
"""For a SQL asset: its SELECT is the batch, one per run."""


@dataclass(frozen=True)
class MergeCounts:
    """What a merge changed.

    Parameters
    ----------
    rows_inserted
        Rows whose key the table did not have.
    rows_updated
        Rows whose key matched and whose values changed.
    """

    rows_inserted: int
    rows_updated: int


@dataclass(frozen=True)
class StagedMerge:
    """A merge staged against a table, ready for `CatalogService.commit_table`.

    Parameters
    ----------
    requirements
        What must still hold at the commit.
    updates
        At most one `AddSnapshotUpdate` and the move of `main` to it; empty when nothing
        changed.
    counts
        The rows inserted and updated.
    discarded
        Files pyiceberg wrote for the snapshots that were folded into one: no snapshot of the
        commit names them, and they are deleted whether or not it lands.
    """

    requirements: Sequence[TableRequirement]
    updates: Sequence[TableUpdate]
    counts: MergeCounts
    discarded: Sequence[str] = ()


@dataclass(frozen=True)
class MergeResult:
    """What `CatalogService.merge` committed.

    Parameters
    ----------
    snapshot_id
        The new current snapshot; `None` when nothing changed.
    rows_inserted
        Rows whose key the table did not have.
    rows_updated
        Rows whose key matched and whose values changed.
    created
        Whether the merge created the table.
    table_id
        The table's id; `None` only where a caller built the result itself.
    """

    snapshot_id: int | None
    rows_inserted: int
    rows_updated: int
    created: bool = False
    table_id: uuid.UUID | None = None


def _shown(key: Sequence[str]) -> str:
    """Name key columns for a message.

    Parameters
    ----------
    key
        The key columns.

    Returns
    -------
    str
        Each in backticks, comma-separated.
    """
    return ", ".join(f"`{column}`" for column in key)


def _repeated_rows(data: pa.Table, key: Sequence[str]) -> int:
    """Count the rows whose key another row has too.

    Parameters
    ----------
    data
        The rows; carries every key column.
    key
        The key columns.

    Returns
    -------
    int
        The rows in groups of two or more.
    """
    if data.num_rows == 0:
        return 0
    counts = data.select(list(key)).group_by(list(key)).aggregate([([], "count_all")])
    return sum(count for count in counts.column("count_all").to_pylist() if count > 1)


def check_merge_batch(
    data: pa.Table,
    key: Sequence[str],
    *,
    table_columns: Collection[str],
    table_name: str,
    advice: MergeAdvice = SDK_ADVICE,
    composite_cap: bool = True,
    write: str = "merge",
) -> None:
    """Refuse a batch a merge cannot apply, naming counts and never values.

    Parameters
    ----------
    data
        The rows.
    key
        The key columns.
    table_columns
        The target's column names.
    table_name
        The target's dotted name, for the message.
    advice
        How the caller is told to fix a repeated key or too many rows.
    composite_cap
        Refuse a key of several columns with more than `COMPOSITE_KEY_MAX_ROWS` rows. A history
        write passes `False`: it joins such a key in pyarrow, with no term per row.
    write
        What the key is for, in the message of a uuid key: ``"merge"`` or ``"history"``.

    Raises
    ------
    ValidationError
        For an empty key, a column named twice in it, a key column missing from the table or
        the data, a key column of a nested type or a uuid, a key of several columns with more than
        `COMPOSITE_KEY_MAX_ROWS` rows (unless `composite_cap` is off), a null key, or a key that
        repeats within the batch.
    """
    if not key:
        raise ValidationError("A merge needs at least one key column.")
    for column in key:
        if list(key).count(column) > 1:
            raise ValidationError(f"key column `{column}` is named twice")
        if column not in table_columns:
            raise ValidationError(f"key column `{column}` is not a column of {table_name}")
        indices = data.schema.get_all_field_indices(column)
        if not indices:
            raise ValidationError(f"key column `{column}` is not a column of the rows sent")
        if len(indices) > 1:
            raise ValidationError(f"Column {column!r} appears more than once in the data.")
        kind = data.schema.field(indices[0]).type
        if pa.types.is_nested(kind):
            raise ValidationError(
                f"key column `{column}` has type {kind}; a key column must hold single values "
                "(a number, a string, a date or a timestamp)"
            )
        if kind == pa.uuid():
            raise ValidationError(UUID_KEY_MESSAGE.format(column=column, write=write))
    if composite_cap and len(key) > 1 and data.num_rows > COMPOSITE_KEY_MAX_ROWS:
        raise ValidationError(
            advice.too_many.format(cap=f"{COMPOSITE_KEY_MAX_ROWS:,}", rows=f"{data.num_rows:,}")
        )
    for column in key:
        nulls = data.column(column).null_count
        if nulls:
            raise ValidationError(f"key column `{column}` is null in {nulls} rows")
    rows = _repeated_rows(data, key)
    if rows:
        raise ValidationError(
            advice.repeats.format(
                key=_shown(key),
                rows=rows,
                subset=", ".join(repr(column) for column in key),
                columns=", ".join(key),
            )
        )


MAX_OPEN_BYTES_SETTING = "LAKANA_RUN__MAX_HISTORY_OPEN_BYTES"
"""The setting that caps the bytes of a table's rows a history write or a merge reads into memory
(`RunConfig`)."""


def _mib(count: int) -> str:
    """Show a byte count with its MiB figure.

    Parameters
    ----------
    count
        The bytes.

    Returns
    -------
    str
        For example ``536993812 bytes (512.1 MiB)``.
    """
    return f"{count} bytes ({count / 1024**2:.1f} MiB)"


def too_many_matching_bytes_message(
    table: str, read: int, cap: int, *, holder: Literal["worker", "server"]
) -> str:
    """Refuse a merge whose matching rows passed the byte cap while being read.

    Parameters
    ----------
    table
        The table's dotted name.
    read
        The bytes of Arrow data read so far; more than `cap`.
    cap
        `LAKANA_RUN__MAX_HISTORY_OPEN_BYTES`.
    holder
        The process that holds the rows: ``"worker"`` (a SQL asset's run) or ``"server"`` (a
        write over the REST API).

    Returns
    -------
    str
        The message, naming the bytes, the setting, the process and the two next steps.
    """
    memory = (
        "the worker's memory limit (LAKANA_WORKER__MEMORY_LIMIT)"
        if holder == "worker"
        else "the memory the server has"
    )
    shown_cap = _mib(cap).replace(" (", ", ").rstrip(")")
    return (
        f"Reading the rows of {table} that this merge matches passed {_mib(read)} of Arrow data, "
        f"more than {MAX_OPEN_BYTES_SETTING} ({shown_cap}) allows, so the read stopped and "
        "nothing was written. The setting bounds merges as well as history writes. Merge fewer "
        f"rows at a time, or ask an operator to raise {MAX_OPEN_BYTES_SETTING} if {memory} "
        "allows it."
    )


def _read_matching(
    metadata: TableMetadata,
    file_io: FileIO,
    data: pa.Table,
    key: Sequence[str],
    *,
    max_bytes: int,
    refusal: Callable[[int, int], str],
) -> list[pa.RecordBatch]:
    """Read the target's rows whose key the batch has, refusing once they pass a byte limit.

    The files are read by pyiceberg's thread pool, as its own reader does, but the threads share
    one count: past the limit each stops at its next batch, so at most the limit and one batch
    per thread are held. It goes through pyiceberg's `ArrowScan` internals (pinned below 0.13),
    as `lakana_core.catalog.history._stream_batches` does.

    Parameters
    ----------
    metadata
        The target's current metadata.
    file_io
        The environment's `FileIO`.
    data
        The batch, checked by `check_merge_batch`.
    key
        The key columns.
    max_bytes
        Most bytes of Arrow data to read the rows into.
    refusal
        Builds the message from the bytes read and `max_bytes`.

    Returns
    -------
    list of pa.RecordBatch
        The matching rows in the table's Arrow schema, file by file; no empty batch.

    Raises
    ------
    ValidationError
        When the rows pass `max_bytes`, with `refusal`'s text.
    """
    if metadata.current_snapshot_id is None:
        return []
    scan = DataScan(
        table_metadata=metadata,
        io=CheckedManifests(file_io, metadata),
        row_filter=create_match_filter(data, list(key)),
    )
    projected = scan.projection()
    target = schema_to_pyarrow(projected)
    arrow = ArrowScan(metadata, file_io, projected, scan.row_filter, scan.case_sensitive)
    tasks = list(scan.plan_files())
    deletes = _read_all_delete_files(file_io, tasks)
    lock = threading.Lock()
    size = 0

    def read(task: FileScanTask) -> list[pa.RecordBatch]:
        """Read one file's matching rows, counting them with those of the other files.

        Parameters
        ----------
        task
            The file.

        Returns
        -------
        list of pa.RecordBatch
            Its matching rows.

        Raises
        ------
        ValidationError
            When the rows read from all files so far pass `max_bytes`.
        """
        nonlocal size
        rows = []
        for batch in arrow._record_batches_from_scan_tasks_and_deletes([task], deletes):
            part = batch.cast(target)
            with lock:
                size += part.nbytes
                read_so_far = size
            if read_so_far > max_bytes:
                raise ValidationError(refusal(read_so_far, max_bytes))
            if part.num_rows:
                rows.append(part)
        return rows

    files = ExecutorFactory.get_or_create().map(read, tasks)
    return [batch for rows in files for batch in rows]


def _check_target_keys(
    matched: Sequence[pa.RecordBatch], key: Sequence[str], table_name: str
) -> None:
    """Refuse a merge whose keys match more than one row of the table.

    An upsert would delete every matched row and write one, collapsing the repeats without a
    word.

    Parameters
    ----------
    matched
        The rows of the table the batch's keys match (`_read_matching`).
    key
        The key columns.
    table_name
        The target's dotted name, for the message.

    Raises
    ------
    ValidationError
        If a key of the batch matches two or more rows of the table.
    """
    if not matched:
        return
    rows = _repeated_rows(pa.Table.from_batches(matched).select(list(key)), key)
    if rows:
        listed = ", ".join(key)
        # The SELECT is advice for the reader of the message; nothing runs it.
        raise ValidationError(
            f"key {_shown(key)} repeats in {rows} rows of {table_name} that this batch matches; "  # nosec B608
            "a merge needs one row per key. Find them with "
            f"`SELECT {listed}, count(*) FROM {table_name} GROUP BY {listed} "
            "HAVING count(*) > 1` and remove the repeats (for example by replacing the table) "
            "before you merge."
        )


def _live_files(metadata: TableMetadata, file_io: FileIO) -> dict[str, DataFile]:
    """List the data files of a table's current snapshot.

    Parameters
    ----------
    metadata
        The metadata.
    file_io
        To read the manifests.

    Returns
    -------
    dict
        Each live data file by its path.
    """
    snapshot = metadata.current_snapshot()
    if snapshot is None:
        return {}
    return {
        entry.data_file.file_path: entry.data_file
        for manifest in snapshot.manifests(file_io)
        for entry in manifest_entries(manifest, file_io)
    }


def _static(metadata: TableMetadata, metadata_location: str, file_io: FileIO) -> StaticTable:
    """Wrap metadata in a `StaticTable` that cannot commit.

    Parameters
    ----------
    metadata
        The metadata.
    metadata_location
        Its location; an identifier here.
    file_io
        The environment's `FileIO`.

    Returns
    -------
    StaticTable
        The table.
    """
    return StaticTable(
        identifier=("lakana", metadata_location),
        metadata=for_writing(metadata),
        metadata_location=metadata_location,
        io=CheckedManifests(file_io, metadata),
        catalog=NoopCatalog("lakana"),
    )


def stage_upsert(
    metadata: TableMetadata,
    metadata_location: str,
    file_io: FileIO,
    data: pa.Table,
    key: Sequence[str],
    *,
    table_name: str,
    max_matching_bytes: int,
    holder: Literal["worker", "server"],
) -> StagedMerge:
    """Stage a merge as one snapshot, without a catalog behind it.

    The rows whose key matches are read first, up to `max_matching_bytes`; then the updates and
    inserts are staged as pyiceberg's upsert stages them, in up to three snapshots. When it staged
    more than one, the data files of its last snapshot are compared with the target's: one
    overwrite on the target's current snapshot deletes the files that went and adds the ones that
    came. The files of the folded snapshots (their manifests, manifest lists and any data file the
    last one does not keep) are returned as `discarded`. Reads `Transaction`'s private
    `_requirements`/`_updates`, as `build_transaction` and `stage_snapshot` do, because a
    `StaticTable`'s `NoopCatalog` refuses to commit.

    Parameters
    ----------
    metadata
        The target's current metadata.
    metadata_location
        Its location; an identifier here.
    file_io
        The environment's `FileIO`.
    data
        Rows `check_merge_batch` accepted, metadata stripped, schema validated.
    key
        The key columns.
    table_name
        The target's dotted name, for messages.
    max_matching_bytes
        Most bytes of Arrow data to read the target's matching rows into
        (`RunConfig.max_history_open_bytes`).
    holder
        The process that holds them, for the message.

    Returns
    -------
    StagedMerge
        What to commit, the counts, and the files to delete afterwards.

    Raises
    ------
    ValidationError
        If a key of the batch matches two or more rows of the table, the matching rows pass
        `max_matching_bytes`, or two fields would get the same name in a data file.
    UnsupportedTableError
        If a data file with rows to read or copy has a field elsewhere (`keep_values`).
    """
    refuse_same_names(metadata.schema())
    with naming_table(table_name):
        matched = _read_matching(
            metadata,
            file_io,
            data,
            key,
            max_bytes=max_matching_bytes,
            refusal=lambda read, cap: too_many_matching_bytes_message(
                table_name, read, cap, holder=holder
            ),
        )
    _check_target_keys(matched, key, table_name)
    tx = _static(metadata, metadata_location, file_io).transaction()
    try:
        with naming_table(table_name):
            return _upsert_folded(tx, metadata, metadata_location, file_io, data, key, matched)
    except Exception:
        _delete_staged(tx, file_io)
        raise


def _delete_staged(tx: Transaction, file_io: FileIO) -> None:
    """Best-effort delete the files of the snapshots a failed staging left behind.

    Called while the staging's own error is being raised, so nothing here may replace it: each
    snapshot and each file is tried on its own, and a failure is logged by its class alone.

    Parameters
    ----------
    tx
        The transaction pyiceberg's upsert staged into.
    file_io
        The environment's `FileIO`.
    """
    _delete_snapshot_files(tx._updates, file_io)


def _delete_snapshot_files(updates: Sequence[TableUpdate], file_io: FileIO) -> None:
    """Best-effort delete the files the staged snapshots among some updates wrote.

    As `_delete_staged`, for updates of more than one transaction (a write and its fold).

    Parameters
    ----------
    updates
        The updates; only the `AddSnapshotUpdate`s are looked at.
    file_io
        The environment's `FileIO`.
    """
    paths: list[str] = []
    for update in updates:
        if not isinstance(update, AddSnapshotUpdate):
            continue
        # Every snapshot is listed before any file is deleted: a later snapshot reads the
        # manifests an earlier one wrote.
        try:
            paths.extend(new_data_file_paths(update.snapshot, file_io))
            paths.extend(new_manifest_paths(update.snapshot, file_io))
        # Deliberately broad: the caller is already raising the real error.
        except Exception as exc:
            logger.warning(
                "Could not list the files of a failed merge's staged snapshot: %s",
                type(exc).__name__,
            )
            paths.append(update.snapshot.manifest_list)
    for path in dict.fromkeys(paths):
        try:
            file_io.delete(path)
        # Deliberately broad, as above.
        except Exception as exc:
            logger.warning(
                "Failed to delete a file while cleaning up a failed merge: %s",
                type(exc).__name__,
            )


def fold_snapshots(
    tx: Transaction, metadata: TableMetadata, metadata_location: str, file_io: FileIO
) -> tuple[Sequence[TableRequirement], Sequence[TableUpdate], list[str]]:
    """Fold the snapshots pyiceberg staged on a transaction into one on the target's current one.

    A merge's upsert and a history write's overwrite and append each stage up to three
    snapshots, each moving `main`. When there is more than one, the data files of the last are
    compared with the target's: one overwrite on the target's current snapshot deletes the files
    that went and adds the ones that came.

    Parameters
    ----------
    tx
        A transaction on the target's `StaticTable`, with the staged snapshots.
    metadata
        The target's current metadata.
    metadata_location
        Its location.
    file_io
        The environment's `FileIO`.

    Returns
    -------
    tuple
        The requirements and updates to commit (the transaction's own when it staged at most one
        snapshot), and the files of the folded snapshots no committed snapshot names.
    """
    staged: list[Snapshot] = [u.snapshot for u in tx._updates if isinstance(u, AddSnapshotUpdate)]
    if len(staged) <= 1:
        return tx._requirements, tx._updates, []
    before, after = _live_files(metadata, file_io), _live_files(tx.table_metadata, file_io)
    folded = _static(metadata, metadata_location, file_io).transaction()
    with overwrite_files(folded, file_io) as overwrite:
        for path in before.keys() - after.keys():
            overwrite.delete_data_file(before[path])
        for path in after.keys() - before.keys():
            overwrite.append_data_file(after[path])
    discarded: list[str] = []
    for snapshot in staged:
        discarded.extend(new_manifest_paths(snapshot, file_io))
        discarded.extend(p for p in new_data_file_paths(snapshot, file_io) if p not in after)
    return folded._requirements, folded._updates, discarded


def _upsert(
    tx: Transaction, data: pa.Table, key: Sequence[str], matched: Sequence[pa.RecordBatch]
) -> MergeCounts:
    """Stage the updates and inserts of a merge, as pyiceberg's `Transaction.upsert` does.

    The same steps with the same helpers, over the matching rows that `_read_matching` read.

    Parameters
    ----------
    tx
        A transaction on the target's `StaticTable`.
    data
        The checked rows.
    key
        The key columns.
    matched
        The rows of the table the batch's keys match.

    Returns
    -------
    MergeCounts
        The rows staged.
    """
    columns = list(key)
    schema = tx.table_metadata.schema()
    updates: list[pa.Table] = []
    replaced: list[BooleanExpression] = []
    inserts = data
    for batch in matched:
        rows = pa.Table.from_batches([batch])
        changed = get_rows_to_update(data, rows, columns)
        if changed.num_rows:
            updates.append(changed)
            replaced.append(create_match_filter(changed, columns))
        known = expression_to_pyarrow(bind(schema, create_match_filter(rows, columns), True))
        inserts = inserts.filter(~known)
    if updates:
        tx.overwrite(
            pa.concat_tables(updates),
            overwrite_filter=Or(*replaced) if len(replaced) > 1 else replaced[0],
        )
    if inserts.num_rows:
        tx.append(inserts)
    return MergeCounts(
        rows_inserted=inserts.num_rows, rows_updated=sum(part.num_rows for part in updates)
    )


def _upsert_folded(
    tx: Transaction,
    metadata: TableMetadata,
    metadata_location: str,
    file_io: FileIO,
    data: pa.Table,
    key: Sequence[str],
    matched: Sequence[pa.RecordBatch],
) -> StagedMerge:
    """Stage the merge's rows and fold what it staged into one snapshot.

    Parameters
    ----------
    tx
        A transaction on the target's `StaticTable`.
    metadata
        The target's current metadata.
    metadata_location
        Its location.
    file_io
        The environment's `FileIO`.
    data
        The checked rows.
    key
        The key columns.
    matched
        The rows of the table the batch's keys match.

    Returns
    -------
    StagedMerge
        As `stage_upsert`.
    """
    counts = _upsert(tx, data, key, matched)
    requirements, updates, discarded = fold_snapshots(tx, metadata, metadata_location, file_io)
    return StagedMerge(
        requirements=requirements, updates=updates, counts=counts, discarded=discarded
    )
