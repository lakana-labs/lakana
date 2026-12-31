"""The sweep of the usage records: folding, a day's storage, removal, and what names leave."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest import mock

import pyarrow as pa
import pytest
from core_test_helpers import _config
from pyiceberg.schema import Schema
from pyiceberg.types import LongType, NestedField
from sqlalchemy import select
from sqlalchemy.orm import Session

from lakana_core.auth import AllowAllAuthorization, PrincipalRef
from lakana_core.catalog.location_sweep import sweep_table_locations
from lakana_core.catalog.service import CatalogService
from lakana_core.identifiers import NamespacePath, TableRef
from lakana_core.models import (
    ArtifactBlob,
    Environment,
    EnvironmentDeployment,
    JobVersion,
    Namespace,
    QueryRun,
    Repository,
    RepositoryKind,
    Table,
    TableType,
    TaskRun,
    UsageStorage,
    UsageWork,
    WriteMode,
)
from lakana_core.projects.repositories import RepositoryService
from lakana_core.storage.resolver import StorageResolver
from lakana_core.usage import upkeep
from lakana_core.usage.recording import LARGEST
from lakana_core.usage.upkeep import oldest_kept_day, record_storage, sweep_usage

_TODAY = date(2026, 12, 28)
_NOW = datetime(2026, 12, 28, 12)
_REF = TableRef("dev", NamespacePath.from_parts(["silver", "eu"]), "orders")
_ROWS = pa.table(
    {"id": pa.array([1, 2, 3], pa.int64())},
    schema=pa.schema([pa.field("id", pa.int64(), nullable=False)]),
)


@pytest.fixture(autouse=True)
def _today(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hold the database's clock at noon of `_TODAY`.

    Parameters
    ----------
    monkeypatch
        Replaces the clock.
    """
    monkeypatch.setattr(upkeep, "db_now", lambda _session: _NOW)


@pytest.fixture
def dev(
    catalog: CatalogService, principal: PrincipalRef, tmp_path: Path, session: Session
) -> Environment:
    """Provide `dev` with `silver.eu.orders`, built once by the deployed project `shop`.

    Parameters
    ----------
    catalog
        The allow-all catalog.
    principal
        The acting principal.
    tmp_path
        The storage root.
    session
        Database session.

    Returns
    -------
    Environment
        The environment.
    """
    catalog.create_environment(principal, name="dev", storage=_config(tmp_path))
    catalog.create_namespace(principal, "dev", _REF.namespace)
    catalog.create_table(
        principal, _REF, schema=Schema(NestedField(1, "id", LongType(), required=True))
    )
    environment = session.scalars(select(Environment)).one()
    repository = Repository(
        id=uuid.uuid4(), name="shop", kind=RepositoryKind.HTTPS, url="https://example.com/r.git"
    )
    session.add(repository)
    session.flush()
    version = JobVersion(
        id=uuid.uuid4(),
        repository_id=repository.id,
        environment_id=environment.id,
        commit_sha="a" * 40,
        manifest_json={"assets": [{"table": _REF.dotted()}]},
        code_uri="file:///code.tar.gz",
        code_sha256="0" * 64,
        code_bytes=70,
    )
    session.add(version)
    session.flush()
    session.add(
        EnvironmentDeployment(
            environment_id=environment.id,
            repository_id=repository.id,
            current_job_version_id=version.id,
        )
    )
    session.commit()
    return environment


def _shop(session: Session) -> uuid.UUID:
    """Give the id of the repository `shop`.

    Parameters
    ----------
    session
        Database session.

    Returns
    -------
    uuid.UUID
        The id.
    """
    return session.scalars(select(Repository.id)).one()


def _work(day: date, worker: str | None = "w1", **values: object) -> UsageWork:
    """Make a row of `usage_work`.

    Parameters
    ----------
    day
        Its day.
    worker
        Its worker.
    **values
        Other columns.

    Returns
    -------
    UsageWork
        The row, a task's with one second by default.
    """
    given = {"kind": "task", "worker_seconds": 1.0, "failed_worker_seconds": 0.0, **values}
    return UsageWork(id=uuid.uuid4(), day=day, worker_id=worker, **given)


def _write(catalog: CatalogService, principal: PrincipalRef) -> None:
    """Replace the table's rows.

    Parameters
    ----------
    catalog
        The catalog.
    principal
        The acting principal.
    """
    catalog.write_batches(
        principal, _REF, mode=WriteMode.REPLACE, schema=_ROWS.schema, batches=_ROWS.to_batches()
    )


def _stored(session: Session, day: date) -> dict[str, UsageStorage]:
    """Read the storage rows of a day.

    Parameters
    ----------
    session
        Database session.
    day
        The day.

    Returns
    -------
    dict
        The rows by kind.
    """
    rows = session.scalars(select(UsageStorage).where(UsageStorage.day == day))
    return {row.kind: row for row in rows}


def test_a_closed_day_becomes_one_row_per_thing(session: Session, dev: Environment) -> None:
    """Workers' rows add up, unknown figures stay unknown, open days are left alone."""
    closed, open_day = _TODAY - timedelta(days=3), _TODAY - timedelta(days=2)
    task = {"environment_id": dev.id, "repository_id": _shop(session), "name": "silver.eu.orders"}
    session.add_all(
        [
            _work(closed, "w1", **task, cpu_seconds=2.0, bytes_read=5),
            _work(closed, "w2", **task, cpu_seconds=3.0, bytes_read=2**40),
            _work(closed, "w1", kind="interactive", environment_id=dev.id, worker_seconds=9.0),
            _work(open_day, "w1", **task),
            _work(open_day, "w2", **task),
        ]
    )
    session.commit()

    for _ in range(2):
        sweep_usage(session)
        rows = session.scalars(select(UsageWork).where(UsageWork.day == closed)).all()
        folded = {row.kind: row for row in rows}
        assert (len(rows), {row.worker_id for row in rows}) == (2, {None})
        asset = folded["task"]
        assert (asset.worker_seconds, asset.cpu_seconds, asset.bytes_read) == (2, 5, 2**40 + 5)
        assert (asset.repository_id, asset.name) == (_shop(session), "silver.eu.orders")
        assert asset.memory_gib_seconds is None
        assert folded["interactive"].cpu_seconds is None
    assert len(session.scalars(select(UsageWork).where(UsageWork.day == open_day)).all()) == 2


def test_the_largest_figures_of_two_workers_can_be_folded(session: Session) -> None:
    """Their sum stops at the limit, and the removal of old days goes on."""
    closed = _TODAY - timedelta(days=3)
    session.add_all([_work(closed, w, bytes_read=2**63 - 1) for w in ("w1", "w2")])
    session.add(_work(date(2020, 1, 1)))
    session.commit()
    sweep_usage(session)
    row = session.scalars(select(UsageWork)).one()
    assert (row.day, row.worker_seconds, row.bytes_read) == (closed, 2, LARGEST)


def test_two_sweeps_that_overlap_fold_a_day_once(session: Session) -> None:
    """The second finds other rows than it added up, and leaves the day alone."""
    day = _TODAY - timedelta(days=3)
    session.add_all([_work(day, "w1"), _work(day, "w2")])
    session.commit()
    with mock.patch.object(upkeep, "rowcount", return_value=1):
        assert upkeep._fold_oldest_day(session, _TODAY) is False
    assert len(session.scalars(select(UsageWork)).all()) == 2


@pytest.mark.parametrize("busy", [True, False])
def test_a_sweep_gives_way_to_a_removal(session: Session, dev: Environment, busy: bool) -> None:
    """While the environment is locked nothing is folded or recorded; once it went, no name is.

    Parameters
    ----------
    session
        Database session.
    dev
        The environment.
    busy
        Whether the removal still runs, or is over.
    """
    closed = _TODAY - timedelta(days=3)
    session.add(_work(closed, environment_id=dev.id))
    session.commit()
    held = (set(), {dev.id}) if busy else ({dev.id}, set())
    with mock.patch.object(upkeep, "hold_parents", return_value=held):
        assert upkeep._fold_oldest_day(session, _TODAY) is not busy
        assert record_storage(session, closed) is not busy
    assert session.scalars(select(UsageWork.worker_id)).all() == (["w1"] if busy else [None])
    assert not session.scalars(select(UsageStorage)).all()


def test_the_day_before_is_recorded_once_with_what_was_written_since(
    session: Session, catalog: CatalogService, principal: PrincipalRef, dev: Environment
) -> None:
    """Live, history and written bytes per table, with its project; the next day only adds."""
    _write(catalog, principal)
    table = session.scalars(select(Table)).one()
    first, second = _TODAY - timedelta(days=1), _TODAY
    sweep_usage(session)
    row = _stored(session, first)["table_storage"]
    assert (row.repository_id, row.name) == (_shop(session), "silver.eu.orders")
    assert (row.live_bytes, row.history_bytes) == (table.size_bytes, 0)
    assert row.bytes_written == table.bytes_written_total == table.size_bytes
    assert _stored(session, first)["code_storage"].live_bytes == 70

    _write(catalog, principal)
    sweep_usage(session)
    assert _stored(session, first)["table_storage"].history_bytes == 0

    session.refresh(table)
    assert record_storage(session, second)
    row = _stored(session, second)["table_storage"]
    assert row.history_bytes == table.history_bytes and table.history_bytes
    assert row.bytes_written == (table.bytes_written_total or 0) - (table.size_bytes or 0)


def test_a_dropped_table_is_recorded_until_its_files_go(
    session: Session, catalog: CatalogService, principal: PrincipalRef, dev: Environment
) -> None:
    """It keeps its name and sizes, and nothing counts as written twice; a day later too."""
    _write(catalog, principal)
    size = session.scalars(select(Table)).one().size_bytes
    record_storage(session, _TODAY - timedelta(days=1))
    catalog.drop_table(principal, _REF)
    record_storage(session, _TODAY)
    rows = _stored(session, _TODAY)
    row = rows["dropped_table_storage"]
    assert "table_storage" not in rows
    assert (row.name, row.live_bytes, row.bytes_written) == ("silver.eu.orders", size, 0)


def test_artifacts_are_recorded_as_one_sum(session: Session, dev: Environment) -> None:
    """An environment's artifacts are one row without a name."""
    namespace = session.scalars(select(Namespace)).first()
    assert namespace is not None
    artifact = Table(
        id=uuid.uuid4(), namespace_id=namespace.id, name="model", table_type=TableType.ARTIFACT
    )
    session.add(artifact)
    session.flush()
    for size in (30, 12):
        session.add(
            ArtifactBlob(
                artifact_id=artifact.id,
                sha256=f"{size:064x}",
                size_bytes=size,
                created_at=datetime.now(UTC),
            )
        )
    session.commit()
    record_storage(session, _TODAY)
    row = _stored(session, _TODAY)["artifact_storage"]
    assert (row.live_bytes, row.name) == (42, None)


def test_a_second_sweep_of_the_same_moment_changes_nothing(
    session: Session, dev: Environment
) -> None:
    """Both saw no record; the later one meets the first one's rows and gives way."""
    record_storage(session, _TODAY)
    before = {row.id for row in session.scalars(select(UsageStorage))}
    with mock.patch.object(session, "scalar", return_value=False):
        assert record_storage(session, _TODAY) is False
    assert {row.id for row in session.scalars(select(UsageStorage))} == before


@pytest.mark.parametrize(
    ("today", "oldest"),
    [
        (date(2026, 12, 28), date(2025, 11, 1)),
        (date(2027, 1, 1), date(2025, 12, 1)),
        (date(2027, 2, 28), date(2026, 1, 1)),
    ],
)
def test_thirteen_whole_months_are_kept(today: date, oldest: date) -> None:
    """The running month comes on top.

    Parameters
    ----------
    today
        The day.
    oldest
        The first day that is kept.
    """
    assert oldest_kept_day(today) == oldest


def test_older_days_are_removed_in_batches(
    session: Session, dev: Environment, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Everything before the oldest kept day goes from both tables, however much there is."""
    monkeypatch.setattr(upkeep, "REMOVE_BATCH", 2)
    oldest = oldest_kept_day(_TODAY)
    for days in range(-5, 1):
        day = oldest + timedelta(days=days)
        session.add(_work(day, None))
        session.add(
            UsageStorage(id=uuid.uuid4(), day=day, kind="code_storage", environment_id=dev.id)
        )
    session.commit()
    sweep_usage(session)
    assert session.scalars(select(UsageWork.day)).all() == [oldest]
    assert min(session.scalars(select(UsageStorage.day))) == oldest


@pytest.mark.parametrize("failing", ["_remove_batch", "record_storage", "_fold_oldest_day"])
def test_a_step_that_fails_never_keeps_the_others_from_running(
    session: Session, dev: Environment, caplog: pytest.LogCaptureFixture, failing: str
) -> None:
    """Each says so with its own line; what the other steps do is done.

    Parameters
    ----------
    session
        Database session.
    dev
        The environment.
    caplog
        Holds the log lines.
    failing
        The step that fails.
    """
    closed = _TODAY - timedelta(days=3)
    session.add_all([_work(date(2020, 1, 1), None), _work(closed)])
    session.commit()
    with mock.patch.object(upkeep, failing, side_effect=RuntimeError("own")):
        sweep_usage(session)
    left = {(row.day, row.worker_id) for row in session.scalars(select(UsageWork))}
    done = {
        "_remove_batch": (date(2020, 1, 1), None) not in left,
        "record_storage": bool(session.scalars(select(UsageStorage)).all()),
        "_fold_oldest_day": (closed, "w1") not in left,
    }
    assert done == {step: step != failing for step in done}
    events = [record.event for record in caplog.records if hasattr(record, "event")]
    assert events == ["sweep_failed"] * (2 if failing == "_remove_batch" else 1)


def test_the_longest_name_of_the_catalog_fits_the_records() -> None:
    """A table at the end of the longest path; the migration made the columns this wide."""
    longest = Namespace.path.type.length + len(".") + Table.name.type.length
    for model in (UsageWork, UsageStorage):
        assert model.name.type.length == longest
    assert TaskRun.asset.type.length <= longest
    assert QueryRun.target_name.type.length <= longest


def test_a_sweep_that_is_stopped_starts_nothing(session: Session, dev: Environment) -> None:
    """At shutdown the next worker goes on from the same rows."""
    session.add(_work(_TODAY - timedelta(days=9)))
    session.commit()
    sweep_usage(session, should_stop=lambda: True)
    sweep_usage(session, max_seconds=0.0)
    assert session.scalars(select(UsageWork.worker_id)).all() == ["w1"]
    assert not session.scalars(select(UsageStorage)).all()


def test_a_deleted_repository_leaves_the_time_without_names(
    session: Session, principal: PrincipalRef, dev: Environment
) -> None:
    """The total of past months stays; the project and its assets are named no more."""
    session.add(
        _work(_TODAY, environment_id=dev.id, repository_id=_shop(session), name="silver.eu.orders")
    )
    record_storage(session, _TODAY)
    session.query(EnvironmentDeployment).delete()
    session.commit()
    RepositoryService(session, AllowAllAuthorization()).delete(principal, "shop")
    work = session.scalars(select(UsageWork)).one()
    assert (work.worker_seconds, work.environment_id) == (1, dev.id)
    assert (work.repository_id, work.name) == (None, None)
    assert {row.repository_id for row in session.scalars(select(UsageStorage))} == {None}


def test_a_removed_environment_leaves_the_time_without_names(
    session: Session, catalog: CatalogService, principal: PrincipalRef, dev: Environment
) -> None:
    """Its work stays as a total, its storage goes with it."""
    session.add(
        _work(_TODAY, environment_id=dev.id, repository_id=_shop(session), name="silver.eu.orders")
    )
    record_storage(session, _TODAY)
    session.query(EnvironmentDeployment).delete()
    session.commit()
    catalog.drop_table(principal, _REF, purge=True)
    catalog.delete_environment(principal, "dev")
    sweep_table_locations(
        session,
        StorageResolver(session),
        now=datetime.now(UTC) + timedelta(days=400),
        grace_hours=1,
    )
    assert not session.scalars(select(Environment)).all()
    session.expire_all()
    work = session.scalars(select(UsageWork)).one()
    assert (work.worker_seconds, work.environment_id) == (1, None)
    assert (work.repository_id, work.name) == (None, None)
    assert not session.scalars(select(UsageStorage)).all()
