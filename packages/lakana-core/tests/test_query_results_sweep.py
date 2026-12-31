"""Stored results of queries people ran are deleted after their kept period."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from core_test_helpers import _prepared_catalog, python_task_run
from sqlalchemy import event
from sqlalchemy.orm import Session

from lakana_core.auth import AllowAllAuthorization
from lakana_core.catalog.query_results_sweep import sweep_query_results
from lakana_core.models import (
    Environment,
    Principal,
    PrincipalType,
    QueryOrigin,
    QueryRun,
    QueryRunStatus,
    TaskStatus,
    WriteMode,
)
from lakana_core.storage.fsspec_storage import FsspecStorage
from lakana_core.storage.resolver import StorageResolver

_NOW = datetime(2026, 12, 29, 12, 0, tzinfo=UTC)


@pytest.fixture
def owner(session: Session, tmp_path: Path) -> uuid.UUID:
    """Create `dev` on local storage and a person.

    Parameters
    ----------
    session
        Database session.
    tmp_path
        The storage root.

    Returns
    -------
    uuid.UUID
        The person's id.
    """
    _prepared_catalog(session, tmp_path, AllowAllAuthorization())
    principal = Principal(id=uuid.uuid4(), type=PrincipalType.USER, name="ada")
    session.add(principal)
    session.commit()
    return principal.id


def _result(
    session: Session, owner: uuid.UUID, *, days: float = 31, env: str = "dev", **fields: object
) -> QueryRun:
    """Store the result of a query that ended `days` before `_NOW`.

    Parameters
    ----------
    session
        Database session; commits.
    owner
        Who ran it.
    days
        How long ago it ended.
    env
        Its environment.
    **fields
        Columns of the run other than those of a plain succeeded read.

    Returns
    -------
    QueryRun
        The run.
    """
    run_id = uuid.uuid4()
    location = f"_artifacts/queries/{run_id}/result.arrow"
    values: dict[str, Any] = {
        "status": QueryRunStatus.SUCCEEDED,
        "origin": QueryOrigin.WRITTEN,
        "result_location": location,
        "result_rows": 3,
        **fields,
    }
    run = QueryRun(
        id=run_id,
        environment_id=session.query(Environment).filter_by(name=env).one().id,
        principal_id=owner,
        sql_text="SELECT 1",
        finished_at=_NOW - timedelta(days=days),
        **values,
    )
    StorageResolver(session).for_environment(env).storage.write(location, b"rows")
    session.add(run)
    session.commit()
    return run


def _kept(session: Session, run: QueryRun, env: str = "dev") -> bool:
    session.refresh(run)
    store = StorageResolver(session).for_environment(env).storage
    path = f"_artifacts/queries/{run.id}/result.arrow"
    stored = path in store.list(f"_artifacts/queries/{run.id}")
    assert stored == (run.result_location is not None)
    return stored


def _sweep(session: Session, **options: object) -> int:
    values: dict[str, Any] = {"now": _NOW, "keep_days": 30, **options}
    return sweep_query_results(session, StorageResolver(session), **values)


def test_an_old_result_goes_and_its_query_stays(session: Session, owner: uuid.UUID) -> None:
    old = _result(session, owner)
    recent = _result(session, owner, days=29.9)

    assert _sweep(session) == 1

    assert (_kept(session, old), _kept(session, recent)) == (False, True)
    assert (old.status, old.result_rows) == (QueryRunStatus.SUCCEEDED, 3)
    assert _sweep(session) == 0


def test_forever_deletes_nothing(session: Session, owner: uuid.UUID) -> None:
    old = _result(session, owner, days=4_000)
    assert _sweep(session, keep_days=None) == 0
    assert _kept(session, old)


@pytest.mark.parametrize("origin", [QueryOrigin.PREVIEW, QueryOrigin.CHECK])
def test_previews_and_the_rows_of_checks_go_too(
    session: Session, owner: uuid.UUID, origin: QueryOrigin
) -> None:
    run = _result(session, owner, origin=origin)
    assert _sweep(session) == 1
    assert not _kept(session, run)


def test_nothing_of_a_pipeline_or_a_write_is_touched(session: Session, owner: uuid.UUID) -> None:
    """Also runs from before `origin` was recorded, which say `written` whatever they were."""
    task = python_task_run(session, owner, status=TaskStatus.SUCCEEDED)
    runs = [
        _result(session, owner, origin=QueryOrigin.TASK),
        _result(session, owner, task_run_id=task.id),
        _result(session, owner, origin=QueryOrigin.CHECK, task_run_id=task.id),
        _result(session, owner, task_token_id=uuid.uuid4()),
        _result(session, owner, batch_rows=1_000),
        _result(session, owner, write_mode=WriteMode.APPEND),
        _result(session, owner, status=QueryRunStatus.RUNNING),
    ]

    assert _sweep(session) == 0

    assert all(_kept(session, run) for run in runs)


def test_a_location_outside_the_stored_results_is_never_deleted(
    session: Session, owner: uuid.UUID
) -> None:
    run = _result(session, owner, result_location="tables/orders/data.parquet")
    StorageResolver(session).for_environment("dev").storage.write("tables/orders/data.parquet", b"")
    assert _sweep(session) == 0
    session.refresh(run)
    assert run.result_location == "tables/orders/data.parquet"


def test_a_result_whose_file_is_already_gone_is_recorded_as_gone(
    session: Session, owner: uuid.UUID
) -> None:
    """A pass that was killed between the file and the row leaves this."""
    run = _result(session, owner)
    assert run.result_location is not None
    StorageResolver(session).for_environment("dev").storage.delete(run.result_location)
    assert _sweep(session) == 1
    session.refresh(run)
    assert run.result_location is None


def test_the_directory_of_a_deleted_result_goes_when_it_is_empty(
    session: Session, owner: uuid.UUID, tmp_path: Path
) -> None:
    """Also after a pass that ended before it; never one that holds something else."""
    plain, shared, half_done = (_result(session, owner) for _ in range(3))
    storage = StorageResolver(session).for_environment("dev").storage
    storage.write(f"_artifacts/queries/{shared.id}/notes.txt", b"mine")
    assert half_done.result_location is not None
    storage.delete(half_done.result_location)
    (queries,) = tmp_path.rglob("_artifacts/queries")
    assert (queries / str(plain.id)).is_dir()

    assert _sweep(session) == 3

    assert [entry.name for entry in queries.iterdir()] == [str(shared.id)]
    assert storage.read(f"_artifacts/queries/{shared.id}/notes.txt") == b"mine"


def test_an_empty_directory_behind_a_link_stays(tmp_path: Path) -> None:
    """Removing it would reach outside the storage root."""
    outside = tmp_path / "outside"
    (outside / "empty").mkdir(parents=True)
    root = tmp_path / "root"
    root.mkdir()
    (root / "link").symlink_to(outside)
    storage = FsspecStorage(f"file://{root}", {})
    storage.remove_empty_directory("link/empty")
    storage.remove_empty_directory("link")
    assert (outside / "empty").is_dir()
    assert (root / "link").is_symlink()


def _second_environment(session: Session, root: Path) -> None:
    session.add(
        Environment(
            id=uuid.uuid4(),
            name="other",
            storage_root=f"file://{root}",
        )
    )
    session.commit()


def _failing_deletes(
    monkeypatch: pytest.MonkeyPatch, runs: list[QueryRun], *, down: bool = False
) -> list[str]:
    """Let the results of some runs be undeletable.

    Parameters
    ----------
    monkeypatch
        The fixture.
    runs
        The runs.
    down
        Whether nothing under them can be listed either, as when the storage is down.

    Returns
    -------
    list of str
        Fills with the paths that were tried.
    """
    names = {run.result_location for run in runs}
    tried: list[str] = []
    delete, children = FsspecStorage.delete, FsspecStorage.list_children

    def fails(self: FsspecStorage, path: str) -> None:
        if path in names:
            tried.append(path)
            raise PermissionError("not yours")
        delete(self, path)

    def listed(self: FsspecStorage, prefix: str) -> Iterator[tuple[str, bool]]:
        if down:
            raise OSError("unreachable")
        return children(self, prefix)

    monkeypatch.setattr(FsspecStorage, "delete", fails)
    monkeypatch.setattr(FsspecStorage, "list_children", listed)
    return tried


def test_results_that_cannot_be_deleted_do_not_hold_up_the_others(
    session: Session,
    owner: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The pass goes on past them, says so once, and a later one tries them again."""
    stuck = [_result(session, owner, days=90) for _ in range(5)]
    fine = [_result(session, owner) for _ in range(5)]
    with monkeypatch.context() as patched:
        tried = _failing_deletes(patched, stuck)
        assert _sweep(session) == 5
        assert len(tried) == 5
        assert not any(_kept(session, run) for run in fine)
        assert len(caplog.records) == 1
        assert caplog.messages[0].startswith("5 expired query results could not be deleted")
        assert _sweep(session, rotation=1) == 0
        assert len(tried) == 10
    assert _sweep(session) == 5


def test_a_pass_that_is_cut_short_starts_elsewhere_the_next_time(
    session: Session, owner: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Otherwise the time would always go into the same results that cannot be deleted."""
    runs = [_result(session, owner) for _ in range(12)]
    tried = _failing_deletes(monkeypatch, runs)
    for rotation in range(12):
        clock = iter([0.0, 1.0, 11.0])
        _sweep(session, rotation=rotation, max_seconds=10, monotonic=lambda c=clock: next(c))
    assert len(tried) == 12
    assert len(set(tried)) > 4


def test_an_environment_whose_storage_is_down_is_left_for_the_next_pass(
    session: Session, owner: uuid.UUID, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After three failures, and the other environments get their turn."""
    _second_environment(session, tmp_path / "other")
    broken = [_result(session, owner) for _ in range(5)]
    fine = _result(session, owner, env="other")
    with monkeypatch.context() as patched:
        tried = _failing_deletes(patched, broken, down=True)
        for rotation in (0, 1):  # whichever of the two environments comes first
            tried.clear()
            _sweep(session, rotation=rotation)
            assert len(tried) == 3
    assert not _kept(session, fine, "other")
    assert all(_kept(session, run) for run in broken)
    assert _sweep(session) == 5


def test_a_result_is_not_taken_for_deleted_while_its_storage_is_away(
    session: Session, owner: uuid.UUID, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A storage root that is not mounted looks as if every file were gone."""
    runs = [_result(session, owner) for _ in range(2)]
    (stored,) = tmp_path.rglob("_artifacts")
    away = stored.rename(tmp_path / "away")
    assert _sweep(session) == 0
    assert caplog.messages[0].startswith("2 expired query results could not be deleted")
    away.rename(stored)
    assert all(_kept(session, run) for run in runs)
    assert _sweep(session) == 2


def test_a_deleted_environment_keeps_its_results(session: Session, owner: uuid.UUID) -> None:
    """It can be restored; its files must not be reported gone while they are there."""
    run = _result(session, owner)
    environment = session.query(Environment).filter_by(name="dev").one()
    environment.deleted_at = _NOW
    session.commit()
    assert _sweep(session) == 0
    session.refresh(run)
    assert run.result_location is not None


def test_a_pass_ends_at_its_time_limit_and_at_shutdown(session: Session, owner: uuid.UUID) -> None:
    for _ in range(3):
        _result(session, owner)
    clock = iter([0.0, 1.0, 11.0])
    assert _sweep(session, max_seconds=10, monotonic=lambda: next(clock)) == 1
    assert _sweep(session, should_stop=lambda: True) == 0
    assert _sweep(session) == 2


def test_a_pass_that_is_over_does_not_look_at_the_other_environments(
    session: Session, owner: uuid.UUID, tmp_path: Path
) -> None:
    _second_environment(session, tmp_path / "other")
    _result(session, owner)
    _result(session, owner, env="other")
    asked: list[object] = []

    def record(
        connection: object,
        cursor: object,
        statement: str,
        parameters: tuple[object, ...],
        *_: object,
    ) -> None:
        if "FROM query_runs" in statement:
            asked.append(parameters[0])

    engine = session.get_bind()
    event.listen(engine, "before_cursor_execute", record)
    try:
        assert _sweep(session, should_stop=lambda: True) == 0
    finally:
        event.remove(engine, "before_cursor_execute", record)

    assert len(set(asked)) == 1
