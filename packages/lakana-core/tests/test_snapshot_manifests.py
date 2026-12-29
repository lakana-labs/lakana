"""What a snapshot's manifests hold: every live file, and no file an earlier snapshot deleted."""

from __future__ import annotations

import random
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

import pyarrow as pa
import pytest
from pyiceberg.expressions import AlwaysTrue
from pyiceberg.manifest import ManifestEntryStatus
from pyiceberg.table import StaticTable
from pyiceberg.table.metadata import TableMetadata
from pyiceberg.table.update import SetPropertiesUpdate, SetSnapshotRefUpdate
from pyiceberg.table.update.snapshot import _OverwriteFiles
from sqlalchemy import select
from sqlalchemy.orm import Session

from lakana_core.auth import AllowAllAuthorization, PrincipalRef
from lakana_core.catalog import maintenance as maintenance_module
from lakana_core.catalog import service as service_module
from lakana_core.catalog import writes as writes_module
from lakana_core.catalog.datafiles import MANIFEST_LENGTH, ManifestLengthError, manifest_entries
from lakana_core.catalog.maintenance import MaintenanceReport, SnapshotFiles
from lakana_core.catalog.service import CatalogService
from lakana_core.config import StorageConfig
from lakana_core.errors import UnsupportedTableError
from lakana_core.identifiers import TableRef
from lakana_core.models import AuditEvent, AuditEventType, WriteMode
from lakana_core.storage.resolver import StorageResolver

_TABLE = TableRef.from_dotted("dev", "gold.daily")


def _rows(values: dict[int, int]) -> pa.Table:
    """Build rows of `id` and `value`.

    Parameters
    ----------
    values
        The value of each id.

    Returns
    -------
    pa.Table
        The rows.
    """
    return pa.table(
        {"id": pa.array(values, pa.int64()), "value": pa.array(values.values(), pa.int64())}
    )


class _Daily:
    """`gold.daily` in a catalog of its own, beside a plain record of what it must hold.

    Parameters
    ----------
    session
        On an empty catalog.
    principal
        Who writes.
    root
        The storage root.
    """

    def __init__(self, session: Session, principal: PrincipalRef, root: Path) -> None:
        self.principal = principal
        self.catalog = CatalogService(session, StorageResolver(session), AllowAllAuthorization())
        self.catalog.create_environment(
            self.principal,
            name="dev",
            storage=StorageConfig(scheme="file", root=f"file://{root}", options={}),
        )
        self.held: dict[int, dict[int, int]] = {}
        self.write(WriteMode.CREATE, {})

    def write(self, mode: WriteMode, rows: dict[int, int]) -> None:
        """Create, replace or append.

        Parameters
        ----------
        mode
            Which of them.
        rows
            The rows.
        """
        data = _rows(rows)
        before = self.rows() if mode is WriteMode.APPEND else {}
        self.catalog.write_batches(
            self.principal, _TABLE, mode=mode, schema=data.schema, batches=data.to_batches()
        )
        self.note(before | rows)

    def merge(self, rows: dict[int, int]) -> None:
        """Merge by `id`.

        Parameters
        ----------
        rows
            The rows.
        """
        before = self.rows()
        self.catalog.merge(self.principal, _TABLE, _rows(rows), key=["id"])
        self.note(before | rows)

    def go_back(self, snapshot_id: int) -> None:
        """Make an earlier snapshot current, as a failed check does.

        Parameters
        ----------
        snapshot_id
            The snapshot.
        """
        self.catalog.commit_table(
            self.principal,
            _TABLE,
            requirements=[],
            updates=[SetSnapshotRefUpdate(ref_name="main", type="branch", snapshot_id=snapshot_id)],
        )

    def expire(self) -> MaintenanceReport:
        """Keep the three newest snapshots and delete every file nothing refers to.

        Returns
        -------
        MaintenanceReport
            What was done.
        """
        now = datetime.now(UTC) + timedelta(days=30)
        return self.catalog.maintain(self.principal, _TABLE, keep_last=3, now=now)

    def loaded(self) -> StaticTable:
        """Load the table as another Iceberg reader does.

        Returns
        -------
        StaticTable
            The table at its current metadata.
        """
        return StaticTable.from_metadata(
            self.catalog.load_table(self.principal, _TABLE).metadata_location
        )

    def location(self) -> Path:
        """Give the table's directory.

        Returns
        -------
        Path
            On this disk.
        """
        return Path(self.loaded().metadata.location.removeprefix("file://"))

    def rows(self) -> dict[int, int]:
        """Give what the table must hold now.

        Returns
        -------
        dict
            The value of each id.
        """
        current = self.loaded().metadata.current_snapshot_id
        return {} if current is None else self.held[current]

    def note(self, rows: dict[int, int]) -> None:
        """Record what the snapshot just written must hold for ever.

        Parameters
        ----------
        rows
            The value of each id.
        """
        current = self.loaded().metadata.current_snapshot_id
        if current is not None:
            self.held.setdefault(current, rows)

    def names_only_what_an_earlier_snapshot_deleted(self) -> int:
        """Count the manifests of the current snapshot that no reader needs.

        Returns
        -------
        int
            Those without a live file that the snapshot did not write itself.
        """
        table = self.loaded()
        snapshot = table.metadata.current_snapshot()
        assert snapshot is not None
        return sum(
            manifest.added_snapshot_id != snapshot.snapshot_id
            and not manifest.fetch_manifest_entry(table.io)
            for manifest in snapshot.manifests(table.io)
        )

    def check(self, *, only_reachable_files: bool) -> None:
        """Compare every snapshot with the record, and the files on disk with the snapshots.

        Parameters
        ----------
        only_reachable_files
            Whether the disk may hold nothing else, as after an expiry.
        """
        table = self.loaded()
        needed: set[Path] = set()
        for snapshot in table.metadata.snapshots:
            found = table.scan(snapshot_id=snapshot.snapshot_id).to_arrow()
            pairs = zip(found["id"].to_pylist(), found["value"].to_pylist(), strict=True)
            assert sorted(pairs) == sorted(self.held[snapshot.snapshot_id].items())
            needed.add(Path(snapshot.manifest_list.removeprefix("file://")))
            for manifest in snapshot.manifests(table.io):
                needed.add(Path(manifest.manifest_path.removeprefix("file://")))
                for entry in manifest.fetch_manifest_entry(table.io):
                    needed.add(Path(entry.data_file.file_path.removeprefix("file://")))
        location = self.location()
        there = {*location.rglob("*.parquet"), *location.rglob("*.avro")}
        assert needed <= there
        if only_reachable_files:
            assert there == needed


@pytest.fixture
def daily(session: Session, principal: PrincipalRef, tmp_path: Path) -> _Daily:
    """Provide an empty `gold.daily`.

    Parameters
    ----------
    session
        Database session.
    principal
        The acting principal.
    tmp_path
        The storage root.

    Returns
    -------
    _Daily
        The table.
    """
    return _Daily(session, principal, tmp_path)


@pytest.mark.parametrize("write", ["replace", "merge"])
def test_a_table_burdened_by_earlier_overwrites_recovers_with_the_next_write(
    daily: _Daily, write: str
) -> None:
    """The first writes are pyiceberg's own; the day they leave no such manifest, ours can go."""
    with mock.patch.object(writes_module, "OverwriteLiveFiles", _OverwriteFiles):
        for value in range(5):
            daily.write(WriteMode.REPLACE, {1: value, 2: value})
    assert daily.names_only_what_an_earlier_snapshot_deleted() == 3

    if write == "replace":
        daily.write(WriteMode.REPLACE, {1: 9})
    else:
        daily.merge({1: 9, 3: 9})

    assert daily.names_only_what_an_earlier_snapshot_deleted() == 0
    daily.check(only_reachable_files=False)


def test_an_overwrite_records_the_files_it_deletes_itself(daily: _Daily) -> None:
    """Other engines read from it what a snapshot removed."""
    daily.write(WriteMode.REPLACE, {1: 1})
    before = daily.loaded().inspect.files()["file_path"].to_pylist()

    daily.write(WriteMode.REPLACE, {1: 2})

    table = daily.loaded()
    snapshot = table.metadata.current_snapshot()
    assert snapshot is not None
    deleted = [
        entry.data_file.file_path
        for manifest in snapshot.manifests(table.io)
        for entry in manifest.fetch_manifest_entry(table.io, discard_deleted=False)
        if entry.status is ManifestEntryStatus.DELETED and entry.snapshot_id == snapshot.snapshot_id
    ]
    assert deleted == before


@pytest.mark.parametrize("seed", range(3))
def test_any_order_of_writes_keeps_every_snapshot_and_no_file_too_many(
    daily: _Daily, seed: int
) -> None:
    chance = random.Random(seed)
    next_id = 0
    for step in range(9):
        rows = {next_id + i: step for i in range(2)}
        kind = chance.choice(["replace", "append", "merge", "merge", "expire", "go back"])
        if kind == "replace":
            daily.write(WriteMode.REPLACE, rows)
        elif kind == "append":
            daily.write(WriteMode.APPEND, rows)
        elif kind == "merge":
            known = list(daily.rows())
            daily.merge(rows | {i: step for i in chance.sample(known, min(1, len(known)))})
        elif kind == "expire":
            daily.expire()
        elif snapshots := daily.loaded().metadata.snapshots:
            daily.go_back(chance.choice(snapshots).snapshot_id)
        next_id += 2
        if daily.loaded().metadata.current_snapshot_id is not None:
            assert daily.names_only_what_an_earlier_snapshot_deleted() == 0
    daily.check(only_reachable_files=False)
    daily.expire()
    daily.check(only_reachable_files=True)


def _cut_after_the_header(daily: _Daily) -> tuple[Path, bytes]:
    """Take the entries out of the current snapshot's manifest: an Avro reader finds none, no error.

    Parameters
    ----------
    daily
        The table; its current snapshot has one manifest.

    Returns
    -------
    tuple
        The file, and what it held.
    """
    table = daily.loaded()
    snapshot = table.metadata.current_snapshot()
    assert snapshot is not None
    (manifest,) = snapshot.manifests(table.io)
    file = Path(manifest.manifest_path.removeprefix("file://"))
    whole = file.read_bytes()
    marker = whole[-16:]
    file.write_bytes(whole[: whole.index(marker) + 16])
    assert manifest.fetch_manifest_entry(table.io) == []
    return file, whole


def _merge_the_manifests(daily: _Daily) -> None:
    """Append to a table whose properties ask for few manifests, so that they are rewritten.

    Parameters
    ----------
    daily
        The table.
    """
    daily.catalog.append(daily.principal, _TABLE, _rows({7: 7}))


def _swap_the_files(daily: _Daily) -> None:
    """Delete the table's files in one overwrite whose caller listed them before the damage.

    Parameters
    ----------
    daily
        The table.
    """
    table = daily.loaded()
    with writes_module.overwrite_files(table.transaction(), table.io) as overwrite:
        overwrite.delete_by_predicate(AlwaysTrue())


def _maintained(session: Session) -> int:
    """Count the maintenance runs the audit log knows.

    Parameters
    ----------
    session
        Database session.

    Returns
    -------
    int
        How many.
    """
    kind = AuditEvent.event_type == AuditEventType.TABLE_MAINTAINED
    return len(session.scalars(select(AuditEvent.id).where(kind)).all())


def _commit_during_the_reading(
    monkeypatch: pytest.MonkeyPatch, commit: Callable[[], None], times: int
) -> None:
    """Let somebody commit after maintenance read a table and before it uses the answer.

    Parameters
    ----------
    monkeypatch
        Undone at the end of the test.
    commit
        The commit.
    times
        How many readings it happens after.
    """
    read, left = service_module.referenced_paths, iter(range(times))

    def then_a_commit(metadata: TableMetadata, location: str, files: SnapshotFiles) -> set[str]:
        """Read, then commit.

        Parameters
        ----------
        metadata
            What will remain.
        location
            Its file.
        files
            Reads the storage.

        Returns
        -------
        set of str
            What the table referred to before the commit.
        """
        paths = read(metadata, location, files)
        if next(left, None) is not None:
            commit()
        return paths

    monkeypatch.setattr(service_module, "referenced_paths", then_a_commit)


def test_a_table_written_during_every_maintenance_run_is_still_maintained(
    daily: _Daily, monkeypatch: pytest.MonkeyPatch
) -> None:
    """And no manifest is opened twice in a run, whoever commits meanwhile."""
    for value in range(8):
        daily.write(WriteMode.REPLACE, {1: value})
    for run in range(6):
        opened: list[str] = []
        with monkeypatch.context() as during:
            _commit_during_the_reading(
                during,
                lambda run=run: daily.write(WriteMode.APPEND, {100 + run: 1}),
                times=1,
            )
            during.setattr(
                maintenance_module,
                "manifest_entries",
                lambda manifest, file_io, opened=opened: (
                    opened.append(manifest.manifest_path),
                    manifest_entries(manifest, file_io),
                )[1],
            )
            daily.expire()
        # A run that finds nothing to expire does not see the commit after its reading.
        assert len(daily.loaded().metadata.snapshots) in (3, 4)
        assert len(opened) == len(set(opened)) > 0
        daily.check(only_reachable_files=False)


def test_a_table_written_during_every_try_is_left_as_it_is(
    session: Session, daily: _Daily, monkeypatch: pytest.MonkeyPatch
) -> None:
    for value in range(5):
        daily.write(WriteMode.REPLACE, {1: value})
    before = len(daily.loaded().metadata.snapshots)
    files = {file for file in daily.location().rglob("*") if file.is_file()}
    ids = iter(range(2, 1_000))
    _commit_during_the_reading(
        monkeypatch, lambda: daily.write(WriteMode.APPEND, {next(ids): 2}), times=1_000
    )

    report = daily.expire()

    tries = len(daily.loaded().metadata.snapshots) - before
    assert 1 < tries < 20
    assert (report.conflict, report.snapshots_expired, report.files_deleted) == (True, (), 0)
    assert report.note == "table changed during maintenance, retry"
    assert _maintained(session) == 0
    assert {file for file in daily.location().rglob("*") if file.is_file()} >= files
    daily.check(only_reachable_files=False)

    monkeypatch.undo()
    daily.expire()
    assert len(daily.loaded().metadata.snapshots) == 3
    daily.check(only_reachable_files=True)


def test_a_damaged_manifest_that_arrives_between_two_tries_refuses_the_run(
    session: Session, daily: _Daily, monkeypatch: pytest.MonkeyPatch
) -> None:
    for value in range(5):
        daily.write(WriteMode.REPLACE, {1: value})
    daily.write(WriteMode.REPLACE, {})
    repair: list[tuple[Path, bytes]] = []

    def damaged() -> None:
        daily.write(WriteMode.APPEND, {2: 2})
        repair.append(_cut_after_the_header(daily))

    before = len(daily.loaded().metadata.snapshots)
    _commit_during_the_reading(monkeypatch, damaged, times=1)

    with pytest.raises(UnsupportedTableError):
        daily.expire()

    ((file, whole),) = repair
    file.write_bytes(whole)
    assert len(daily.loaded().metadata.snapshots) == before + 1
    assert _maintained(session) == 0
    daily.check(only_reachable_files=False)


@pytest.mark.parametrize(
    "act",
    [
        pytest.param(lambda daily: daily.write(WriteMode.REPLACE, {5: 5}), id="replace"),
        pytest.param(lambda daily: daily.merge({1: 5}), id="merge"),
        pytest.param(_merge_the_manifests, id="append that merges the manifests"),
        pytest.param(_swap_the_files, id="overwrite"),
        pytest.param(lambda daily: daily.expire(), id="expire"),
        pytest.param(
            lambda daily: daily.catalog.read_watermark(daily.principal, _TABLE, "id"),
            id="watermark",
        ),
    ],
)
def test_nothing_is_committed_or_deleted_by_a_manifest_of_another_length(
    session: Session, daily: _Daily, act: Callable[[_Daily], object]
) -> None:
    merging = {
        "commit.manifest-merge.enabled": "true",
        "commit.manifest.min-count-to-merge": "2",
    }
    daily.catalog.commit_table(
        daily.principal,
        _TABLE,
        requirements=[],
        updates=[SetPropertiesUpdate(updates=merging)],
    )
    for value in range(5):
        daily.write(WriteMode.REPLACE, {1: value})
    daily.write(WriteMode.REPLACE, {})
    daily.write(WriteMode.APPEND, {1: 1, 2: 2})
    current = daily.loaded().metadata.current_snapshot_id
    snapshots = [s.snapshot_id for s in daily.loaded().metadata.snapshots]
    data = set(daily.location().rglob("*.parquet"))
    file, whole = _cut_after_the_header(daily)

    with pytest.raises((UnsupportedTableError, ManifestLengthError)) as refused:
        act(daily)

    if act is not _swap_the_files:  # which is no method of the catalog
        assert isinstance(refused.value, UnsupportedTableError)
        assert str(refused.value) == MANIFEST_LENGTH.format(table="'gold.daily'")
    file.write_bytes(whole)
    assert [s.snapshot_id for s in daily.loaded().metadata.snapshots] == snapshots
    assert _maintained(session) == 0
    assert daily.loaded().metadata.current_snapshot_id == current
    assert set(daily.location().rglob("*.parquet")) >= data
    daily.check(only_reachable_files=False)
    act(daily)
