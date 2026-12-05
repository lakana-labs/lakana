"""The parts of a task's read are removed once the task is over (#22)."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from core_test_helpers import _prepared_catalog, python_task_run
from sqlalchemy.orm import Session

from lakana_core.auth import AllowAllAuthorization
from lakana_core.batches import result_part_location
from lakana_core.catalog.result_parts_sweep import sweep_task_result_parts
from lakana_core.errors import NotFoundError
from lakana_core.models import (
    Environment,
    Principal,
    PrincipalType,
    QueryOrigin,
    QueryRun,
    QueryRunStatus,
    TaskRun,
    TaskStatus,
    TaskToken,
)
from lakana_core.storage.base import Storage
from lakana_core.storage.fsspec_storage import FsspecStorage
from lakana_core.storage.resolver import StorageResolver

_NOW = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)


@pytest.fixture
def owner(session: Session, tmp_path: Path) -> uuid.UUID:
    """Create `dev` on local storage and its run principal.

    Parameters
    ----------
    session
        Database session.
    tmp_path
        The storage root.

    Returns
    -------
    uuid.UUID
        The principal's id.
    """
    _prepared_catalog(session, tmp_path, AllowAllAuthorization())
    principal = Principal(id=uuid.uuid4(), type=PrincipalType.SERVICE_ACCOUNT, name="runner")
    session.add(principal)
    session.commit()
    return principal.id


def _storage(session: Session) -> Storage:
    return StorageResolver(session).for_environment("dev").storage


def _parts_run(
    session: Session,
    owner: uuid.UUID,
    task: TaskRun | None,
    *,
    claim: int = 1,
    parts: int = 3,
    status: QueryRunStatus = QueryRunStatus.SUCCEEDED,
    recorded: bool = True,
    run_id: uuid.UUID | None = None,
) -> QueryRun:
    """Store `parts` parts for a read submitted with a token bound to `task`'s claim `claim`.

    Parameters
    ----------
    session
        Database session; commits.
    owner
        The run principal.
    task
        The task run the token is bound to, or `None` for a run whose task run is gone.
    claim
        The claim the token was minted for.
    parts
        How many parts to store; 0 stores a whole result instead.
    status
        The run's status.
    recorded
        Whether the worker recorded `result_parts` (it does only once every part is stored).
    run_id
        The run's id; a new one when `None`.

    Returns
    -------
    QueryRun
        The run.
    """
    token = TaskToken(
        id=uuid.uuid4(),
        principal_id=owner,
        environment="dev",
        asset_scope=[],
        key_id=uuid.uuid4().hex[:16],
        secret_hash="0" * 64,
        expires_at=_NOW + timedelta(hours=1),
        task_run_id=None if task is None else task.id,
        claim=None if task is None else claim,
    )
    session.add(token)
    env = session.query(Environment).filter_by(name="dev").one()
    run = QueryRun(
        id=run_id or uuid.uuid4(),
        environment_id=env.id,
        principal_id=owner,
        sql_text="SELECT 1",
        status=status,
        origin=QueryOrigin.TASK,
        task_token_id=token.id,
        task_run_id=None if task is None else task.id,
    )
    storage = _storage(session)
    if parts:
        directory = f"_artifacts/queries/{run.id}"
        run.batch_rows = 1_000
        run.result_location = directory
        run.result_parts = parts if recorded else None
        for number in range(parts):
            storage.write(result_part_location(directory, number), b"part")
    else:
        whole = f"_artifacts/queries/{run.id}/result.arrow"
        run.result_location = whole
        storage.write(whole, b"whole")
    session.add(run)
    session.commit()
    return run


def _stored(session: Session, run: QueryRun) -> list[str]:
    return sorted(_storage(session).list(f"_artifacts/queries/{run.id}"))


@pytest.mark.parametrize(
    "status", [TaskStatus.SUCCEEDED, TaskStatus.FAILED, TaskStatus.CANCELLED, TaskStatus.READY]
)
def test_parts_of_a_finished_task_are_removed(
    session: Session, owner: uuid.UUID, status: TaskStatus
) -> None:
    """Over, or set back to wait for a retry: either way this attempt reads no more."""
    task = python_task_run(session, owner, status=status)
    run = _parts_run(session, owner, task)

    assert sweep_task_result_parts(session, StorageResolver(session)) == 1

    session.refresh(run)
    assert _stored(session, run) == []
    assert (run.result_location, run.result_parts) == (None, 3)
    assert sweep_task_result_parts(session, StorageResolver(session)) == 0


def test_parts_of_a_running_task_stay(session: Session, owner: uuid.UUID) -> None:
    task = python_task_run(session, owner, status=TaskStatus.RUNNING, claim=2)
    run = _parts_run(session, owner, task, claim=2)

    assert sweep_task_result_parts(session, StorageResolver(session)) == 0

    session.refresh(run)
    assert len(_stored(session, run)) == 3
    assert run.result_location == f"_artifacts/queries/{run.id}"


def test_parts_of_a_reclaimed_attempt_are_removed(session: Session, owner: uuid.UUID) -> None:
    """The task runs again under a later claim; the earlier attempt's parts go."""
    task = python_task_run(session, owner, status=TaskStatus.RUNNING, claim=2)
    earlier = _parts_run(session, owner, task, claim=1)
    current = _parts_run(session, owner, task, claim=2)

    assert sweep_task_result_parts(session, StorageResolver(session)) == 1

    assert _stored(session, earlier) == []
    assert len(_stored(session, current)) == 3


def test_parts_whose_task_or_token_is_gone_are_removed(session: Session, owner: uuid.UUID) -> None:
    task = python_task_run(session, owner, status=TaskStatus.RUNNING)
    tokenless = _parts_run(session, owner, task)
    session.query(TaskToken).filter_by(id=tokenless.task_token_id).delete()
    session.commit()
    taskless = _parts_run(session, owner, None)

    assert sweep_task_result_parts(session, StorageResolver(session)) == 2

    assert _stored(session, tokenless) == _stored(session, taskless) == []


def test_a_whole_result_is_never_touched(session: Session, owner: uuid.UUID) -> None:
    task = python_task_run(session, owner, status=TaskStatus.SUCCEEDED)
    whole = _parts_run(session, owner, task, parts=0)

    assert sweep_task_result_parts(session, StorageResolver(session)) == 0

    session.refresh(whole)
    assert whole.result_location == f"_artifacts/queries/{whole.id}/result.arrow"
    assert _stored(session, whole) == [whole.result_location]


def test_a_part_gone_between_listing_and_delete_does_not_stop_the_sweep(
    session: Session, owner: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = python_task_run(session, owner, status=TaskStatus.SUCCEEDED)
    run = _parts_run(session, owner, task)
    assert run.result_location is not None
    second = result_part_location(run.result_location, 1)
    real = FsspecStorage.delete

    def delete(self: FsspecStorage, path: str) -> None:
        real(self, path)
        if path == second:
            raise NotFoundError(path)  # as if the worker's own clean-up had come first

    monkeypatch.setattr(FsspecStorage, "delete", delete)

    assert sweep_task_result_parts(session, StorageResolver(session)) == 1

    session.refresh(run)
    assert run.result_location is None
    assert _stored(session, run) == []


def test_the_sweep_takes_at_most_its_limit_and_stops_when_asked(
    session: Session, owner: uuid.UUID
) -> None:
    task = python_task_run(session, owner, status=TaskStatus.SUCCEEDED)
    runs = [_parts_run(session, owner, task, parts=1) for _ in range(3)]
    resolver = StorageResolver(session)

    assert sweep_task_result_parts(session, resolver, should_stop=lambda: True) == 0
    assert sweep_task_result_parts(session, resolver, limit=2) == 2
    assert sweep_task_result_parts(session, resolver, limit=2) == 1
    assert all(_stored(session, run) == [] for run in runs)


def test_storage_that_fails_leaves_the_run_for_the_next_sweep(
    session: Session, owner: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = python_task_run(session, owner, status=TaskStatus.SUCCEEDED)
    run = _parts_run(session, owner, task)
    resolver = StorageResolver(session)
    real = resolver.for_environment

    def unreachable(name: str) -> object:
        raise OSError("the store is down")

    monkeypatch.setattr(resolver, "for_environment", unreachable)
    assert sweep_task_result_parts(session, resolver) == 0
    session.refresh(run)
    assert run.result_location is not None
    monkeypatch.setattr(resolver, "for_environment", real)
    assert sweep_task_result_parts(session, resolver) == 1


@pytest.mark.parametrize("status", [QueryRunStatus.FAILED, QueryRunStatus.CANCELLED])
def test_parts_of_a_read_that_never_finished_are_removed(
    session: Session, owner: uuid.UUID, status: QueryRunStatus
) -> None:
    """A worker killed mid-read: the directory is recorded, `result_parts` never was."""
    task = python_task_run(session, owner, status=TaskStatus.FAILED)
    run = _parts_run(session, owner, task, parts=2, status=status, recorded=False)
    assert len(_stored(session, run)) == 2

    assert sweep_task_result_parts(session, StorageResolver(session)) == 1

    session.refresh(run)
    assert _stored(session, run) == []
    assert (run.result_location, run.result_parts) == (None, None)


def test_a_read_still_running_is_left_alone(session: Session, owner: uuid.UUID) -> None:
    """Its worker may still be storing parts, even when the attempt is over."""
    task = python_task_run(session, owner, status=TaskStatus.FAILED)
    run = _parts_run(session, owner, task, status=QueryRunStatus.RUNNING, recorded=False)

    assert sweep_task_result_parts(session, StorageResolver(session)) == 0
    assert len(_stored(session, run)) == 3


def test_the_sweep_starts_where_its_rotation_says_and_wraps(
    session: Session, owner: uuid.UUID
) -> None:
    """Pass 1 starts between the second and the third id, takes the third, then wraps."""
    task = python_task_run(session, owner, status=TaskStatus.SUCCEEDED)
    ids = [uuid.UUID(int=1), uuid.UUID(int=2**127), uuid.UUID(int=2**127 + 2**126)]
    runs = [_parts_run(session, owner, task, parts=1, run_id=i) for i in ids]
    resolver = StorageResolver(session)

    assert sweep_task_result_parts(session, resolver, limit=1, rotation=1) == 1
    assert [bool(_stored(session, run)) for run in runs] == [True, True, False]
    assert sweep_task_result_parts(session, resolver, limit=5, rotation=1) == 2
    assert all(_stored(session, run) == [] for run in runs)


def test_the_sweep_lists_with_a_fresh_listing(
    session: Session, owner: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`list_objects` drops a cached listing first; `list` does not, so the sweep must not use it.

    On S3 a stale `list` would see an empty directory, clear the location and lose the parts.
    """
    task = python_task_run(session, owner, status=TaskStatus.SUCCEEDED)
    run = _parts_run(session, owner, task)

    def stale(self: FsspecStorage, prefix: str) -> Iterator[str]:
        return iter(())

    monkeypatch.setattr(FsspecStorage, "list", stale)

    assert sweep_task_result_parts(session, StorageResolver(session)) == 1

    monkeypatch.undo()
    assert _stored(session, run) == []
