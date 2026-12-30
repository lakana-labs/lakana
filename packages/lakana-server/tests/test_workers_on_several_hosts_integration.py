"""Workers on several machines against one Postgres and one object store.

Every worker is a real process that believes it runs on a machine of its own (`Host`): another
host name, and a home, cache, attempt, temporary and scratch directory no other worker sees.
What they share is the database and the object store. `test_lost_worker_processes_integration.py`
kills workers of one machine; here is what several machines add: the tasks of one run spread over
them, a task goes on where nothing of its first attempt is left on the disk, and one machine that
cannot reach the storage.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from pathlib import Path
from typing import cast

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from lakana_core.config import RunConfig
from lakana_core.grants.authorization import GrantAuthorization
from lakana_core.models import AttemptOutcome, QueryRun, QueryRunStatus, TaskAttempt, TaskRun
from lakana_worker.deploy import DeploySettings
from lakana_worker.poller import poll_once
from tests.integration_helpers import commit_files, unique_name
from tests.python_asset_helpers import QueryStack, query_stack, until
from tests.worker_processes import (
    INTERVAL,
    LEASE,
    RENEW,
    START_WITHIN,
    Host,
    WorkerProcess,
    worker_process,
)

pytestmark = pytest.mark.integration

ENDED_WITHIN = 45.0
"""The bound for a run to end after a worker was killed: the lease, the new leader's pause of six
seconds, the task again, and a margin for a loaded machine."""

ROLE_TAKEN = "event=scheduler_role_taken"
"""What a worker logs once each time it takes the scheduler role."""


@pytest.fixture(scope="module")
def stack(tmp_path_factory: pytest.TempPathFactory) -> Iterator[QueryStack]:
    """Start Postgres, SeaweedFS and a real HTTP server whose lease is `LEASE` seconds.

    Parameters
    ----------
    tmp_path_factory
        For the repo root.

    Yields
    ------
    QueryStack
        The stack.
    """
    run = RunConfig(
        lease_seconds=LEASE,
        renew_seconds=RENEW,
        scheduler_interval_seconds=INTERVAL,
        sweep_interval=0,
    )
    with query_stack(tmp_path_factory, lambda s: s.model_copy(update={"run": run})) as built:
        yield built


def _deployed(stack: QueryStack, environment: str, assets: dict[str, str], defaults: str) -> str:
    """Deploy SQL assets in this process: no worker process has a repository root.

    Parameters
    ----------
    stack
        The stack.
    environment
        The environment.
    assets
        The SQL by table of the namespace `silver`.
    defaults
        The YAML mapping of `defaults`.

    Returns
    -------
    str
        The repository's name.
    """
    repository = unique_name()
    path = stack.services.roots / repository
    files = {f"assets/silver/{name}.sql": f"{sql}\n" for name, sql in assets.items()}
    commit_files(path, {"lakana.yaml": f"defaults: {defaults}\n", **files})
    stack.admin.repositories.create(repository, "local", str(path))
    deploy = stack.admin.deploys.create(environment, repository)
    with Session(stack.db) as session:
        settings = DeploySettings(repo_roots=(str(stack.services.roots),))
        assert poll_once(session, GrantAuthorization(session), deploy=settings)
    stack.admin.deploys.wait(environment, deploy.id, timeout=30)
    return repository


def _attempts(stack: QueryStack, run_id: str) -> list[tuple[str, str, AttemptOutcome | None]]:
    """Read who tried what in a run, and how it ended.

    Parameters
    ----------
    stack
        The stack.
    run_id
        The run.

    Returns
    -------
    list of tuple
        The asset, the worker's id and the outcome, oldest first.
    """
    with Session(stack.db) as session:
        rows = session.execute(
            select(TaskRun.asset, TaskAttempt.worker, TaskAttempt.outcome)
            .join(TaskRun, TaskAttempt.task_run_id == TaskRun.id)
            .where(TaskRun.run_id == run_id)
            .order_by(TaskAttempt.started_at)
        )
        return [(asset, worker, outcome) for asset, worker, outcome in rows]


def _holding(stack: QueryStack, run_id: str) -> dict[str, str]:
    """Read which worker is writing which asset of a run right now.

    Parameters
    ----------
    stack
        The stack.
    run_id
        The run.

    Returns
    -------
    dict of str to str
        The asset by the worker's id.
    """
    with Session(stack.db) as session:
        rows = session.execute(
            select(QueryRun.worker_id, TaskRun.asset)
            .join(TaskRun, QueryRun.task_run_id == TaskRun.id)
            .where(TaskRun.run_id == run_id, QueryRun.status == QueryRunStatus.RUNNING)
        )
        return {str(worker): asset for worker, asset in rows}


def _roles_taken(workers: list[WorkerProcess]) -> int:
    """Count how often the scheduler role was taken, over the logs of all workers.

    Parameters
    ----------
    workers
        The workers.

    Returns
    -------
    int
        The number of log lines that say so.
    """
    return sum(w.log.read_text(errors="replace").count(ROLE_TAKEN) for w in workers)


def _task_error(stack: QueryStack, run_id: str) -> str | None:
    """Read why the one task of a run last failed.

    Parameters
    ----------
    stack
        The stack.
    run_id
        The run.

    Returns
    -------
    str or None
        The message, `None` before the first failure.
    """
    with Session(stack.db) as session:
        return session.scalar(select(TaskRun.error_message).where(TaskRun.run_id == run_id))


def test_three_machines_share_a_run_and_two_finish_the_work_of_the_one_that_dies(
    stack: QueryStack, tmp_path: Path
) -> None:
    environment = stack.environment()
    slow = "SELECT sum(hash(a.range + b.range)) AS n FROM range(30000) a, range(30000) b"
    asset = f"SELECT x.id FROM bronze.nums AS x, ({slow}) AS q WHERE q.n IS NOT NULL"
    assets = dict.fromkeys(("a", "b", "c"), asset)
    repository = _deployed(stack, environment, assets, "{retries: 1, retry_delay: 0}")
    with contextlib.ExitStack() as machines:
        workers = [
            machines.enter_context(worker_process(stack, tmp_path / name, host=Host(name)))
            for name in ("alpha", "bravo", "charlie")
        ]
        by_id = {worker.id: worker for worker in workers}
        assert {worker_id.split(":")[0] for worker_id in by_id} == {"alpha", "bravo", "charlie"}
        leader = until(
            lambda: stack.admin.scheduler.status().holder or "", set(by_id), START_WITHIN
        )
        run = stack.admin.runs.start(environment, repository)
        until(lambda: str(len(_holding(stack, run.id))), {"3"}, START_WITHIN)
        held = _holding(stack, run.id)
        assert set(held) == set(by_id)  # each machine does one of the three
        assert _roles_taken(workers) == 1
        by_id[leader].kill()

        others = set(by_id) - {leader}
        until(lambda: stack.admin.scheduler.status().holder or "", others, ENDED_WITHIN)
        ended = until(
            lambda: stack.admin.runs.get(environment, run.id).status,
            {"succeeded", "failed"},
            ENDED_WITHIN,
        )
        assert ended == "succeeded"
        assert _roles_taken(workers) == 2
        for name in assets:
            rows = stack.admin.sql(environment, f"SELECT id FROM silver.{name} ORDER BY id")
            assert rows.column("id").to_pylist() == [1, 2, 3]
    attempts = _attempts(stack, run.id)
    lost = held[leader]
    assert [a for a in attempts if a[1] == leader] == [(lost, leader, AttemptOutcome.LOST)]
    finished = [(name, worker) for name, worker, end in attempts if end is AttemptOutcome.SUCCEEDED]
    assert sorted(name for name, _ in finished) == ["silver.a", "silver.b", "silver.c"]
    assert {worker for _, worker in finished} == others
    assert len(attempts) == 4


def test_a_machine_that_cannot_reach_the_storage_says_so_and_another_does_its_work(
    stack: QueryStack, tmp_path: Path
) -> None:
    """It still takes work, for it cannot know: the reason and its log lead to the machine."""
    environment = stack.environment()
    assets = {"x": "SELECT id FROM bronze.nums"}
    repository = _deployed(stack, environment, assets, "{retries: 5, retry_delay: 1}")
    options = cast("dict[str, str]", stack.services.storage["options"])
    port = int(options["s3.endpoint"].rsplit(":", 1)[1])
    cut_off = Host("delta", {"AWS_MAX_ATTEMPTS": "1"}, closed_ports=(port,))
    with worker_process(stack, tmp_path / "delta", host=cut_off) as lonely:
        query = stack.admin.queries.submit(environment, "SELECT id FROM bronze.nums")
        until(lambda: query.status().status, {"FAILED"}, START_WITHIN)
        run = stack.admin.runs.start(environment, repository)
        until(lambda: str(len(_attempts(stack, run.id)) > 0), {"True"}, START_WITHIN)
        until(lambda: str(_task_error(stack, run.id) is not None), {"True"}, START_WITHIN)
        log = lonely.log.read_text()
    reason = f"could not reach the storage of environment '{environment}'"
    assert reason in (query.status().error_message or "")
    assert reason in (_task_error(stack, run.id) or "")
    assert f"the worker on host delta ran query run {query.id}" in log
    with worker_process(stack, tmp_path / "echo", host=Host("echo")) as good:
        ended = until(
            lambda: stack.admin.runs.get(environment, run.id).status,
            {"succeeded", "failed"},
            ENDED_WITHIN,
        )
    assert ended == "succeeded"
    *failed, last = _attempts(stack, run.id)
    assert {worker for _, worker, _ in failed} == {lonely.id}
    assert last == ("silver.x", good.id, AttemptOutcome.SUCCEEDED)
