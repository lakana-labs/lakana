"""An instance with work of every kind, and what its metrics must say of it.

The unit test reads it from SQLite, the integration test from Postgres, and the server's test looks
for its names in the answer of `/metrics`: every text a person could have chosen holds `NAME`.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from lakana_core.db import db_now
from lakana_core.models import (
    DeployKind,
    DeployRun,
    DeployStatus,
    Environment,
    JobVersion,
    QueryOrigin,
    QueryRun,
    QueryRunStatus,
    Repository,
    RepositoryKind,
    Run,
    RunKind,
    RunStatus,
    SchedulerLease,
    TaskRun,
    TaskStatus,
    Worker,
    WriteMode,
)
from lakana_core.runs.metrics import Facts, Spread, Work

NAME = "zebra"
"""Part of every name in this instance."""


def _query(
    session: Session, environment_id: uuid.UUID, status: QueryRunStatus, **fields: object
) -> None:
    """Add a query.

    Parameters
    ----------
    session
        Database session.
    environment_id
        Its environment.
    status
        Its status.
    **fields
        Further column values.
    """
    session.add(
        QueryRun(
            id=uuid.uuid4(),
            environment_id=environment_id,
            origin=QueryOrigin.WRITTEN,
            sql_text=f"SELECT {NAME}",
            status=status,
            **fields,
        )
    )


def _workers(session: Session, now: datetime) -> None:
    """Add two alive workers, a lost one, and one that a restart on its host replaced.

    Parameters
    ----------
    session
        Database session.
    now
        The database's time.
    """
    for name, host, takes, started, silent, used, limit in (
        ("a", "one", "all", 500, 1, 25, 100),
        ("b", "two", "interactive", 100, 1, 75, 100),
        ("c", "three", "pipeline", 900, 300, 99, 100),
        ("d", "two", "all", 900, 300, 99, 100),
    ):
        session.add(
            Worker(
                id=f"{NAME}-{name}",
                host=f"{NAME}-{host}",
                version="1",
                started_at=now - timedelta(seconds=started),
                heartbeat_at=now - timedelta(seconds=silent),
                takes=takes,
                memory_used_bytes=used,
                memory_limit_bytes=limit,
                memory_measured_at=now,
            )
        )
    # A migrated database has the row already.
    session.merge(
        SchedulerLease(id=1, holder=f"{NAME}-a", heartbeat_at=now - timedelta(seconds=30))
    )


def fill(session: Session) -> datetime:
    """Fill an empty database.

    Parameters
    ----------
    session
        Database session; committed.

    Returns
    -------
    datetime
        The database's time that every other time was counted from.
    """
    now = db_now(session)
    # On the grid of the metrics' times, so that the ages below come out as they are written.
    now = now.replace(second=now.second // 10 * 10, microsecond=0)

    def ago(seconds: float) -> datetime:
        """Name a time before now.

        Parameters
        ----------
        seconds
            How long before.

        Returns
        -------
        datetime
            The time.
        """
        return now - timedelta(seconds=seconds)

    environment = Environment(
        id=uuid.uuid4(),
        name=f"{NAME}-dev",
        storage_root=f"file:///{NAME}",
        storage_options={},
        is_protected=False,
        properties={},
    )
    repository = Repository(
        id=uuid.uuid4(), name=f"{NAME}-repo", kind=RepositoryKind.LOCAL, url=f"/{NAME}"
    )
    other = Repository(
        id=uuid.uuid4(), name=f"{NAME}-other", kind=RepositoryKind.LOCAL, url=f"/{NAME}2"
    )
    session.add_all((environment, repository, other))
    session.flush()
    version = JobVersion(
        id=uuid.uuid4(),
        repository_id=repository.id,
        environment_id=environment.id,
        commit_sha="a" * 40,
        manifest_json={},
        code_uri=f"file:///{NAME}",
        code_sha256="0" * 64,
    )
    session.add(version)
    session.flush()

    def run(status: RunStatus, of: Repository = repository, **fields: object) -> Run:
        """Add a run.

        Parameters
        ----------
        status
            Its status.
        of
            Its repository: only one run of each may be live.
        **fields
            Further column values.

        Returns
        -------
        Run
            The run.
        """
        row = Run(
            id=uuid.uuid4(),
            environment_id=environment.id,
            repository_id=of.id,
            job_version_id=version.id,
            kind=RunKind.FULL,
            job=f"{NAME}-job",
            status=status,
            **fields,
        )
        session.add(row)
        return row

    run(RunStatus.SUCCEEDED, started_at=ago(100), finished_at=ago(80))
    run(RunStatus.FAILED, started_at=ago(9000), finished_at=ago(90))
    run(RunStatus.CANCELLED, finished_at=ago(100))
    run(RunStatus.FAILED, started_at=ago(700), finished_at=ago(601))  # before the window
    live = run(RunStatus.RUNNING, started_at=ago(50))
    stopped = run(RunStatus.RUNNING, of=other, started_at=ago(500), cancel_requested=True)
    session.flush()

    tasks = [
        TaskRun(
            id=uuid.uuid4(),
            run_id=of.id,
            asset=f"{NAME}.{number}",
            status=status,
            max_attempts=1,
            timeout_seconds=60,
            retry_delay_seconds=1,
            ready_at=ago(since),
        )
        for number, (of, status, since) in enumerate(
            (
                (live, TaskStatus.READY, 40),
                (live, TaskStatus.RUNNING, 50),
                (live, TaskStatus.PENDING, 900),  # waits for another task, not for a worker
                (stopped, TaskStatus.READY, 500),  # no worker may take it any more
            )
        )
    ]
    session.add_all(tasks)
    session.flush()

    queued, running = QueryRunStatus.QUEUED, QueryRunStatus.RUNNING
    of_a_task = tasks[1].id
    _query(session, environment.id, queued, created_at=ago(20))
    _query(session, environment.id, queued, created_at=ago(10))
    _query(session, environment.id, queued, created_at=ago(70), task_run_id=of_a_task)
    _query(session, environment.id, running, created_at=ago(9), started_at=ago(8))
    _query(session, environment.id, running, created_at=ago(9), task_run_id=of_a_task)
    _query(session, environment.id, running, created_at=ago(9), write_mode=WriteMode.MAINTAIN)
    for status, created, started, finished, cause in (
        (QueryRunStatus.SUCCEEDED, 60, 59.95, 59.9, None),
        (QueryRunStatus.SUCCEEDED, 60, 57, 50, None),
        (QueryRunStatus.FAILED, 540, 541, 141, "timeout"),  # started before it was asked for
        (QueryRunStatus.FAILED, 60, 40, 39, f"{NAME}_cause"),
        (QueryRunStatus.CANCELLED, 60, None, 30, "cancelled"),
        (QueryRunStatus.FAILED, 700, 700, 601, "timeout"),  # before the window
    ):
        _query(
            session,
            environment.id,
            status,
            created_at=ago(created),
            started_at=None if started is None else ago(started),
            finished_at=ago(finished),
            error_cause=cause,
            error_message=NAME,
        )
    _query(
        session,
        environment.id,
        QueryRunStatus.SUCCEEDED,
        created_at=ago(60),
        started_at=ago(50),
        finished_at=ago(40),
        task_run_id=of_a_task,
    )
    for deploy_status, since in ((DeployStatus.QUEUED, 100), (DeployStatus.RUNNING, 200)):
        session.add(
            DeployRun(
                id=uuid.uuid4(),
                environment_id=environment.id,
                repository_id=repository.id,
                kind=DeployKind.DEPLOY,
                requested_ref=NAME,
                status=deploy_status,
                created_at=ago(since),
            )
        )
    _workers(session, now)
    session.commit()
    return now


FACTS = Facts(
    work={
        "interactive": Work(queued=2, running=1, oldest_wait_seconds=20.0, slots=2),
        "pipeline": Work(queued=3, running=3, oldest_wait_seconds=100.0, slots=1),
    },
    workers_alive=2,
    workers_lost=1,
    memory_highest_ratio=0.75,
    scheduler_silence_seconds=30.0,
    runs={"succeeded": 1, "failed": 1, "cancelled": 1},
    run_seconds=Spread(
        (10.0, 30.0, 60.0, 300.0, 600.0, 1800.0, 3600.0, 7200.0, 14400.0),
        (0, 1, 1, 1, 1, 1, 1, 1, 2, 2),
    ),
    queries={"succeeded": 2, "failed": 2, "cancelled": 1},
    query_failures={
        "not_found": 0,
        "permission_denied": 0,
        "result_too_large": 0,
        "out_of_memory": 0,
        "invalid_query": 0,
        "timeout": 1,
        "internal": 0,
        "worker_lost": 0,
        "unknown": 1,
    },
    query_seconds=Spread(
        (0.1, 0.5, 1.0, 5.0, 10.0, 30.0, 60.0, 300.0, 600.0), (1, 1, 2, 2, 3, 3, 3, 3, 4, 4)
    ),
    query_wait_seconds=Spread(
        (0.1, 0.5, 1.0, 5.0, 10.0, 30.0, 60.0, 300.0, 600.0), (2, 2, 2, 3, 3, 4, 4, 4, 4, 4)
    ),
)
"""What the metrics are read as at the very moment `fill` answers; ages grow afterwards."""
