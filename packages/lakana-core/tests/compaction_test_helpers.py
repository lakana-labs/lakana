"""Write the snapshot of a compaction, for tests of everything that reads one."""

from __future__ import annotations

import uuid

import pyarrow as pa
from pyiceberg.manifest import DataFile
from pyiceberg.table import StaticTable
from pyiceberg.table.snapshots import Snapshot

from lakana_core.auth import Action, PrincipalRef
from lakana_core.catalog.compaction import stage_compaction
from lakana_core.catalog.service import CatalogService, LoadedTable
from lakana_core.catalog.writes import DataFileWriter, NoopCatalog
from lakana_core.identifiers import TableRef


def ref_of(dotted: str) -> TableRef:
    """Address a table in `dev`.

    Parameters
    ----------
    dotted
        The dotted name.

    Returns
    -------
    TableRef
        The reference.
    """
    return TableRef.from_dotted("dev", dotted)


def rows_of(
    catalog: CatalogService, loaded: LoadedTable, snapshot_id: int | None = None
) -> pa.Table:
    """Read a table's rows.

    Parameters
    ----------
    catalog
        The catalog, for the storage of `dev`.
    loaded
        The table.
    snapshot_id
        An older snapshot; `None` for the current one.

    Returns
    -------
    pa.Table
        The rows.
    """
    file_io = catalog._storage.for_environment("dev").file_io
    table = StaticTable(
        ("dev", "t"), loaded.metadata, loaded.metadata_location, file_io, NoopCatalog("test")
    )
    return table.scan(snapshot_id=snapshot_id).to_arrow()


def live_files(catalog: CatalogService, loaded: LoadedTable) -> list[DataFile]:
    """List a table's live data files.

    Parameters
    ----------
    catalog
        The catalog, for the storage of `dev`.
    loaded
        The table.

    Returns
    -------
    list of DataFile
        The files.
    """
    snapshot = loaded.metadata.current_snapshot()
    assert snapshot is not None
    io = catalog._storage.for_environment("dev").file_io
    return [
        entry.data_file
        for manifest in snapshot.manifests(io)
        for entry in manifest.fetch_manifest_entry(io, discard_deleted=True)
    ]


def compact(
    catalog: CatalogService,
    principal: PrincipalRef,
    dotted: str,
    *,
    run_id: uuid.UUID | None = None,
    rows: pa.Table | None = None,
) -> Snapshot:
    """Write a table's rows into one file and commit that as a compaction.

    Parameters
    ----------
    catalog
        The catalog.
    principal
        Who maintains the table.
    dotted
        The table.
    run_id
        The maintenance run; a new id when `None`.
    rows
        Other rows to write than the table's own, for a compaction that is none.

    Returns
    -------
    Snapshot
        The compaction's snapshot, as committed.
    """
    ref = ref_of(dotted)
    loaded = catalog.load_table(principal, ref)
    io = catalog._storage.for_environment("dev").file_io
    data = rows_of(catalog, loaded) if rows is None else rows
    added = DataFileWriter(loaded.metadata, io, max_rows=None).write(data.to_batches())
    requirements, updates = stage_compaction(
        loaded.metadata,
        loaded.metadata_location,
        io,
        removed=live_files(catalog, loaded),
        added=added,
    )
    committed = catalog.commit_table(
        principal,
        ref,
        requirements=requirements,
        updates=updates,
        action=Action.MAINTAIN_TABLE,
        own_data_files=True,
        compaction=uuid.uuid4() if run_id is None else run_id,
    )
    snapshot = committed.metadata.current_snapshot()
    assert snapshot is not None
    return snapshot
