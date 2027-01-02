"""A compaction writes a table's rows into other files, and nothing else about the table changes."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

import pyarrow as pa
import pytest
from compaction_test_helpers import compact, live_files, ref_of, rows_of
from core_test_helpers import ActionAllowList, copied_catalog, python_task_run
from pyiceberg.conversions import to_bytes
from pyiceberg.manifest import DataFile
from pyiceberg.schema import Schema
from pyiceberg.table import StaticTable
from pyiceberg.table.metadata import TableMetadata
from pyiceberg.table.snapshots import Operation, Snapshot, Summary
from pyiceberg.table.update import (
    AddSchemaUpdate,
    AddSnapshotUpdate,
    RemoveSnapshotsUpdate,
    SetCurrentSchemaUpdate,
    SetPropertiesUpdate,
    SetSnapshotRefUpdate,
)
from pyiceberg.types import DoubleType, LongType, NestedField, StringType
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from lakana_core.auth import Action, AllowAllAuthorization, PrincipalRef, RunContext
from lakana_core.catalog import field_ids
from lakana_core.catalog import service as service_module
from lakana_core.catalog.compaction import (
    ReplaceFiles,
    check_compaction,
    last_data_snapshot,
    only_compacted_since,
    rewrites_rows,
    same_contents,
    stage_compaction,
)
from lakana_core.catalog.health import snapshot_stats
from lakana_core.catalog.health_record import _compactions
from lakana_core.catalog.history import written_by_run
from lakana_core.catalog.maintenance import select_expired_snapshots
from lakana_core.catalog.service import CatalogService
from lakana_core.catalog.writes import DataFileWriter, SnapshotPin
from lakana_core.compaction_mark import compaction_of
from lakana_core.config import DatabaseConfig, StorageConfig
from lakana_core.db import create_engine
from lakana_core.errors import ConflictError, PermissionDenied, ValidationError
from lakana_core.models import (
    DriftProfile,
    Environment,
    Principal,
    PrincipalType,
    QueryOrigin,
    QueryRun,
    QueryRunStatus,
    Table,
    TableHealthSignal,
    WriteMode,
)
from lakana_core.runs.kept import carry_verdict
from lakana_core.storage.resolver import StorageResolver

T = "gold.t"
REF = ref_of(T)
_LATER = 1e9
"""A deadline that no test reaches."""


class World:
    """Two services on one SQLite file, as a server and a worker are, and `gold.t`.

    Parameters
    ----------
    session
        The loads' session.
    other
        The maintenance's session.
    principal
        Who does both.
    root
        The storage root.
    """

    def __init__(
        self, session: Session, other: Session, principal: PrincipalRef, root: Path
    ) -> None:
        self.session, self.other = session, other
        self.principal, self.root = principal, root
        self.loads = CatalogService(session, StorageResolver(session), AllowAllAuthorization())
        self.upkeep = CatalogService(other, StorageResolver(other), AllowAllAuthorization())

    def write(self, ids: list[int], mode: WriteMode = WriteMode.APPEND, **options: object) -> None:
        """Write ids as a query's result.

        Parameters
        ----------
        ids
            The rows.
        mode
            The write mode.
        **options
            Further arguments of `write_batches`.
        """
        data = _rows(ids)
        self.loads.write_batches(
            self.principal,
            REF,
            mode=mode,
            schema=data.schema,
            batches=iter(data.to_batches()),
            **options,  # ty: ignore[invalid-argument-type]
        )

    def compact(self) -> Snapshot:
        """Compact `gold.t` from the other session.

        Returns
        -------
        Snapshot
            The compaction.
        """
        return compact(self.upkeep, self.principal, T)

    def metadata(self) -> TableMetadata:
        """Load the table.

        Returns
        -------
        TableMetadata
            Its metadata now.
        """
        return self.loads.load_table(self.principal, REF).metadata

    def ids(self) -> list[int]:
        """Read the table.

        Returns
        -------
        list of int
            The ids, sorted.
        """
        found = rows_of(self.loads, self.loads.load_table(self.principal, REF))
        return sorted(found.column("id").to_pylist())

    def row(self) -> Table:
        """Read the table's catalog row afresh.

        Returns
        -------
        Table
            The row.
        """
        self.session.rollback()
        return self.session.scalars(
            select(Table).where(Table.name == "t").execution_options(populate_existing=True)
        ).one()


def _rows(ids: list[int]) -> pa.Table:
    """Build rows with a key and a value.

    Parameters
    ----------
    ids
        The keys.

    Returns
    -------
    pa.Table
        The rows.
    """
    return pa.table(
        {"id": pa.array(ids, pa.int64()), "v": pa.array([f"v{i}" for i in ids], pa.string())}
    )


@pytest.fixture
def world(tmp_path: Path, catalog_template: Path) -> Iterator[World]:
    """Provide `gold.t` with the rows 1, 2 and 3 in three files.

    Parameters
    ----------
    tmp_path
        Holds the database file and the storage root.
    catalog_template
        The database with the schema created.

    Yields
    ------
    World
        The two services.
    """
    engine = create_engine(
        DatabaseConfig(url=copied_catalog(catalog_template, tmp_path / "catalog.db"))
    )
    root = tmp_path / "lake"
    root.mkdir()
    with Session(engine) as session, Session(engine) as other:
        principal = PrincipalRef(id=uuid.uuid4(), name="admin", type=PrincipalType.USER)
        session.add(Principal(id=principal.id, type=PrincipalType.USER, name="admin"))
        session.commit()
        world = World(session, other, principal, root)
        world.loads.create_environment(
            principal,
            name="dev",
            storage=StorageConfig(scheme="file", root=f"file://{root}", options={}),
        )
        world.write([1], WriteMode.CREATE)
        world.write([2])
        world.write([3])
        yield world
    engine.dispose()


# The commit and its mark.


def test_a_compaction_keeps_the_rows_and_says_what_it_stands_for(world: World) -> None:
    before = world.metadata().current_snapshot()
    assert before is not None
    run_id = uuid.uuid4()
    done = compact(world.upkeep, world.principal, T, run_id=run_id)
    loaded = world.loads.load_table(world.principal, REF)

    assert len(live_files(world.loads, loaded)) == 1
    assert world.ids() == [1, 2, 3]
    assert sorted(rows_of(world.loads, loaded, before.snapshot_id).column("id").to_pylist()) == [
        1,
        2,
        3,
    ]
    assert done.summary is not None and done.summary.operation == Operation.REPLACE
    mark = compaction_of(done)
    assert mark is not None
    assert (mark.run_id, mark.data_snapshot_id) == (run_id, before.snapshot_id)
    assert mark.data_committed_at == datetime.fromtimestamp(before.timestamp_ms / 1000, UTC)
    # A second one names the same last change of rows, not the first compaction.
    again = compaction_of(world.compact())
    assert again is not None and again.data_snapshot_id == before.snapshot_id
    assert again.data_committed_at == mark.data_committed_at


def test_a_compaction_follows_the_tables_write_properties_within_limits(world: World) -> None:
    def stage(value: str) -> list[dict[str, object]]:
        loaded = world.loads.load_table(world.principal, REF)
        properties = {**loaded.metadata.properties, "write.summary.partition-limit": value}
        io = world.loads._storage.for_environment("dev").file_io
        _, updates = stage_compaction(
            loaded.metadata.model_copy(update={"properties": properties}),
            loaded.metadata_location,
            io,
            removed=live_files(world.loads, loaded),
            added=live_files(world.loads, loaded),
        )
        return [update.model_dump() for update in updates]

    # The limits are for staging alone: what is committed sets no property.
    assert [one["action"] for one in stage("-5")] == ["add-snapshot", "set-snapshot-ref"]
    with pytest.raises(ValidationError, match="partition-limit is not a whole number"):
        stage("many")


def _marked(snapshot: Snapshot, **changes: str) -> Snapshot:
    """Copy a snapshot as a client would send it with the mark in its summary.

    Parameters
    ----------
    snapshot
        The snapshot.
    **changes
        Further summary entries.

    Returns
    -------
    Snapshot
        The copy.
    """
    mark = {
        "lakana.compaction": str(uuid.uuid4()),
        "lakana.data-snapshot-id": "1",
        "lakana.data-committed-at": "0",
    }
    return snapshot.model_copy(
        update={"summary": Summary(Operation.REPLACE, **mark, **changes)}, deep=True
    )


def test_a_mark_that_a_client_sends_is_removed(world: World) -> None:
    current = world.metadata().current_snapshot()
    assert current is not None
    sent = _marked(current).model_copy(
        update={
            "snapshot_id": 77,
            "parent_snapshot_id": current.snapshot_id,
            "sequence_number": (current.sequence_number or 0) + 1,
        }
    )
    assert compaction_of(sent) is not None
    moved = SetSnapshotRefUpdate(ref_name="main", type="branch", snapshot_id=77)
    world.loads.commit_table(
        world.principal,
        REF,
        requirements=[],
        updates=[AddSnapshotUpdate(snapshot=sent), moved],
    )
    stored = world.metadata().current_snapshot()
    assert stored is not None and stored.snapshot_id == 77
    assert compaction_of(stored) is None
    assert stored.summary is not None and sent.summary is not None
    left = stored.summary.additional_properties.keys() & sent.summary.additional_properties.keys()
    assert left == set()


@pytest.mark.parametrize(
    "value", [{"lakana.compaction": "x"}, {"lakana.data-committed-at": "9" * 30}]
)
def test_a_mark_that_cannot_be_read_is_none(world: World, value: dict[str, str]) -> None:
    current = world.metadata().current_snapshot()
    assert current is not None
    broken = _marked(current)
    assert broken.summary is not None
    entries = {**broken.summary.additional_properties, **value}
    broken = broken.model_copy(update={"summary": Summary(Operation.REPLACE, **entries)})
    assert compaction_of(broken) is None
    whole = _marked(current)
    assert whole.summary is not None
    named = Summary(Operation.OVERWRITE, **whole.summary.additional_properties)
    assert compaction_of(whole.model_copy(update={"summary": named})) is None


def test_a_compaction_with_other_rows_is_refused(world: World) -> None:
    with pytest.raises(ValidationError, match="as many rows as it removes"):
        compact(world.upkeep, world.principal, T, rows=_rows([1, 2]))
    assert world.ids() == [1, 2, 3]


def _staged(world: World) -> tuple[TableMetadata, Snapshot, SetSnapshotRefUpdate]:
    """Stage a true compaction without committing it.

    Parameters
    ----------
    world
        The table.

    Returns
    -------
    tuple
        The table's metadata, the staged snapshot and the update that makes it current.
    """
    loaded = world.loads.load_table(world.principal, REF)
    io = world.loads._storage.for_environment("dev").file_io
    added = DataFileWriter(loaded.metadata, io, max_rows=None).write(
        rows_of(world.loads, loaded).to_batches()
    )
    _, updates = stage_compaction(
        loaded.metadata,
        loaded.metadata_location,
        io,
        removed=live_files(world.loads, loaded),
        added=added,
    )
    add, move = updates
    assert isinstance(add, AddSnapshotUpdate) and isinstance(move, SetSnapshotRefUpdate)
    return loaded.metadata, add.snapshot, move


def test_a_commit_that_is_more_than_a_compaction_is_refused(world: World) -> None:
    metadata, snapshot, move = _staged(world)
    add = AddSnapshotUpdate(snapshot=snapshot)
    check_compaction(metadata, [add, move])
    assert snapshot.summary is not None
    counts = snapshot.summary.additional_properties

    def other(**changes: object) -> AddSnapshotUpdate:
        """Change the staged snapshot.

        Parameters
        ----------
        **changes
            The fields.

        Returns
        -------
        AddSnapshotUpdate
            The update that adds it.
        """
        return AddSnapshotUpdate(snapshot=snapshot.model_copy(update=changes))

    more = {**counts, "total-records": "4"}
    unstated = {k: v for k, v in counts.items() if k != "added-records"}
    refused = {
        "change nothing else": [
            [add],
            [add, move, SetPropertiesUpdate(updates={"a": "b"})],
            [add, RemoveSnapshotsUpdate(snapshot_ids=[1])],
        ],
        "make its snapshot the current one": [
            [add, move.model_copy(update={"ref_name": "audit"})],
            [add, move.model_copy(update={"type": "tag"})],
            [add, move.model_copy(update={"snapshot_id": 5})],
        ],
        "follow the current one": [[other(parent_snapshot_id=5), move]],
        "current columns": [[other(schema_id=9), move]],
        "operation replace": [[other(summary=Summary(Operation.OVERWRITE, **counts)), move]],
        "as many rows as it removes": [
            [other(summary=Summary(Operation.REPLACE, **unstated)), move]
        ],
        "keep its number of rows": [[other(summary=Summary(Operation.REPLACE, **more)), move]],
    }
    for reason, commits in refused.items():
        for updates in commits:
            with pytest.raises(ValidationError, match=reason):
                check_compaction(metadata, updates)


def test_a_compaction_needs_the_right_to_maintain_and_is_maintenance(world: World) -> None:
    world.upkeep._authz = ActionAllowList(Action.WRITE_TABLE, Action.READ_TABLE)
    with pytest.raises(PermissionDenied):
        world.compact()
    with pytest.raises(ValueError, match="is maintenance"):
        world.loads.commit_table(
            world.principal, REF, requirements=[], updates=[], compaction=uuid.uuid4()
        )


def _query(world: World, status: QueryRunStatus, mode: WriteMode, **options: object) -> uuid.UUID:
    """Record a query run that writes `gold.t`.

    Parameters
    ----------
    world
        The table.
    status
        The run's status.
    mode
        What it does.
    **options
        Further columns.

    Returns
    -------
    uuid.UUID
        Its id.
    """
    run_id = uuid.uuid4()
    world.session.add(
        QueryRun(
            origin=QueryOrigin.WRITE,
            id=run_id,
            environment_id=world.session.scalars(select(Environment.id)).one(),
            principal_id=world.principal.id,
            sql_text="SELECT 1",
            status=status,
            write_mode=mode,
            target_name=T,
            **options,
        )
    )
    world.session.commit()
    return run_id


@pytest.mark.parametrize("status", [QueryRunStatus.QUEUED, QueryRunStatus.RUNNING])
def test_a_compaction_gives_way_to_a_load(world: World, status: QueryRunStatus) -> None:
    before = world.metadata().current_snapshot_id
    _query(world, status, WriteMode.APPEND)
    with pytest.raises(ConflictError, match="a load comes first"):
        world.compact()
    assert world.metadata().current_snapshot_id == before


def test_a_compaction_does_not_give_way_to_its_own_run(world: World) -> None:
    run_id = _query(world, QueryRunStatus.RUNNING, WriteMode.MAINTAIN)
    assert compaction_of(compact(world.upkeep, world.principal, T, run_id=run_id)) is not None


@pytest.mark.parametrize("column", ["unpublished_run_id", "kept_run_id"])
def test_a_table_whose_checks_did_not_pass_is_not_compacted(world: World, column: str) -> None:
    before, snapshot, move = _staged(world)
    task = python_task_run(world.session, world.principal.id, asset="gold.other")
    world.session.execute(update(Table).values({column: task.run_id}))
    world.session.commit()
    with pytest.raises(ValidationError, match="when its checks pass"):
        world.upkeep.commit_table(
            world.principal,
            REF,
            requirements=[],
            updates=[AddSnapshotUpdate(snapshot=snapshot), move],
            action=Action.MAINTAIN_TABLE,
            compaction=uuid.uuid4(),
        )
    now = StaticTable.from_metadata(str(world.row().metadata_location)).metadata
    assert now.current_snapshot_id == before.current_snapshot_id


# Who reads snapshots.


def test_only_compacted_since_asks_every_snapshot_in_between(world: World) -> None:
    first = world.metadata()
    data = first.current_snapshot_id
    assert only_compacted_since(first, data)
    assert not only_compacted_since(first, None)
    one = world.compact().snapshot_id
    two = world.compact().snapshot_id
    now = world.metadata()
    assert all(only_compacted_since(now, known) for known in (data, one, two))
    assert not only_compacted_since(now, 5)
    found = last_data_snapshot(now)
    assert found is not None and found.snapshot_id == data
    # The compaction in between has expired: the mark still names the rows' snapshot.
    left = now.model_copy(update={"snapshots": [s for s in now.snapshots if s.snapshot_id == two]})
    assert only_compacted_since(left, data)
    assert last_data_snapshot(left) is None
    world.write([4])
    assert not only_compacted_since(world.metadata(), data)
    assert not only_compacted_since(world.metadata(), two)


@pytest.mark.parametrize("load", ["append", "merge", "replace", "check", "pin"])
def test_a_load_that_expects_no_snapshot_never_takes_an_expired_parent_for_one(
    world: World, load: str
) -> None:
    """Once the snapshot below the compaction on top has expired, that one has no parent."""
    world.compact()
    world.compact()
    later = datetime.now(UTC) + timedelta(days=30)
    world.upkeep.maintain(world.principal, REF, now=later, keep_days=1, keep_last=1)
    metadata = world.metadata()
    current = metadata.current_snapshot()
    assert current is not None and current.parent_snapshot_id is None
    assert compaction_of(current) is not None
    loads, p = world.loads, world.principal
    with pytest.raises(ConflictError):
        if load == "append":
            loads.append(p, REF, _rows([4]), expected_snapshot_id="none")
        elif load == "merge":
            loads.merge(p, REF, _rows([4]), key=["id"], expected_snapshot_id="none")
        elif load == "replace":
            loads.replace(p, REF, _rows([4]), expected_snapshot_id="none")
        elif load == "check":
            loads.check_can_append(p, REF, expected_snapshot_id="none")
        else:
            world.write([4], pin=SnapshotPin(world.row().id, None))
    assert world.ids() == [1, 2, 3]
    assert not only_compacted_since(metadata, None)
    # The snapshot of the rows themselves is still known from the mark, whether it expired or not.
    mark = compaction_of(current)
    assert mark is not None and only_compacted_since(metadata, mark.data_snapshot_id)


def test_a_compaction_is_no_last_write_and_no_activity(world: World) -> None:
    world.session.execute(update(Table).values(updated_at=datetime(2026, 1, 1, tzinfo=UTC)))
    world.session.commit()
    before = snapshot_stats(world.metadata())
    changed = world.row().updated_at
    world.compact()
    after = snapshot_stats(world.metadata())
    assert after.last_write_at == before.last_write_at is not None
    assert after.row_count == before.row_count == 3
    assert world.row().updated_at == changed
    world.write([4])
    assert world.row().updated_at != changed


def test_a_compaction_takes_no_place_among_the_versions_kept(world: World) -> None:
    ids = [s.snapshot_id for s in world.metadata().snapshots]
    for _ in range(3):
        world.compact()
    later = datetime.now(UTC) + timedelta(days=30)
    expired = select_expired_snapshots(world.metadata(), keep_days=7, keep_last=2, now=later)
    # The two newest versions of the rows stay, whatever compactions lie on top.
    assert ids[0] in expired
    assert not {ids[1], ids[2]} & set(expired)


def test_a_compaction_is_no_load_for_health_and_drift(world: World) -> None:
    world.session.execute(update(Table).values(drift_config={"columns": ["id"]}))
    world.session.commit()
    world.compact()
    assert world.session.scalars(select(DriftProfile)).all() == []
    snapshots = set(world.session.scalars(select(TableHealthSignal.snapshot_id)))
    assert world.metadata().current_snapshot_id not in snapshots
    world.write([4])
    assert len(world.session.scalars(select(DriftProfile)).all()) == 1


def test_a_run_finds_its_own_write_below_a_compaction(world: World) -> None:
    task = python_task_run(world.session, world.principal.id, asset="gold.other")
    context = RunContext(task_run_id=task.id, claim=1)
    metadata = world.metadata()
    current = metadata.current_snapshot()
    assert current is not None and current.summary is not None
    assert not written_by_run(metadata, context)
    current.summary.additional_properties["lakana.task-run-id"] = str(task.id)
    mark = {
        "lakana.compaction": str(uuid.uuid4()),
        "lakana.data-snapshot-id": str(current.snapshot_id),
        "lakana.data-committed-at": "0",
    }
    top = current.model_copy(
        update={
            "snapshot_id": 9,
            "parent_snapshot_id": current.snapshot_id,
            "summary": Summary(Operation.REPLACE, **mark),
        }
    )
    compacted = metadata.model_copy(
        update={"snapshots": [*metadata.snapshots, top], "current_snapshot_id": 9}
    )
    assert written_by_run(compacted, context)


def test_what_checks_said_of_the_rows_moves_to_the_compaction(world: World) -> None:
    before = world.metadata().current_snapshot_id
    earlier = [{"snapshot_id": before, "checks": ["a"]}, {"snapshot_id": 5, "checks": ["b"]}]
    world.session.execute(update(Table).values(kept_snapshot_id=before, kept_earlier=earlier))
    world.session.commit()
    after = world.compact().snapshot_id
    row = world.row()
    assert row.kept_snapshot_id == after
    assert [entry["snapshot_id"] for entry in row.kept_earlier] == [after, 5]
    # A verdict on other data stays where it is.
    carry_verdict(world.session, row.id, before=123, after=124)
    assert world.row().kept_snapshot_id == after


# Another client's `replace`.


def _replaced(world: World, rows: pa.Table) -> tuple[Snapshot, Snapshot, TableMetadata]:
    """Stage a `replace` that writes `rows` for the table's own, without a mark.

    Parameters
    ----------
    world
        The table.
    rows
        The rows.

    Returns
    -------
    tuple
        The snapshot, the one before it and the table's metadata.
    """
    loaded = world.loads.load_table(world.principal, REF)
    io = world.loads._storage.for_environment("dev").file_io
    _, updates = stage_compaction(
        loaded.metadata,
        loaded.metadata_location,
        io,
        removed=live_files(world.loads, loaded),
        added=DataFileWriter(loaded.metadata, io, max_rows=None).write(rows.to_batches()),
    )
    add = updates[0]
    assert isinstance(add, AddSnapshotUpdate)
    parent = loaded.metadata.current_snapshot()
    assert parent is not None
    return add.snapshot, parent, loaded.metadata


@pytest.mark.parametrize(
    ("rows", "same"),
    [
        (_rows([3, 1, 2]), True),
        (_rows([1, 2]), False),
        (_rows([1, 2, 4]), False),
        (_rows([0, 2, 3]), False),
        (_rows([1, 2, 3]).set_column(1, "v", pa.array(["a", None, "b"])), False),
    ],
)
def test_another_clients_replace_is_judged_by_its_files(
    world: World, rows: pa.Table, same: bool
) -> None:
    snapshot, parent, metadata = _replaced(world, rows)
    io = world.loads._storage.for_environment("dev").file_io
    assert rewrites_rows(snapshot, parent, metadata, io, T, _LATER) is same
    assert not rewrites_rows(snapshot, None, metadata, io, T, _LATER)
    assert not rewrites_rows(parent, None, metadata, io, T, _LATER)


def test_a_replace_whose_files_cannot_be_read_counts_as_a_change(world: World) -> None:
    snapshot, parent, metadata = _replaced(world, _rows([1, 2, 3]))
    Path(snapshot.manifest_list.removeprefix("file://")).unlink()
    io = world.loads._storage.for_environment("dev").file_io
    assert not rewrites_rows(snapshot, parent, metadata, io, T, _LATER)


def test_a_replace_that_lists_a_file_twice_counts_as_a_change(world: World) -> None:
    loaded = world.loads.load_table(world.principal, REF)
    io = world.loads._storage.for_environment("dev").file_io
    rows = _rows([1, 2, 3]).to_batches()
    (added,) = DataFileWriter(loaded.metadata, io, max_rows=None).write(rows)
    _, updates = stage_compaction(
        loaded.metadata,
        loaded.metadata_location,
        io,
        removed=live_files(world.loads, loaded),
        added=[added, added],
    )
    add = updates[0]
    assert isinstance(add, AddSnapshotUpdate)
    # Also when the summary says nothing about the number of rows.
    silent = add.snapshot.model_copy(update={"summary": Summary(Operation.REPLACE)})
    parent = loaded.metadata.current_snapshot()
    assert not rewrites_rows(silent, parent, loaded.metadata, io, T, _LATER)


def test_a_replace_that_states_another_number_of_rows_counts_as_a_change(world: World) -> None:
    snapshot, parent, metadata = _replaced(world, _rows([1, 2, 3]))
    io = world.loads._storage.for_environment("dev").file_io
    assert snapshot.summary is not None
    counts = {**snapshot.summary.additional_properties, "total-records": "6"}
    more = snapshot.model_copy(update={"summary": Summary(Operation.REPLACE, **counts)})
    assert not rewrites_rows(more, parent, metadata, io, T, _LATER)


def test_a_replace_is_not_compared_after_the_deadline(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    snapshot, parent, metadata = _replaced(world, _rows([1, 2, 3]))
    io = world.loads._storage.for_environment("dev").file_io
    monkeypatch.setattr(field_ids, "_clock", lambda: 100.0)
    assert rewrites_rows(snapshot, parent, metadata, io, T, 101.0)
    with mock.patch.object(field_ids, "exchanged_data_files") as read:
        assert not rewrites_rows(snapshot, parent, metadata, io, T, 100.0)
    read.assert_not_called()


def test_the_replaces_of_one_commit_share_a_deadline(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    snapshot, _, metadata = _replaced(world, _rows([1, 2, 3]))
    added = [snapshot.model_copy(update={"snapshot_id": number}) for number in (1, 2, 3)]
    now = [100.0]
    monkeypatch.setattr(field_ids, "_clock", lambda: now[0])

    def compared(*_: object) -> tuple[list[DataFile], list[DataFile]]:
        """Take two of the five seconds and find no difference.

        Parameters
        ----------
        *_
            Not looked at.

        Returns
        -------
        tuple
            No file on either side.
        """
        now[0] += 2
        return [], []

    monkeypatch.setattr(field_ids, "exchanged_data_files", compared)
    io = world.loads._storage.for_environment("dev").file_io
    # The time is up during the third, which then counts as a normal write.
    assert _compactions(added, metadata, io, T) == {1, 2}


def _file(**stated: object) -> DataFile:
    """Describe a data file of three rows of one column `x`.

    Parameters
    ----------
    **stated
        What its metadata says about the column: ``nulls``, ``nans``, ``low`` and ``high``.

    Returns
    -------
    DataFile
        The file.
    """

    def of(name: str, *, bound: bool = False) -> dict[int, object]:
        """Build one of the maps by field id.

        Parameters
        ----------
        name
            The number.
        bound
            Whether it is stored as bytes.

        Returns
        -------
        dict
            Empty when it is not stated.
        """
        if name not in stated:
            return {}
        value = stated[name]
        return {1: to_bytes(DoubleType(), value) if bound else value}

    return DataFile.from_args(
        record_count=3,
        value_counts={1: 3},
        null_value_counts=of("nulls"),
        nan_value_counts=of("nans"),
        lower_bounds=of("low", bound=True),
        upper_bounds=of("high", bound=True),
    )


_FULL: dict[str, object] = {"nulls": 0, "nans": 0, "low": 1.0, "high": 3.0}
_X = [NestedField(1, "x", DoubleType())]


def _without(*names: str) -> dict[str, object]:
    """Leave numbers out of a file's full statistics.

    Parameters
    ----------
    *names
        The numbers.

    Returns
    -------
    dict
        The rest.
    """
    return {name: value for name, value in _FULL.items() if name not in names}


@pytest.mark.parametrize(
    ("new", "old", "same"),
    [
        (_FULL, _FULL, True),
        (_without("nans"), _without("nans"), True),
        ({}, {}, True),
        # What the replaced file does not state is not asked of the new one ...
        (_FULL, _without("nulls", "low", "high"), True),
        # ... but what it does state is.
        (_without("nulls"), _FULL, False),
        (_without("low"), _FULL, False),
        (_without("high"), _FULL, False),
        (_FULL | {"nulls": 1}, _FULL, False),
        (_FULL | {"low": 0.0}, _FULL, False),
        (_FULL | {"high": 4.0}, _FULL, False),
        # NaN values: stated by both alike, by none, or by the new file alone as 0.
        (_FULL | {"nans": 1}, _FULL, False),
        (_without("nans"), _FULL, False),
        (_FULL, _without("nans"), True),
        (_FULL | {"nans": 1}, _without("nans"), False),
        # Without a value there is no bound to state.
        ({"nulls": 3}, {"nulls": 3}, True),
        ({"nulls": 3, "nans": 0}, {"nulls": 3}, True),
        ({"nulls": 0, "nans": 3}, {"nulls": 0, "nans": 3}, True),
        ({"nulls": 3}, _FULL, False),
    ],
)
def test_a_statistic_that_the_replaced_file_states_must_be_stated_again(
    new: dict[str, object], old: dict[str, object], same: bool
) -> None:
    assert same_contents([_file(**new)], [_file(**old)], _X) is same


def test_a_file_among_several_that_states_nothing_makes_the_answer_no() -> None:
    assert same_contents([_file(**_FULL)] * 2, [_file(**_FULL)] * 2, _X)
    assert not same_contents([_file(**_FULL)] * 2, [_file(**_FULL), _file()], _X)
    assert not same_contents([_file(**_FULL), _file()], [_file(**_FULL)] * 2, _X)


@pytest.mark.parametrize(
    ("old", "new", "same"),
    [
        # `None` is a file that does not state the count.
        ([None, None], [None, None], True),
        ([None, None], [0, 0], True),
        ([None, None], [0, 1], False),
        ([None, None], [0, None], False),
        ([0, None], [0, 0], True),
        ([0, None], [0, 1], False),
        ([0, None], [0, None], False),
        ([0, None], [None, None], False),
        ([2, None], [2, 0], True),
        ([2, None], [3, 0], False),
        ([2, None], [0, 0], False),
        ([2, 1], [0, 3], True),
    ],
)
def test_nan_values_add_up_to_what_the_replaced_files_state(
    old: list[int | None], new: list[int | None], same: bool
) -> None:
    def files(counts: list[int | None]) -> list[DataFile]:
        """Describe files with these counts and equal statistics otherwise.

        Parameters
        ----------
        counts
            A count for each file.

        Returns
        -------
        list of DataFile
            The files.
        """
        rest = _without("nans")
        return [_file(**rest, **({} if count is None else {"nans": count})) for count in counts]

    assert same_contents(files(new), files(old), _X) is same


def test_a_compaction_that_counts_nan_values_is_one_again_after_a_load(world: World) -> None:
    """Its first files state the count, those of the load do not, and the next ones do again."""

    def compact_elsewhere(ids: list[int]) -> set[str]:
        """Write the rows into one file as an engine that counts NaN values, and commit it.

        Parameters
        ----------
        ids
            The ids of the rows.

        Returns
        -------
        set of str
            The health signals recorded for the snapshot.
        """
        loaded = world.loads.load_table(world.principal, REF)
        io = world.loads._storage.for_environment("dev").file_io
        writer = DataFileWriter(loaded.metadata, io, max_rows=None)
        added = writer.write(_rows(ids).to_batches())
        requirements, updates = stage_compaction(
            loaded.metadata,
            loaded.metadata_location,
            io,
            removed=live_files(world.loads, loaded),
            added=[_counting(file) for file in added],
        )
        world.loads.commit_table(world.principal, REF, requirements=requirements, updates=updates)
        current = world.metadata().current_snapshot()
        assert current is not None and current.summary is not None
        assert current.summary.operation == Operation.REPLACE
        return set(
            world.session.scalars(
                select(TableHealthSignal.signal).where(
                    TableHealthSignal.snapshot_id == current.snapshot_id
                )
            )
        )

    assert compact_elsewhere([1, 2, 3]) == {"schema"}
    world.write([4])
    assert compact_elsewhere([1, 2, 3, 4]) == {"schema"}


def _counting(file: DataFile) -> DataFile:
    """State in a data file that no column has a NaN value.

    Parameters
    ----------
    file
        The file.

    Returns
    -------
    DataFile
        A copy.
    """
    stated = {
        name: getattr(file, name)
        for name in (
            "content",
            "file_path",
            "file_format",
            "partition",
            "record_count",
            "file_size_in_bytes",
            "column_sizes",
            "value_counts",
            "null_value_counts",
            "lower_bounds",
            "upper_bounds",
            "split_offsets",
            "sort_order_id",
        )
    }
    return DataFile.from_args(**stated, nan_value_counts=dict.fromkeys(file.value_counts, 0))


def test_a_column_is_compared_by_what_its_files_can_state(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    loaded = world.loads.load_table(world.principal, REF)
    files = live_files(world.loads, loaded)
    fields = loaded.metadata.schema().fields
    assert same_contents(files, files, fields)
    # A column that no file has yet is null everywhere.
    assert same_contents(files, files, [*fields, NestedField(9, "new", LongType())])
    # The bounds of text are not compared.
    assert same_contents(files, files, [NestedField(1, "id", StringType())])
    # Bounds that cannot be read in the column's type are not known to agree.
    with mock.patch("lakana_core.catalog.compaction.from_bytes", side_effect=ValueError):
        assert not same_contents(files, files, fields)
    monkeypatch.setattr(field_ids, "_clock", lambda: 100.0)
    assert not same_contents(files, files, fields, 100.0)


# A load around the swap.


def _append(world: World) -> None:
    """Append row 4 as the SDK does.

    Parameters
    ----------
    world
        The table.
    """
    world.loads.append(world.principal, REF, _rows([4]))


def _merge(world: World) -> None:
    """Merge row 4.

    Parameters
    ----------
    world
        The table.
    """
    world.loads.merge(world.principal, REF, _rows([3, 4]), key=["id"])


def _replace(world: World) -> None:
    """Replace the rows as the SDK does.

    Parameters
    ----------
    world
        The table.
    """
    world.loads.replace(world.principal, REF, _rows([1, 2, 3, 4]))


def _query_append(world: World) -> None:
    """Append row 4 as a SQL write.

    Parameters
    ----------
    world
        The table.
    """
    world.write([4])


def _query_replace(world: World) -> None:
    """Replace the rows as a SQL write.

    Parameters
    ----------
    world
        The table.
    """
    world.write([1, 2, 3, 4], WriteMode.REPLACE)


_LOADS: dict[str, tuple[Callable[[World], None], str]] = {
    "append": (_append, "build_transaction"),
    "replace": (_replace, "stage_snapshot"),
    "merge": (_merge, "stage_upsert"),
    "query append": (_query_append, "stage_snapshot"),
    "query replace": (_query_replace, "stage_snapshot"),
}


def _racing(name: str, races: list[Callable[[], object]]) -> AbstractContextManager[object]:
    """Let something else happen after a write is staged and before it commits.

    Parameters
    ----------
    name
        The function of the service module that stages the write.
    races
        What happens, one for each time it is staged.

    Returns
    -------
    contextmanager
        The patch.
    """
    real = getattr(service_module, name)

    def staged(*args: object, **kwargs: object) -> object:
        """Stage, then let the next race happen.

        Parameters
        ----------
        *args
            As the real one.
        **kwargs
            As the real one.

        Returns
        -------
        object
            What the real one returns.
        """
        result = real(*args, **kwargs)
        if races:
            races.pop(0)()
        return result

    return mock.patch.object(service_module, name, side_effect=staged)


@pytest.mark.parametrize("load", _LOADS)
@pytest.mark.parametrize("when", ["before", "while", "after"])
def test_a_load_near_a_compaction_lands_once(world: World, load: str, when: str) -> None:
    run, stage = _LOADS[load]
    data = world.metadata().current_snapshot_id
    if when == "before":
        world.compact()
    races: list[Callable[[], object]] = [world.compact] if when == "while" else []
    with _racing(stage, races):
        run(world)
    assert races == []
    if when == "after":
        world.compact()
    assert world.ids() == [1, 2, 3, 4]
    metadata = world.metadata()
    marked = [s for s in metadata.snapshots if compaction_of(s) is not None]
    assert len(marked) == 1
    assert not only_compacted_since(metadata, data)
    _no_file_is_left_over(world)


def _no_file_is_left_over(world: World) -> None:
    """Check that every data file and manifest on disk belongs to some snapshot.

    Parameters
    ----------
    world
        The table.
    """
    io = world.loads._storage.for_environment("dev").file_io
    known: set[str] = set()
    for snapshot in world.metadata().snapshots:
        known.add(snapshot.manifest_list)
        for manifest in snapshot.manifests(io):
            known.add(manifest.manifest_path)
            known |= {
                e.data_file.file_path
                for e in manifest.fetch_manifest_entry(io, discard_deleted=False)
            }
    names = {Path(uri).name for uri in known}
    on_disk = {
        p.name
        for p in world.root.rglob("*")
        if p.is_file() and not p.name.endswith(".metadata.json")
    }
    assert on_disk <= names


@pytest.mark.parametrize("load", _LOADS)
def test_a_load_that_also_meets_another_load_conflicts_as_before(world: World, load: str) -> None:
    run, stage = _LOADS[load]
    other = CatalogService(world.other, StorageResolver(world.other), AllowAllAuthorization())
    races: list[Callable[[], object]] = [
        lambda: (world.compact(), other.append(world.principal, REF, _rows([9])))
    ]
    if stage == "build_transaction":  # the other load is staged by the same function
        races.append(lambda: None)
    with (
        _racing(stage, races),
        pytest.raises(ConflictError, match="changed during the write; retry"),
    ):
        run(world)
    assert world.ids() == [1, 2, 3, 9]


@pytest.mark.parametrize("load", _LOADS)
def test_a_load_whose_table_also_got_a_column_conflicts_as_before(world: World, load: str) -> None:
    run, stage = _LOADS[load]

    def compact_and_add_a_column() -> None:
        """Compact the table, then give it a column."""
        world.compact()
        old = world.upkeep.load_table(world.principal, REF).metadata.schema()
        wider = Schema(*old.fields, NestedField(3, "w", LongType()), schema_id=1)
        world.upkeep.commit_table(
            world.principal,
            REF,
            requirements=[],
            updates=[AddSchemaUpdate(schema_=wider), SetCurrentSchemaUpdate(schema_id=-1)],
        )

    with (
        _racing(stage, [compact_and_add_a_column]),
        pytest.raises(ConflictError, match="changed during the write; retry"),
    ):
        run(world)
    assert world.ids() == [1, 2, 3]


@pytest.mark.parametrize("load", _LOADS)
def test_a_load_that_loses_to_two_compactions_conflicts(world: World, load: str) -> None:
    run, stage = _LOADS[load]
    with (
        _racing(stage, [world.compact, world.compact]),
        pytest.raises(ConflictError, match="changed during the write; retry"),
    ):
        run(world)
    assert world.ids() == [1, 2, 3]
    _no_file_is_left_over(world)


def test_a_history_write_near_a_compaction_lands_once(world: World) -> None:
    ref = ref_of("gold.h")
    world.loads.history(
        world.principal, ref, _rows([1, 2]), key=["id"], expected_snapshot_id="none"
    )
    world.loads.history(world.principal, ref, _rows([1, 2, 3]), key=["id"])
    races: list[Callable[[], object]] = [lambda: compact(world.upkeep, world.principal, "gold.h")]
    with _racing("stage_history", races):
        world.loads.history(world.principal, ref, _rows([1, 2, 3, 4]), key=["id"])
    assert races == []
    found = rows_of(world.loads, world.loads.load_table(world.principal, ref))
    assert sorted(found.column("id").to_pylist()) == [1, 2, 3, 4]


def test_a_load_pinned_to_what_it_read_accepts_a_compaction_of_it(world: World) -> None:
    metadata = world.metadata()
    table_id, read = world.row().id, metadata.current_snapshot_id
    assert read is not None
    world.compact()
    world.write([4], pin=SnapshotPin(table_id, read))
    assert world.ids() == [1, 2, 3, 4]
    with pytest.raises(ConflictError):
        world.write([5], pin=SnapshotPin(table_id, read))

    read = world.metadata().current_snapshot_id
    world.compact()
    world.loads.append(world.principal, REF, _rows([5]), expected_snapshot_id=read)
    with pytest.raises(ConflictError):
        world.loads.append(world.principal, REF, _rows([6]), expected_snapshot_id=read)

    read = world.metadata().current_snapshot_id
    world.compact()
    world.loads.merge(world.principal, REF, _rows([5, 6]), key=["id"], expected_snapshot_id=read)
    with pytest.raises(ConflictError):
        world.loads.merge(
            world.principal, REF, _rows([7]), key=["id"], pin=SnapshotPin(table_id, read)
        )
    assert world.ids() == [1, 2, 3, 4, 5, 6]


# Maintenance of the files.


@pytest.mark.parametrize("what", ["merge", "history", "maintain", "task"])
def test_orphan_removal_waits_for_every_kind_of_running_write(world: World, what: str) -> None:
    if what == "task":
        python_task_run(world.session, world.principal.id, asset=T)
    else:
        _query(world, QueryRunStatus.RUNNING, WriteMode(what))
    left = next(world.root.rglob("*.parquet")).with_name("in-flight.parquet")
    left.write_bytes(b"w")
    later = datetime.now(UTC) + timedelta(days=30)
    report = world.upkeep.maintain(world.principal, REF, now=later)
    assert left.exists()
    assert report.note is not None and "running" in report.note


def test_orphan_removal_does_not_wait_for_its_own_run_or_a_queued_one(world: World) -> None:
    run_id = _query(world, QueryRunStatus.RUNNING, WriteMode.MAINTAIN)
    _query(world, QueryRunStatus.QUEUED, WriteMode.APPEND)
    left = next(world.root.rglob("*.parquet")).with_name("left-over.parquet")
    left.write_bytes(b"w")
    later = datetime.now(UTC) + timedelta(days=30)
    world.upkeep.maintain(world.principal, REF, now=later, run_id=run_id)
    assert not left.exists()


# What Lakana relies on inside pyiceberg.


def test_pyiceberg_still_works_as_the_swap_of_files_expects(world: World) -> None:
    """`ReplaceFiles` overrides a private method: a new pyiceberg must keep its shape."""
    metadata, snapshot, _ = _staged(world)
    assert callable(getattr(ReplaceFiles.__mro__[1], "_summary", None))
    assert snapshot.summary is not None
    counts = snapshot.summary.additional_properties
    assert (counts["added-data-files"], counts["deleted-data-files"]) == ("1", "3")
    assert (counts["added-records"], counts["deleted-records"]) == ("3", "3")
    assert (counts["total-data-files"], counts["total-records"]) == ("1", "3")
    assert snapshot.parent_snapshot_id == metadata.current_snapshot_id
