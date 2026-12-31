"""A table write sent in parts and committed once (`lakana_core.catalog.table_uploads`)."""

from __future__ import annotations

import dataclasses
import threading
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pyarrow as pa
import pytest
from core_test_helpers import ActionAllowList, copied_catalog, python_task_run
from pyiceberg.partitioning import PartitionField, PartitionSpec
from pyiceberg.schema import Schema
from pyiceberg.transforms import IdentityTransform
from pyiceberg.types import LongType, NestedField
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from lakana_core.auth import (
    Action,
    AllowAllAuthorization,
    BoundTask,
    PrincipalRef,
    RunContext,
    TaskScope,
)
from lakana_core.catalog import table_uploads
from lakana_core.catalog.service import CatalogService
from lakana_core.catalog.table_uploads import (
    MAX_OPEN_TABLE_UPLOADS,
    UPLOAD_CLOSED,
    UPLOAD_COMMITTED,
    UPLOAD_COMMITTING,
    UPLOAD_EMPTY,
    UPLOAD_NOT_FOUND,
    UPLOAD_OUTCOME_UNKNOWN,
    UPLOAD_PART_ORDER,
    UPLOAD_PARTS_CHANGED,
    UPLOAD_TOO_MANY_PARTS,
    UPLOAD_TOO_MANY_ROWS,
    UPLOAD_WRITE_MODE,
    UPLOADS_OPEN,
    TableUploadService,
    UploadCommitRunning,
    UploadOutcomeUnknown,
    sweep_table_uploads,
    upload_part_path,
)
from lakana_core.config import DatabaseConfig, StorageConfig
from lakana_core.db import create_engine
from lakana_core.errors import (
    ConflictError,
    LimitReachedError,
    NotFoundError,
    PermissionDenied,
    StorageUnavailableError,
    ValidationError,
    WriteOutcomeUnknownError,
)
from lakana_core.identifiers import TableRef
from lakana_core.models import (
    AuditEvent,
    AuditEventType,
    Environment,
    LineageEdge,
    Principal,
    PrincipalType,
    Table,
    TableUpload,
    TaskRun,
    WriteMode,
)
from lakana_core.runs.lockdown import SUPERSEDED_MESSAGE
from lakana_core.storage.resolver import StorageResolver

NOW = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
TTL = 3600


def _ids(start: int, count: int) -> pa.Table:
    """Build a one-column table of consecutive ids.

    Parameters
    ----------
    start
        The first id.
    count
        How many.

    Returns
    -------
    pa.Table
        The rows.
    """
    return pa.table({"id": pa.array(range(start, start + count), pa.int64())})


def _ref(dotted: str) -> TableRef:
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


@pytest.fixture
def catalog(session: Session, principal: PrincipalRef, tmp_path: Path) -> CatalogService:
    """Provide `dev` with `bronze.src` and `gold.t`, each holding one row.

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
    CatalogService
        An allow-all catalog.
    """
    catalog = CatalogService(session, StorageResolver(session), AllowAllAuthorization())
    catalog.create_environment(
        principal,
        name="dev",
        storage=StorageConfig(scheme="file", root=f"file://{tmp_path}", options={}),
    )
    for dotted in ("bronze.src", "gold.t"):
        catalog.write_batches(
            principal,
            _ref(dotted),
            mode=WriteMode.CREATE,
            schema=_ids(0, 1).schema,
            batches=_ids(0, 1).to_batches(),
        )
    return catalog


def _service(
    session: Session, catalog: CatalogService, *, max_rows: int = 1_000_000
) -> TableUploadService:
    """Build the upload service over `catalog`, allowing everything, on a clock fixed at `NOW`.

    The service's own clock bounds a committed upload's lifetime (`max(now, clock)`), so a clock
    left on the wall time would make every test that sweeps after a commit depend on the day it
    runs: after `NOW`, the commit outlives the sweep's `now`.

    Parameters
    ----------
    session
        Database session.
    catalog
        The catalog.
    max_rows
        The most rows one upload may hold.

    Returns
    -------
    TableUploadService
        The service.
    """
    return TableUploadService(
        session,
        catalog,
        StorageResolver(session),
        AllowAllAuthorization(),
        ttl_seconds=TTL,
        max_rows=max_rows,
        clock=lambda: NOW,
    )


@pytest.fixture
def service(session: Session, catalog: CatalogService) -> TableUploadService:
    """Provide the upload service.

    Parameters
    ----------
    session
        Database session.
    catalog
        The catalog.

    Returns
    -------
    TableUploadService
        The service.
    """
    return _service(session, catalog)


def _begin(
    service: TableUploadService,
    p: PrincipalRef,
    table: str = "gold.t",
    *,
    write: str = "replace",
    expected_snapshot_id: str | None = None,
    sources: tuple[str, ...] = (),
    now: datetime = NOW,
) -> TableUpload:
    """Begin an upload with the defaults these tests use.

    Parameters
    ----------
    service
        The service.
    p
        The caller.
    table
        The dotted table name.
    write
        The write mode.
    expected_snapshot_id
        The precondition.
    sources
        The lineage sources.
    now
        The time.

    Returns
    -------
    TableUpload
        The new upload.
    """
    return service.begin(
        p,
        "dev",
        table,
        write=write,
        expected_snapshot_id=expected_snapshot_id,
        evolve_schema=False,
        sources=sources,
        source_versions=None,
        now=now,
    )


def _rows(catalog: CatalogService, principal: PrincipalRef, dotted: str) -> list[int]:
    """Read every id of a table, sorted.

    Parameters
    ----------
    catalog
        The catalog.
    principal
        The reader.
    dotted
        The table.

    Returns
    -------
    list of int
        The ids.
    """
    loaded = catalog.load_table(principal, _ref(dotted))
    from pyiceberg.table import StaticTable

    table = StaticTable.from_metadata(loaded.metadata_location)
    return sorted(table.scan().to_arrow().column("id").to_pylist())


def _snapshot(catalog: CatalogService, principal: PrincipalRef, dotted: str) -> int | None:
    """Read a table's current snapshot id.

    Parameters
    ----------
    catalog
        The catalog.
    principal
        The reader.
    dotted
        The table.

    Returns
    -------
    int or None
        The snapshot.
    """
    return catalog.load_table(principal, _ref(dotted)).metadata.current_snapshot_id


def _part_files(tmp_path: Path) -> list[Path]:
    """List every stored part file.

    Parameters
    ----------
    tmp_path
        The storage root.

    Returns
    -------
    list of Path
        The files under ``_artifacts/table-uploads``.
    """
    root = tmp_path / "_artifacts" / "table-uploads"
    return sorted(p for p in root.rglob("*") if p.is_file()) if root.exists() else []


def test_parts_are_committed_as_one_snapshot(
    session: Session,
    principal: PrincipalRef,
    catalog: CatalogService,
    service: TableUploadService,
    tmp_path: Path,
) -> None:
    upload = _begin(service, principal, sources=("bronze.src",))
    for n in range(3):
        service.add_part(
            principal, "dev", upload.table_name, upload.id, n, _ids(n * 1000, 1000), now=NOW
        )
    assert len(_part_files(tmp_path)) == 3
    before = session.scalars(select(AuditEvent.id)).all()
    result = service.commit(principal, "dev", upload.table_name, upload.id, now=NOW)
    assert (result.rows, result.snapshot_id is not None) == (3000, True)
    assert _rows(catalog, principal, "gold.t") == list(range(3000))
    events = session.scalars(select(AuditEvent).where(AuditEvent.id.not_in(before))).all()
    writes = [e for e in events if e.event_type is AuditEventType.TABLE_WRITE]
    assert len(writes) == 1
    assert writes[0].detail["mode"] == "replace"
    edges = session.scalars(
        select(LineageEdge).where(LineageEdge.target_snapshot_id == result.snapshot_id)
    ).all()
    assert [e.source_name for e in edges] == ["bronze.src"]
    assert _part_files(tmp_path) == []


def test_an_append_upload_adds_one_snapshot(
    principal: PrincipalRef, catalog: CatalogService, service: TableUploadService
) -> None:
    before = _snapshot(catalog, principal, "gold.t")
    upload = _begin(service, principal, write="append", expected_snapshot_id=str(before))
    service.add_part(principal, "dev", upload.table_name, upload.id, 0, _ids(10, 2), now=NOW)
    service.add_part(principal, "dev", upload.table_name, upload.id, 1, _ids(20, 2), now=NOW)
    result = service.commit(principal, "dev", upload.table_name, upload.id, now=NOW)
    assert result.rows == 4
    assert _rows(catalog, principal, "gold.t") == [0, 10, 11, 20, 21]
    loaded = catalog.load_table(principal, _ref("gold.t"))
    assert loaded.metadata.current_snapshot_id == result.snapshot_id
    snapshot = loaded.metadata.snapshot_by_id(result.snapshot_id or 0)
    assert snapshot is not None and snapshot.parent_snapshot_id == before


def test_an_append_in_parts_to_a_partitioned_table_is_refused_and_one_request_is_not(
    principal: PrincipalRef, catalog: CatalogService, service: TableUploadService
) -> None:
    """What the stability page says of the writes to a table with a declared partition spec."""
    ref = _ref("gold.parted")
    spec = PartitionSpec(PartitionField(1, 1000, IdentityTransform(), "id"))
    schema = Schema(NestedField(1, "id", LongType(), required=False))
    catalog.create_table(principal, ref, schema=schema, partition_spec=spec)
    catalog.append(principal, ref, _ids(0, 2))
    upload = _begin(service, principal, "gold.parted", write="append")
    service.add_part(principal, "dev", upload.table_name, upload.id, 0, _ids(10, 2), now=NOW)
    with pytest.raises(ValidationError, match="into a partitioned table"):
        service.commit(principal, "dev", upload.table_name, upload.id, now=NOW)
    assert _rows(catalog, principal, "gold.parted") == [0, 1]


def test_a_first_run_creates_the_table_at_commit(
    principal: PrincipalRef, catalog: CatalogService, service: TableUploadService
) -> None:
    upload = _begin(service, principal, "gold.new", expected_snapshot_id="none")
    service.add_part(principal, "dev", upload.table_name, upload.id, 0, _ids(0, 5), now=NOW)
    with pytest.raises(NotFoundError):
        catalog.load_table(principal, _ref("gold.new"))
    result = service.commit(principal, "dev", upload.table_name, upload.id, now=NOW)
    assert _rows(catalog, principal, "gold.new") == [0, 1, 2, 3, 4]
    assert result.rows == 5


def test_a_first_append_run_creates_the_table_at_commit(
    principal: PrincipalRef, catalog: CatalogService, service: TableUploadService
) -> None:
    upload = _begin(service, principal, "gold.new", write="append", expected_snapshot_id="none")
    service.add_part(principal, "dev", upload.table_name, upload.id, 0, _ids(0, 2), now=NOW)
    service.commit(principal, "dev", upload.table_name, upload.id, now=NOW)
    assert _rows(catalog, principal, "gold.new") == [0, 1]


def test_nothing_is_visible_before_the_commit(
    principal: PrincipalRef, catalog: CatalogService, service: TableUploadService
) -> None:
    before = _snapshot(catalog, principal, "gold.t")
    upload = _begin(service, principal)
    service.add_part(principal, "dev", upload.table_name, upload.id, 0, _ids(5, 3), now=NOW)
    assert _snapshot(catalog, principal, "gold.t") == before
    assert _rows(catalog, principal, "gold.t") == [0]


def test_a_repeated_commit_returns_the_same_result(
    session: Session,
    principal: PrincipalRef,
    catalog: CatalogService,
    service: TableUploadService,
) -> None:
    upload = _begin(service, principal)
    service.add_part(principal, "dev", upload.table_name, upload.id, 0, _ids(0, 3), now=NOW)
    first = service.commit(principal, "dev", upload.table_name, upload.id, now=NOW)
    events = len(session.scalars(select(AuditEvent.id)).all())
    written = session.scalar(select(func.max(Table.bytes_written_total)))
    again = service.commit(
        principal, "dev", upload.table_name, upload.id, now=NOW + timedelta(seconds=5)
    )
    assert again == first
    assert written
    assert session.scalar(select(func.max(Table.bytes_written_total))) == written
    assert _snapshot(catalog, principal, "gold.t") == first.snapshot_id
    assert len(session.scalars(select(AuditEvent.id)).all()) == events


def test_a_commit_in_progress_is_not_run_twice(
    session: Session, principal: PrincipalRef, service: TableUploadService
) -> None:
    upload = _begin(service, principal)
    service.add_part(principal, "dev", upload.table_name, upload.id, 0, _ids(0, 3), now=NOW)
    session.execute(update(TableUpload).values(committed_at=NOW))
    session.commit()
    with pytest.raises(ConflictError) as caught:
        service.commit(principal, "dev", upload.table_name, upload.id, now=NOW)
    assert isinstance(caught.value, UploadCommitRunning)
    assert str(caught.value) == UPLOAD_COMMITTING.format(upload_id=upload.id, table="gold.t")


def test_a_part_with_other_columns_is_refused(
    principal: PrincipalRef, service: TableUploadService
) -> None:
    upload = _begin(service, principal)
    service.add_part(principal, "dev", upload.table_name, upload.id, 0, _ids(0, 2), now=NOW)
    other = pa.table({"id": pa.array(["a"], pa.string())})
    with pytest.raises(ValidationError) as caught:
        service.add_part(principal, "dev", upload.table_name, upload.id, 1, other, now=NOW)
    assert str(caught.value) == (
        f"Part 1 of upload {upload.id} has other columns than part 0: id is string here, "
        "int64 in part 0. Every part must have the same columns, in the same order, with the "
        "same types."
    )
    extra = _ids(0, 1).append_column("score", pa.array([1.0]))
    with pytest.raises(ValidationError, match="score is new here"):
        service.add_part(principal, "dev", upload.table_name, upload.id, 1, extra, now=NOW)
    renamed = pa.table({"key": pa.array([1], pa.int64())})
    with pytest.raises(ValidationError, match="id is missing here; key is new here"):
        service.add_part(principal, "dev", upload.table_name, upload.id, 1, renamed, now=NOW)


def test_parts_in_another_column_order_are_refused(
    principal: PrincipalRef, service: TableUploadService
) -> None:
    upload = _begin(service, principal, "gold.new", expected_snapshot_id="none")
    first = pa.table({"a": [1], "b": ["x"]})
    service.add_part(principal, "dev", upload.table_name, upload.id, 0, first, now=NOW)
    with pytest.raises(ValidationError, match="the columns are in another order"):
        service.add_part(
            principal, "dev", upload.table_name, upload.id, 1, first.select(["b", "a"]), now=NOW
        )


def test_parts_out_of_order_are_refused(
    principal: PrincipalRef, service: TableUploadService
) -> None:
    upload = _begin(service, principal)
    with pytest.raises(ConflictError) as caught:
        service.add_part(principal, "dev", upload.table_name, upload.id, 1, _ids(0, 2), now=NOW)
    assert str(caught.value) == UPLOAD_PART_ORDER.format(upload_id=upload.id, expected=0, number=1)


def test_a_repeated_last_part_is_answered_as_done(
    session: Session, principal: PrincipalRef, service: TableUploadService
) -> None:
    upload = _begin(service, principal)
    service.add_part(principal, "dev", upload.table_name, upload.id, 0, _ids(0, 2), now=NOW)
    again = service.add_part(principal, "dev", upload.table_name, upload.id, 0, _ids(0, 2), now=NOW)
    assert (again.parts, again.rows) == (1, 2)
    with pytest.raises(ConflictError):
        service.add_part(principal, "dev", upload.table_name, upload.id, 0, _ids(0, 3), now=NOW)


def test_rows_over_max_write_rows_are_refused(
    session: Session, principal: PrincipalRef, catalog: CatalogService
) -> None:
    service = _service(session, catalog, max_rows=5)
    upload = _begin(service, principal)
    service.add_part(principal, "dev", upload.table_name, upload.id, 0, _ids(0, 4), now=NOW)
    with pytest.raises(ValidationError) as caught:
        service.add_part(principal, "dev", upload.table_name, upload.id, 1, _ids(4, 2), now=NOW)
    assert str(caught.value) == UPLOAD_TOO_MANY_ROWS.format(upload_id=upload.id, rows=6, limit=5)


def _other_principal(session: Session) -> PrincipalRef:
    """Add a second user.

    Parameters
    ----------
    session
        Database session.

    Returns
    -------
    PrincipalRef
        The user.
    """
    row = Principal(id=uuid.uuid4(), name="other", type=PrincipalType.USER, is_active=True)
    session.add(row)
    session.commit()
    return PrincipalRef(id=row.id, name=row.name, type=row.type)


def test_another_principal_sees_no_upload(
    session: Session, principal: PrincipalRef, service: TableUploadService
) -> None:
    upload = _begin(service, principal)
    service.add_part(principal, "dev", upload.table_name, upload.id, 0, _ids(0, 2), now=NOW)
    other = _other_principal(session)
    unknown = uuid.uuid4()
    for upload_id, call in (
        (
            upload.id,
            lambda: service.add_part(
                other, "dev", upload.table_name, upload.id, 1, _ids(0, 2), now=NOW
            ),
        ),
        (upload.id, lambda: service.commit(other, "dev", upload.table_name, upload.id, now=NOW)),
        (upload.id, lambda: service.abort(other, "dev", upload.table_name, upload.id, now=NOW)),
        (
            unknown,
            lambda: service.add_part(principal, "dev", "gold.t", unknown, 0, _ids(0, 2), now=NOW),
        ),
    ):
        with pytest.raises(NotFoundError) as caught:
            call()
        assert str(caught.value) == UPLOAD_NOT_FOUND.format(upload_id=upload_id)
    assert session.get(TableUpload, upload.id) is not None


def test_an_expired_upload_is_not_found(
    principal: PrincipalRef, service: TableUploadService
) -> None:
    upload = _begin(service, principal)
    later = NOW + timedelta(seconds=TTL + 1)
    with pytest.raises(NotFoundError) as caught:
        service.add_part(principal, "dev", upload.table_name, upload.id, 0, _ids(0, 2), now=later)
    assert str(caught.value) == UPLOAD_NOT_FOUND.format(upload_id=upload.id)


def test_an_upload_of_another_environment_is_not_found(
    session: Session,
    principal: PrincipalRef,
    catalog: CatalogService,
    service: TableUploadService,
    tmp_path: Path,
) -> None:
    catalog.create_environment(
        principal,
        name="prod",
        storage=StorageConfig(scheme="file", root=f"file://{tmp_path}/prod", options={}),
    )
    upload = _begin(service, principal)
    with pytest.raises(NotFoundError):
        service.add_part(principal, "prod", upload.table_name, upload.id, 0, _ids(0, 2), now=NOW)


def _attempt(session: Session, principal: PrincipalRef) -> tuple[TaskRun, PrincipalRef]:
    """Put a Python task that produces `gold.t` into `running`, with claim 1.

    Parameters
    ----------
    session
        Database session.
    principal
        The run principal.

    Returns
    -------
    tuple
        The task run and the principal as its bound token authenticates it.
    """
    task = python_task_run(session, principal.id, asset="gold.t", inputs={"src": "bronze.src"})
    return task, dataclasses.replace(
        principal, run_context=RunContext(task_run_id=task.id, claim=1)
    )


def _reclaim(session: Session, task: TaskRun, actor: PrincipalRef, claim: int) -> PrincipalRef:
    """Move the task on to a new claim, as a lost worker's reclaim does.

    Parameters
    ----------
    session
        Database session.
    task
        The task run.
    actor
        The earlier attempt's principal.
    claim
        The new claim.

    Returns
    -------
    PrincipalRef
        The new attempt's principal.
    """
    session.execute(update(TaskRun).where(TaskRun.id == task.id).values(claim_count=claim))
    session.commit()
    return dataclasses.replace(actor, run_context=RunContext(task_run_id=task.id, claim=claim))


def test_a_task_attempt_commits_its_own_upload(
    session: Session,
    principal: PrincipalRef,
    catalog: CatalogService,
    service: TableUploadService,
) -> None:
    task, actor = _attempt(session, principal)
    upload = _begin(service, actor)
    assert (upload.task_run_id, upload.claim) == (task.id, 1)
    service.add_part(actor, "dev", upload.table_name, upload.id, 0, _ids(0, 2), now=NOW)
    service.commit(actor, "dev", upload.table_name, upload.id, now=NOW)
    assert _rows(catalog, principal, "gold.t") == [0, 1]


def test_a_superseded_claim_cannot_commit_its_upload(
    session: Session,
    principal: PrincipalRef,
    catalog: CatalogService,
    service: TableUploadService,
    tmp_path: Path,
) -> None:
    task, first = _attempt(session, principal)
    upload = _begin(service, first)
    service.add_part(first, "dev", upload.table_name, upload.id, 0, _ids(0, 2), now=NOW)
    before = _snapshot(catalog, principal, "gold.t")
    _reclaim(session, task, first, 2)
    with pytest.raises(PermissionDenied) as caught:
        service.commit(first, "dev", upload.table_name, upload.id, now=NOW)
    assert str(caught.value) == SUPERSEDED_MESSAGE
    assert _snapshot(catalog, principal, "gold.t") == before
    row = session.get(TableUpload, upload.id)
    assert row is not None and row.committed_at is None
    with pytest.raises(PermissionDenied):
        service.add_part(first, "dev", upload.table_name, upload.id, 1, _ids(2, 2), now=NOW)


def test_another_attempt_of_the_same_principal_sees_no_upload(
    session: Session, principal: PrincipalRef, service: TableUploadService
) -> None:
    task, first = _attempt(session, principal)
    upload = _begin(service, first)
    second = _reclaim(session, task, first, 2)
    with pytest.raises(NotFoundError):
        service.add_part(second, "dev", upload.table_name, upload.id, 0, _ids(0, 2), now=NOW)
    with pytest.raises(NotFoundError):
        service.add_part(principal, "dev", upload.table_name, upload.id, 0, _ids(0, 2), now=NOW)


def test_a_new_claim_clears_the_old_claims_uploads(
    session: Session,
    principal: PrincipalRef,
    catalog: CatalogService,
    service: TableUploadService,
    tmp_path: Path,
) -> None:
    task, first = _attempt(session, principal)
    old = _begin(service, first)
    service.add_part(first, "dev", old.table_name, old.id, 0, _ids(0, 2), now=NOW)
    mine = _begin(service, principal)
    second = _reclaim(session, task, first, 2)
    new = _begin(service, second)
    ids = set(session.scalars(select(TableUpload.id)).all())
    assert ids == {mine.id, new.id}
    assert _part_files(tmp_path) == []
    service.add_part(second, "dev", new.table_name, new.id, 0, _ids(7, 1), now=NOW)
    service.commit(second, "dev", new.table_name, new.id, now=NOW)
    assert _rows(catalog, principal, "gold.t") == [7]


def test_a_changed_table_conflicts_at_commit(
    principal: PrincipalRef, catalog: CatalogService, service: TableUploadService
) -> None:
    before = _snapshot(catalog, principal, "gold.t")
    upload = _begin(service, principal, write="append", expected_snapshot_id=str(before))
    service.add_part(principal, "dev", upload.table_name, upload.id, 0, _ids(5, 1), now=NOW)
    catalog.append(principal, _ref("gold.t"), _ids(9, 1))
    moved = _snapshot(catalog, principal, "gold.t")
    with pytest.raises(ConflictError):
        service.commit(principal, "dev", upload.table_name, upload.id, now=NOW)
    assert _snapshot(catalog, principal, "gold.t") == moved
    assert _rows(catalog, principal, "gold.t") == [0, 9]


def test_a_failed_commit_can_be_sent_again(
    session: Session,
    principal: PrincipalRef,
    catalog: CatalogService,
    service: TableUploadService,
) -> None:
    upload = _begin(service, principal, "gold.later", expected_snapshot_id="none")
    service.add_part(principal, "dev", upload.table_name, upload.id, 0, _ids(0, 2), now=NOW)
    catalog.write_batches(
        principal,
        _ref("gold.later"),
        mode=WriteMode.CREATE,
        schema=_ids(0, 1).schema,
        batches=_ids(0, 1).to_batches(),
    )
    with pytest.raises(ConflictError):
        service.commit(principal, "dev", upload.table_name, upload.id, now=NOW)
    row = session.get(TableUpload, upload.id)
    assert row is not None and row.committed_at is None


def test_begin_refuses_what_a_write_would_refuse(
    session: Session, principal: PrincipalRef, catalog: CatalogService
) -> None:
    readable = ActionAllowList(Action.READ_TABLE)
    reader = TableUploadService(
        session,
        CatalogService(session, StorageResolver(session), readable),
        StorageResolver(session),
        readable,
        ttl_seconds=TTL,
        max_rows=10,
    )
    with pytest.raises(PermissionDenied, match="WRITE_TABLE"):
        _begin(reader, principal)
    session.execute(update(Environment).where(Environment.name == "dev").values(is_protected=True))
    session.commit()
    service = _service(session, catalog)
    with pytest.raises(PermissionDenied, match="protected"):
        _begin(service, principal)
    with pytest.raises(NotFoundError):
        _begin(_service(session, catalog), principal, "gold.missing")
    assert session.scalars(select(TableUpload)).all() == []


def test_begin_refuses_a_write_mode_it_cannot_stage(
    principal: PrincipalRef, service: TableUploadService
) -> None:
    with pytest.raises(ValidationError) as caught:
        _begin(service, principal, write="merge")
    assert str(caught.value) == UPLOAD_WRITE_MODE.format(write="merge")


def test_begin_refuses_a_source_the_caller_cannot_read(
    principal: PrincipalRef, service: TableUploadService
) -> None:
    with pytest.raises(NotFoundError):
        _begin(service, principal, sources=("bronze.missing",))


def test_an_abort_deletes_the_parts(
    session: Session, principal: PrincipalRef, service: TableUploadService, tmp_path: Path
) -> None:
    upload = _begin(service, principal)
    service.add_part(principal, "dev", upload.table_name, upload.id, 0, _ids(0, 2), now=NOW)
    service.abort(principal, "dev", upload.table_name, upload.id, now=NOW)
    assert _part_files(tmp_path) == []
    assert session.get(TableUpload, upload.id) is None


def test_a_committed_upload_cannot_be_aborted(
    principal: PrincipalRef, service: TableUploadService
) -> None:
    upload = _begin(service, principal)
    service.add_part(principal, "dev", upload.table_name, upload.id, 0, _ids(0, 2), now=NOW)
    service.commit(principal, "dev", upload.table_name, upload.id, now=NOW)
    with pytest.raises(ConflictError) as caught:
        service.abort(principal, "dev", upload.table_name, upload.id, now=NOW)
    assert str(caught.value) == UPLOAD_COMMITTED.format(upload_id=upload.id)
    with pytest.raises(ConflictError) as closed:
        service.add_part(principal, "dev", upload.table_name, upload.id, 1, _ids(0, 2), now=NOW)
    assert str(closed.value) == UPLOAD_CLOSED.format(upload_id=upload.id)


def test_an_empty_upload_cannot_commit(
    principal: PrincipalRef, service: TableUploadService
) -> None:
    upload = _begin(service, principal)
    with pytest.raises(ValidationError) as caught:
        service.commit(principal, "dev", upload.table_name, upload.id, now=NOW)
    assert str(caught.value) == UPLOAD_EMPTY.format(upload_id=upload.id)


def test_a_part_without_rows_still_writes_the_columns(
    principal: PrincipalRef, catalog: CatalogService, service: TableUploadService
) -> None:
    upload = _begin(service, principal, "gold.empty", expected_snapshot_id="none")
    service.add_part(principal, "dev", upload.table_name, upload.id, 0, _ids(0, 0), now=NOW)
    result = service.commit(principal, "dev", upload.table_name, upload.id, now=NOW)
    assert result.rows == 0
    loaded = catalog.load_table(principal, _ref("gold.empty"))
    assert [f.name for f in loaded.metadata.schema().fields] == ["id"]


def test_a_principal_holds_at_most_sixteen_open_uploads(
    session: Session, principal: PrincipalRef, service: TableUploadService
) -> None:
    for _ in range(MAX_OPEN_TABLE_UPLOADS):
        _begin(service, principal)
    with pytest.raises(LimitReachedError) as caught:
        _begin(service, principal)
    assert str(caught.value) == UPLOADS_OPEN.format(ttl=TTL)
    assert (caught.value.code, caught.value.retry_after) == ("table_uploads_open", TTL)
    later = NOW + timedelta(seconds=TTL + 1)
    _begin(service, principal, now=later)
    assert len(session.scalars(select(TableUpload)).all()) == 1


def test_expired_uploads_and_their_parts_are_swept(
    session: Session,
    principal: PrincipalRef,
    catalog: CatalogService,
    service: TableUploadService,
    tmp_path: Path,
) -> None:
    open_one = _begin(service, principal)
    service.add_part(principal, "dev", open_one.table_name, open_one.id, 0, _ids(0, 2), now=NOW)
    committed = _begin(service, principal)
    service.add_part(principal, "dev", committed.table_name, committed.id, 0, _ids(0, 2), now=NOW)
    service.commit(principal, "dev", committed.table_name, committed.id, now=NOW)
    almost = NOW + timedelta(seconds=TTL - 1)
    fresh = _begin(service, principal, now=almost)
    service.add_part(principal, "dev", fresh.table_name, fresh.id, 0, _ids(0, 2), now=almost)
    swept = sweep_table_uploads(
        session, StorageResolver(session), now=NOW + timedelta(seconds=TTL + 1)
    )
    assert swept == 2
    assert set(session.scalars(select(TableUpload.id)).all()) == {fresh.id}
    assert [p.parent.name for p in _part_files(tmp_path)] == [str(fresh.id)]


def test_the_sweep_stops_when_asked_and_at_its_limit(
    session: Session, principal: PrincipalRef, service: TableUploadService
) -> None:
    for _ in range(3):
        _begin(service, principal)
    later = NOW + timedelta(seconds=TTL + 1)
    resolver = StorageResolver(session)
    assert sweep_table_uploads(session, resolver, now=later, should_stop=lambda: True) == 0
    assert sweep_table_uploads(session, resolver, now=later, limit=2) == 2
    assert sweep_table_uploads(session, resolver, now=later) == 1


def test_a_part_keeps_an_upload_alive(
    principal: PrincipalRef, catalog: CatalogService, service: TableUploadService
) -> None:
    upload = _begin(service, principal)
    for n in range(3):
        at = NOW + timedelta(seconds=(n + 1) * (TTL - 10))
        service.add_part(principal, "dev", upload.table_name, upload.id, n, _ids(n, 1), now=at)
    at = NOW + timedelta(seconds=4 * (TTL - 10))
    result = service.commit(principal, "dev", upload.table_name, upload.id, now=at)
    assert result.rows == 3


def test_the_part_path_is_under_the_uploads_prefix() -> None:
    upload_id = uuid.UUID(int=1)
    assert upload_part_path(upload_id, 12) == (
        "_artifacts/table-uploads/00000000-0000-0000-0000-000000000001/part-000012.arrow"
    )


def test_a_part_that_allows_missing_values_unlike_part_0_is_refused(
    principal: PrincipalRef, service: TableUploadService
) -> None:
    upload = _begin(service, principal, "gold.new", expected_snapshot_id="none")
    strict = pa.schema([pa.field("id", pa.int64(), nullable=False)])
    service.add_part(
        principal, "dev", upload.table_name, upload.id, 0, _ids(0, 1).cast(strict), now=NOW
    )
    with pytest.raises(ValidationError, match="id allows missing values here, unlike part 0"):
        service.add_part(principal, "dev", upload.table_name, upload.id, 1, _ids(1, 1), now=NOW)


def test_a_part_that_does_not_allow_missing_values_unlike_part_0_is_refused(
    principal: PrincipalRef, service: TableUploadService
) -> None:
    upload = _begin(service, principal, "gold.new", expected_snapshot_id="none")
    service.add_part(principal, "dev", upload.table_name, upload.id, 0, _ids(0, 1), now=NOW)
    strict = pa.schema([pa.field("id", pa.int64(), nullable=False)])
    with pytest.raises(ValidationError, match="id does not allow missing values here"):
        service.add_part(
            principal, "dev", upload.table_name, upload.id, 1, _ids(1, 1).cast(strict), now=NOW
        )


def test_an_upload_holds_at_most_the_most_parts(
    principal: PrincipalRef, service: TableUploadService, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("lakana_core.catalog.table_uploads.MAX_UPLOAD_PARTS", 1)
    upload = _begin(service, principal)
    service.add_part(principal, "dev", upload.table_name, upload.id, 0, _ids(0, 1), now=NOW)
    with pytest.raises(ValidationError) as caught:
        service.add_part(principal, "dev", upload.table_name, upload.id, 1, _ids(1, 1), now=NOW)
    assert str(caught.value) == UPLOAD_TOO_MANY_PARTS.format(upload_id=upload.id)


def test_a_copy_of_a_part_that_lands_first_answers_the_part_as_done(
    session: Session,
    principal: PrincipalRef,
    service: TableUploadService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A resent part whose first copy finished while this one was stored is answered as done."""
    upload = _begin(service, principal)
    real = table_uploads._ipc_file

    def first_copy_lands(data: pa.Table) -> bytes:
        session.execute(
            update(TableUpload)
            .where(TableUpload.id == upload.id)
            .values(parts=1, rows=data.num_rows, last_part_rows=data.num_rows)
        )
        session.commit()
        return real(data)

    monkeypatch.setattr(table_uploads, "_ipc_file", first_copy_lands)
    done = service.add_part(principal, "dev", upload.table_name, upload.id, 0, _ids(0, 2), now=NOW)
    assert (done.parts, done.rows) == (1, 2)


def test_two_commits_at_once_write_once(
    session: Session,
    principal: PrincipalRef,
    catalog: CatalogService,
    service: TableUploadService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    upload = _begin(service, principal)
    service.add_part(principal, "dev", upload.table_name, upload.id, 0, _ids(0, 2), now=NOW)
    before = _snapshot(catalog, principal, "gold.t")
    real = catalog.resolve_lineage_sources

    def other_commit_starts(*args: object, **kwargs: object) -> object:
        session.execute(update(TableUpload).values(committed_at=NOW))
        return real(*args, **kwargs)  # ty: ignore[invalid-argument-type]

    monkeypatch.setattr(catalog, "resolve_lineage_sources", other_commit_starts)
    with pytest.raises(ConflictError) as caught:
        service.commit(principal, "dev", upload.table_name, upload.id, now=NOW)
    assert isinstance(caught.value, UploadCommitRunning)
    assert str(caught.value) == UPLOAD_COMMITTING.format(upload_id=upload.id, table="gold.t")
    assert _snapshot(catalog, principal, "gold.t") == before


def test_a_repeated_commit_returns_the_schema_change(
    principal: PrincipalRef, catalog: CatalogService, service: TableUploadService
) -> None:
    upload = service.begin(
        principal,
        "dev",
        "gold.t",
        write="replace",
        expected_snapshot_id=None,
        evolve_schema=True,
        sources=(),
        source_versions=None,
        now=NOW,
    )
    wider = _ids(0, 1).append_column("score", pa.array([1.5]))
    service.add_part(principal, "dev", upload.table_name, upload.id, 0, wider, now=NOW)
    first = service.commit(principal, "dev", upload.table_name, upload.id, now=NOW)
    assert not first.schema_diff.is_empty()
    assert service.commit(principal, "dev", upload.table_name, upload.id, now=NOW) == first


def test_parts_that_cannot_be_deleted_after_the_commit_are_left_to_the_sweep(
    session: Session,
    principal: PrincipalRef,
    catalog: CatalogService,
    service: TableUploadService,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    upload = _begin(service, principal)
    service.add_part(principal, "dev", upload.table_name, upload.id, 0, _ids(3, 1), now=NOW)

    def unreachable(*args: object) -> None:
        raise StorageUnavailableError("the store is down")

    monkeypatch.setattr(table_uploads, "_delete_parts", unreachable)
    result = service.commit(principal, "dev", upload.table_name, upload.id, now=NOW)
    assert result.rows == 1
    assert _rows(catalog, principal, "gold.t") == [3]
    assert f"committed table upload {upload.id} (StorageUnavailableError)" in caplog.text
    monkeypatch.undo()
    swept = sweep_table_uploads(
        session, StorageResolver(session), now=NOW + timedelta(seconds=TTL + 1)
    )
    assert swept == 1
    assert _part_files(tmp_path) == []


def test_an_upload_whose_parts_cannot_be_deleted_expires_for_the_sweep(
    session: Session,
    principal: PrincipalRef,
    service: TableUploadService,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    task, first = _attempt(session, principal)
    old = _begin(service, first)
    service.add_part(first, "dev", old.table_name, old.id, 0, _ids(0, 2), now=NOW)
    second = _reclaim(session, task, first, 2)

    def unreachable(*args: object) -> None:
        raise StorageUnavailableError("the store is down")

    monkeypatch.setattr(table_uploads, "_delete_parts", unreachable)
    _begin(service, second)
    row = session.get(TableUpload, old.id)
    assert row is not None and row.expires_at <= NOW
    assert sweep_table_uploads(session, StorageResolver(session), now=NOW) == 0
    monkeypatch.undo()
    assert sweep_table_uploads(session, StorageResolver(session), now=NOW) == 1
    assert _part_files(tmp_path) == []


def test_a_bound_scope_without_a_run_context_is_refused(
    session: Session, principal: PrincipalRef, service: TableUploadService
) -> None:
    _, actor = _attempt(session, principal)
    bound = BoundTask(
        task_run_id=uuid.uuid4(),
        claim=1,
        asset="gold.t",
        inputs=(),
        readable=(),
        output="table",
    )
    headless = dataclasses.replace(
        actor,
        task_scope=TaskScope(environment="dev", asset_scope=[], token_id=uuid.uuid4(), bound=bound),
        run_context=None,
    )
    with pytest.raises(PermissionDenied) as caught:
        _begin(service, headless)
    assert str(caught.value) == SUPERSEDED_MESSAGE


def test_an_upload_is_not_found_under_another_table(
    principal: PrincipalRef, service: TableUploadService
) -> None:
    upload = _begin(service, principal)
    with pytest.raises(NotFoundError) as caught:
        service.add_part(principal, "dev", "bronze.src", upload.id, 0, _ids(0, 1), now=NOW)
    assert str(caught.value) == UPLOAD_NOT_FOUND.format(upload_id=upload.id)


def test_a_part_is_checked_before_its_body_is_read(
    principal: PrincipalRef, service: TableUploadService
) -> None:
    upload = _begin(service, principal)
    service.check_part(principal, "dev", "gold.t", upload.id, 0, now=NOW)
    service.add_part(principal, "dev", "gold.t", upload.id, 0, _ids(0, 1), now=NOW)
    service.check_part(principal, "dev", "gold.t", upload.id, 0, now=NOW)
    service.check_part(principal, "dev", "gold.t", upload.id, 1, now=NOW)
    with pytest.raises(ConflictError) as caught:
        service.check_part(principal, "dev", "gold.t", upload.id, 3, now=NOW)
    assert str(caught.value) == UPLOAD_PART_ORDER.format(upload_id=upload.id, expected=1, number=3)
    with pytest.raises(NotFoundError):
        service.check_part(principal, "dev", "gold.t", uuid.uuid4(), 0, now=NOW)


def test_the_sweep_does_not_stick_on_what_a_store_lists_besides_the_parts(
    session: Session, principal: PrincipalRef, service: TableUploadService, tmp_path: Path
) -> None:
    """An object store may list the emptied directory; only part files are deleted."""
    upload = _begin(service, principal)
    service.add_part(principal, "dev", "gold.t", upload.id, 0, _ids(0, 1), now=NOW)
    leftover = tmp_path / "_artifacts" / "table-uploads" / str(upload.id) / "marker"
    leftover.write_bytes(b"")
    swept = sweep_table_uploads(
        session, StorageResolver(session), now=NOW + timedelta(seconds=TTL + 1)
    )
    assert swept == 1
    assert leftover.exists()
    assert [p for p in _part_files(tmp_path) if p.name.startswith("part-")] == []


@pytest.mark.parametrize(
    "failure",
    [WriteOutcomeUnknownError("the database did not answer"), KeyboardInterrupt()],
    ids=["outcome-unknown", "interrupted"],
)
def test_a_commit_whose_outcome_is_unknown_is_never_sent_again(
    session: Session,
    principal: PrincipalRef,
    catalog: CatalogService,
    service: TableUploadService,
    monkeypatch: pytest.MonkeyPatch,
    failure: BaseException,
) -> None:
    """The write may have landed: a repeat is told to look at the table, never writes again."""
    upload = _begin(service, principal, write="append")
    service.add_part(principal, "dev", "gold.t", upload.id, 0, _ids(5, 1), now=NOW)

    def unknown(*args: object, **kwargs: object) -> None:
        raise failure

    monkeypatch.setattr(catalog, "write_or_create", unknown)
    with pytest.raises(type(failure)):
        service.commit(principal, "dev", "gold.t", upload.id, now=NOW)
    monkeypatch.undo()
    with pytest.raises(ConflictError) as caught:
        service.commit(principal, "dev", "gold.t", upload.id, now=NOW)
    assert isinstance(caught.value, UploadOutcomeUnknown)
    assert str(caught.value) == UPLOAD_OUTCOME_UNKNOWN.format(upload_id=upload.id, table="gold.t")
    assert _rows(catalog, principal, "gold.t") == [0]


@pytest.mark.parametrize(
    "failure",
    [WriteOutcomeUnknownError("the database did not answer"), KeyboardInterrupt()],
    ids=["outcome-unknown", "interrupted"],
)
def test_an_unknown_outcome_is_answered_even_when_it_cannot_be_recorded(
    session: Session,
    principal: PrincipalRef,
    catalog: CatalogService,
    service: TableUploadService,
    monkeypatch: pytest.MonkeyPatch,
    failure: BaseException,
) -> None:
    """The database that left the outcome unknown is still down: its own error stays hidden.

    The mark stays too, so a repeat, once the database is back, never writes the rows again.
    """
    upload = _begin(service, principal, write="append")
    service.add_part(principal, "dev", "gold.t", upload.id, 0, _ids(5, 1), now=NOW)

    def down(*args: object, **kwargs: object) -> None:
        raise OperationalError("UPDATE table_uploads", {}, Exception("connection refused"))

    def unknown(*args: object, **kwargs: object) -> None:
        monkeypatch.setattr(session, "execute", down)
        raise failure

    monkeypatch.setattr(catalog, "write_or_create", unknown)
    with pytest.raises(type(failure)) as caught:
        service.commit(principal, "dev", "gold.t", upload.id, now=NOW)
    assert caught.value is failure
    monkeypatch.undo()
    with pytest.raises(UploadCommitRunning, match=r"look at gold\.t's latest snapshot"):
        service.commit(principal, "dev", "gold.t", upload.id, now=NOW)
    assert _rows(catalog, principal, "gold.t") == [0]


def test_a_commit_that_failed_before_it_landed_can_be_sent_again(
    principal: PrincipalRef,
    catalog: CatalogService,
    service: TableUploadService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`write_batches` lets an ordinary error out only once nothing landed: the mark goes."""
    upload = _begin(service, principal, write="append")
    service.add_part(principal, "dev", "gold.t", upload.id, 0, _ids(5, 1), now=NOW)

    def storage_broke(*args: object, **kwargs: object) -> None:
        raise OSError("the store reset the connection")

    monkeypatch.setattr(catalog, "write_or_create", storage_broke)
    with pytest.raises(OSError):
        service.commit(principal, "dev", "gold.t", upload.id, now=NOW)
    monkeypatch.undo()
    assert service.commit(principal, "dev", "gold.t", upload.id, now=NOW).rows == 1
    assert _rows(catalog, principal, "gold.t") == [0, 5]


def test_a_part_that_lands_while_the_commit_begins_is_refused_not_dropped(
    session: Session,
    principal: PrincipalRef,
    catalog: CatalogService,
    service: TableUploadService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    upload = _begin(service, principal)
    service.add_part(principal, "dev", "gold.t", upload.id, 0, _ids(5, 1), now=NOW)
    real = catalog.resolve_lineage_sources

    def a_part_lands(*args: object, **kwargs: object) -> object:
        session.execute(update(TableUpload).values(parts=2))
        return real(*args, **kwargs)  # ty: ignore[invalid-argument-type]

    monkeypatch.setattr(catalog, "resolve_lineage_sources", a_part_lands)
    with pytest.raises(ConflictError) as caught:
        service.commit(principal, "dev", "gold.t", upload.id, now=NOW)
    assert str(caught.value) == UPLOAD_PARTS_CHANGED.format(upload_id=upload.id)
    row = session.get(TableUpload, upload.id)
    assert row is not None and row.committed_at is None
    assert _rows(catalog, principal, "gold.t") == [0]


def test_a_long_commit_can_be_repeated_for_the_lifetime_after_it_finished(
    session: Session, principal: PrincipalRef, catalog: CatalogService
) -> None:
    finished = NOW + timedelta(seconds=2 * TTL)
    service = TableUploadService(
        session,
        catalog,
        StorageResolver(session),
        AllowAllAuthorization(),
        ttl_seconds=TTL,
        max_rows=100,
        clock=lambda: finished,
    )
    upload = _begin(service, principal)
    service.add_part(principal, "dev", "gold.t", upload.id, 0, _ids(5, 1), now=NOW)
    first = service.commit(principal, "dev", "gold.t", upload.id, now=NOW)
    later = finished + timedelta(seconds=TTL - 1)
    assert service.commit(principal, "dev", "gold.t", upload.id, now=later) == first


def test_a_part_whose_upload_was_deleted_meanwhile_leaves_no_file(
    session: Session,
    principal: PrincipalRef,
    service: TableUploadService,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    upload = _begin(service, principal)
    real = table_uploads._ipc_file

    def withdrawn_meanwhile(data: pa.Table) -> bytes:
        session.execute(delete(TableUpload).where(TableUpload.id == upload.id))
        session.commit()
        return real(data)

    monkeypatch.setattr(table_uploads, "_ipc_file", withdrawn_meanwhile)
    with pytest.raises(NotFoundError) as caught:
        service.add_part(principal, "dev", "gold.t", upload.id, 0, _ids(0, 1), now=NOW)
    assert str(caught.value) == UPLOAD_NOT_FOUND.format(upload_id=upload.id)
    assert _part_files(tmp_path) == []


class _Clock:
    """The database's clock, moved by hand.

    Parameters
    ----------
    monkeypatch
        Puts it in place of the real one.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.now = NOW
        monkeypatch.setattr(table_uploads, "db_now", lambda _: self.now)


def _ask(service: TableUploadService, p: PrincipalRef, upload_id: uuid.UUID) -> str:
    """Send a commit again that has started already.

    Parameters
    ----------
    service
        The service.
    p
        The caller.
    upload_id
        The upload.

    Returns
    -------
    str
        The answer: ``running`` or ``unknown``.
    """
    with pytest.raises(ConflictError) as caught:
        service.commit(p, "dev", "gold.t", upload_id, now=NOW)
    if isinstance(caught.value, UploadCommitRunning):
        return "running"
    assert isinstance(caught.value, UploadOutcomeUnknown)
    return "unknown"


def test_a_commit_whose_server_was_killed_reads_as_unknown_within_minutes(
    session: Session,
    principal: PrincipalRef,
    catalog: CatalogService,
    service: TableUploadService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = _Clock(monkeypatch)
    upload = _begin(service, principal, write="append")
    service.add_part(principal, "dev", "gold.t", upload.id, 0, _ids(5, 1), now=NOW)
    session.execute(update(TableUpload).values(committed_at=NOW))  # and nobody runs it
    session.commit()

    answers = []
    for seconds in (3600, 60, 59, 1, 86400):
        clock.now += timedelta(seconds=seconds)
        answers.append(_ask(service, principal, upload.id))

    # However old the mark is, the first answer gives the commit time to show that it runs.
    assert answers == ["running", "running", "running", "unknown", "unknown"]
    assert _rows(catalog, principal, "gold.t") == [0]


@pytest.mark.parametrize("paused_at", ["before it lands", "after it landed"])
def test_a_commit_that_was_paused_and_goes_on_never_contradicts_the_answer(
    session: Session,
    principal: PrincipalRef,
    catalog: CatalogService,
    service: TableUploadService,
    monkeypatch: pytest.MonkeyPatch,
    paused_at: str,
) -> None:
    """Whoever was told `unknown` looks at the table; nothing may land after that look."""
    clock = _Clock(monkeypatch)
    upload = _begin(service, principal, write="append")
    service.add_part(principal, "dev", "gold.t", upload.id, 0, _ids(5, 1), now=NOW)
    real, seen = catalog.write_or_create, []

    def pause() -> None:
        assert _ask(service, principal, upload.id) == "running"
        clock.now += table_uploads.COMMIT_PATIENCE
        assert _ask(service, principal, upload.id) == "unknown"
        seen.append(_rows(catalog, principal, "gold.t"))

    def paused(*args: object, **kwargs: object) -> object:
        if paused_at == "before it lands":
            pause()
        result = real(*args, **kwargs)  # ty: ignore[invalid-argument-type]
        if paused_at == "after it landed":
            pause()
        return result

    monkeypatch.setattr(catalog, "write_or_create", paused)
    if paused_at == "before it lands":
        with pytest.raises(UploadOutcomeUnknown):
            service.commit(principal, "dev", "gold.t", upload.id, now=NOW)
        assert _ask(service, principal, upload.id) == "unknown"
    else:
        done = service.commit(principal, "dev", "gold.t", upload.id, now=NOW)
        assert service.commit(principal, "dev", "gold.t", upload.id, now=NOW) == done

    assert seen == [_rows(catalog, principal, "gold.t")]


def test_a_commit_whose_upload_was_swept_meanwhile_lands_nothing(
    session: Session,
    principal: PrincipalRef,
    catalog: CatalogService,
    service: TableUploadService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Whoever was told `unknown` a day ago is not surprised by rows either."""
    clock = _Clock(monkeypatch)
    upload = _begin(service, principal, write="append")
    service.add_part(principal, "dev", "gold.t", upload.id, 0, _ids(5, 1), now=NOW)
    real = catalog.write_batches

    def paused(*args: object, **kwargs: object) -> object:
        read = list(kwargs.pop("batches"))  # ty: ignore[invalid-argument-type]
        _ask(service, principal, upload.id)
        clock.now += table_uploads.COMMIT_PATIENCE
        assert _ask(service, principal, upload.id) == "unknown"
        later = NOW + table_uploads.COMMIT_HOLD + timedelta(seconds=1)
        assert sweep_table_uploads(session, StorageResolver(session), now=later) == 1
        return real(*args, batches=read, **kwargs)  # ty: ignore[invalid-argument-type]

    monkeypatch.setattr(catalog, "write_batches", paused)
    with pytest.raises(UploadOutcomeUnknown):
        service.commit(principal, "dev", "gold.t", upload.id, now=NOW)
    assert _rows(catalog, principal, "gold.t") == [0]


def test_a_commit_that_runs_for_days_keeps_its_upload(
    session: Session,
    principal: PrincipalRef,
    service: TableUploadService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = _Clock(monkeypatch)
    upload = _begin(service, principal, write="append")
    service.add_part(principal, "dev", "gold.t", upload.id, 0, _ids(5, 1), now=NOW)
    session.execute(
        update(TableUpload).values(committed_at=NOW, expires_at=NOW + table_uploads.COMMIT_HOLD)
    )
    session.commit()
    sign = table_uploads._SignOfLife(session, upload.id, "gold.t")

    for _ in range(9):
        clock.now += timedelta(hours=8)
        assert sweep_table_uploads(session, StorageResolver(session), now=clock.now) == 0
        assert sign.renew() is False  # nobody doubted it

    session.execute(update(TableUpload).values(commit_unknown=True))
    session.commit()
    sign.renew()
    later = clock.now + table_uploads.COMMIT_HOLD
    assert sweep_table_uploads(session, StorageResolver(session), now=later) == 1


def test_a_commit_that_failed_after_it_was_taken_for_dead_is_not_sent_again(
    principal: PrincipalRef,
    catalog: CatalogService,
    service: TableUploadService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Its caller learns why it failed; whoever was told `unknown` keeps that answer."""
    clock = _Clock(monkeypatch)
    upload = _begin(service, principal, write="append")
    service.add_part(principal, "dev", "gold.t", upload.id, 0, _ids(5, 1), now=NOW)

    def fails_late(*args: object, **kwargs: object) -> None:
        _ask(service, principal, upload.id)
        clock.now += table_uploads.COMMIT_PATIENCE
        assert _ask(service, principal, upload.id) == "unknown"
        raise OSError("the store reset the connection")

    monkeypatch.setattr(catalog, "write_or_create", fails_late)
    with pytest.raises(OSError):
        service.commit(principal, "dev", "gold.t", upload.id, now=NOW)
    monkeypatch.undo()
    assert _ask(service, principal, upload.id) == "unknown"
    assert _rows(catalog, principal, "gold.t") == [0]


def test_a_slow_commit_that_still_runs_is_never_taken_for_dead(
    catalog_template: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The server answers every doubt by itself, also after the database was away."""
    engine = create_engine(DatabaseConfig(url=copied_catalog(catalog_template, tmp_path / "db")))
    clock = _Clock(monkeypatch)
    monkeypatch.setattr(table_uploads, "COMMIT_BEAT_SECONDS", 0.001)
    with Session(engine) as session, Session(engine) as other_request:
        writer = Principal(id=uuid.uuid4(), type=PrincipalType.USER, name="writer")
        session.add(writer)
        session.commit()
        p = PrincipalRef(id=writer.id, name=writer.name, type=writer.type)
        catalog = CatalogService(session, StorageResolver(session), AllowAllAuthorization())
        storage = StorageConfig(scheme="file", root=f"file://{tmp_path}/lake", options={})
        catalog.create_environment(p, name="dev", storage=storage)
        catalog.write_batches(
            p, _ref("gold.t"), mode=WriteMode.CREATE, schema=_ids(0, 1).schema, batches=[]
        )
        service = _service(session, catalog)
        asking = _service(
            other_request,
            CatalogService(other_request, StorageResolver(other_request), AllowAllAuthorization()),
        )
        upload_id = _begin(service, p, write="append").id
        service.add_part(p, "dev", "gold.t", upload_id, 0, _ids(5, 1), now=NOW)
        real, answered = catalog.write_or_create, threading.Event()
        renew = table_uploads._SignOfLife.renew
        failures = [OperationalError("UPDATE table_uploads", {}, Exception("gone away"))]

        def renewed(sign: table_uploads._SignOfLife) -> bool:
            if failures:
                raise failures.pop()
            doubted = renew(sign)
            if doubted:
                answered.set()
            return doubted

        monkeypatch.setattr(table_uploads._SignOfLife, "renew", renewed)

        def slow(*args: object, **kwargs: object) -> object:
            for _ in range(3):
                answered.clear()
                assert _ask(asking, p, upload_id) == "running"
                assert answered.wait(20)
                clock.now += 10 * table_uploads.COMMIT_PATIENCE
            return real(*args, **kwargs)  # ty: ignore[invalid-argument-type]

        monkeypatch.setattr(catalog, "write_or_create", slow)
        assert service.commit(p, "dev", "gold.t", upload_id, now=NOW).rows == 1
        assert _rows(catalog, p, "gold.t") == [5]
    engine.dispose()
