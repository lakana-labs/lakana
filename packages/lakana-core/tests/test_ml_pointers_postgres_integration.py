"""Two sessions on a real PostgreSQL: a pointer deploy and a version delete wait for each other.

On SQLite the two only ever take turns (`test_ml_pointers.py`). Here the second session starts
while the first holds the model's artifact lock inside its commit, and must wait on that lock: a
delete arriving during a deploy that points at the version, and a deploy arriving during the
delete of the version it points at. Whichever commits second is refused, so no pointer dangles.
"""

from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from core_test_helpers import _prepared_catalog, artifact_service, stored_model_version
from sqlalchemy import event, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from test_ml_pointers import _REF, _manifest, _run, _trains
from test_projects_deploys import _repo
from test_undeploy_queued_deploys import InFlight, _in_thread
from testcontainers.postgres import PostgresContainer

from lakana_core.auth import AllowAllAuthorization, PrincipalRef
from lakana_core.config import DatabaseConfig
from lakana_core.db import create_engine
from lakana_core.errors import ConflictError
from lakana_core.models import (
    Base,
    DeployKind,
    DeployRun,
    MlModelPointer,
    Principal,
    PrincipalType,
)
from lakana_core.projects.credential_rules import RULE_SET
from lakana_core.projects.credential_scan import ScanRecord
from lakana_core.projects.deploys import DeployService
from lakana_core.projects.diff import DeployDiff
from lakana_core.projects.issues import ProjectValidationError

pytestmark = pytest.mark.integration

_JOIN_SECONDS = 60.0
_POINTERS = {"gold.m": {"champion": 3}}


@pytest.fixture
def engine() -> Iterator[Engine]:
    """Start one Postgres with the schema.

    Yields
    ------
    Engine
        An engine on it.
    """
    with PostgresContainer("postgres:16-alpine", driver="pg8000") as pg:
        engine = create_engine(DatabaseConfig(url=pg.get_connection_url()))
        Base.metadata.create_all(engine)
        yield engine
        engine.dispose()


class _HeldAtCommit:
    """Holds a session at the start of its next commit, with every lock it took still held.

    Parameters
    ----------
    session
        The session to hold, once.
    """

    def __init__(self, session: Session) -> None:
        self.reached = threading.Event()
        self.release = threading.Event()
        event.listen(session, "before_commit", self._hold, once=True)

    def _hold(self, *_: object) -> None:
        """Say the commit began and wait for the release."""
        self.reached.set()
        self.release.wait(_JOIN_SECONDS)


def _set_up(engine: Engine, tmp_path: Path) -> tuple[PrincipalRef, uuid.UUID]:
    """Make `dev` with versions 2 and 3 of `gold.m` and the repository that trains it.

    Parameters
    ----------
    engine
        The Postgres engine.
    tmp_path
        Storage root.

    Returns
    -------
    tuple
        The admin, and the id of the queued, claimed deploy run.
    """
    p = PrincipalRef(id=uuid.uuid4(), name="admin", type=PrincipalType.USER)
    with Session(engine) as setup:
        setup.add(Principal(id=p.id, type=p.type, name=p.name, is_active=True))
        setup.commit()
        _prepared_catalog(setup, tmp_path, AllowAllAuthorization())
        for version in (2, 3):
            stored_model_version(setup, "dev", "gold.m", version)
        run = _run(setup, p, _repo(setup), "a" * 40, DeployKind.DEPLOY)
        setup.commit()  # the resolved commit, which the deploy's own session reads
        return p, run.id


def _record(session: Session, p: PrincipalRef, run_id: uuid.UUID) -> None:
    """Record the claimed deploy, with `champion: 3`.

    Parameters
    ----------
    session
        The deploy's session.
    p
        The deployer.
    run_id
        The run.
    """
    run = session.get(DeployRun, run_id)
    assert run is not None
    DeployService(session, AllowAllAuthorization()).record_deploy(
        p,
        run,
        manifest=_manifest([_trains()], _POINTERS),
        code_uri="file:///dev/_artifacts/code/analytics/a.tar.gz",
        code_sha256="0" * 64,
        diff=DeployDiff(),
        expected_job_version_id=None,
        worker_id="w1",
        credentials=ScanRecord(rules=RULE_SET),
        credential_texts={},
        pointers=_POINTERS,
    )


def _waits_on_the_artifact_lock(
    engine: Engine, thread: threading.Thread, in_flight: InFlight
) -> None:
    """Return once a thread's `UPDATE tables` (the artifact lock) waits on a row lock.

    Parameters
    ----------
    engine
        The Postgres engine.
    thread
        The thread that should be waiting.
    in_flight
        What each thread executes, with its backend's pid.

    Raises
    ------
    AssertionError
        If the thread ended, or did not wait within 30 s.
    """
    deadline = time.monotonic() + 30.0
    seen: list[str] = []
    with engine.connect() as connection:
        while time.monotonic() < deadline and thread.is_alive():
            current = in_flight.of(thread)
            if current is not None:
                seen.append(current[0][:80])
            if current is not None and current[0].lstrip().upper().startswith("UPDATE TABLES"):
                waiting = connection.execute(
                    text(
                        "SELECT count(*) FROM pg_stat_activity WHERE pid = :pid "
                        "AND wait_event_type = 'Lock'"
                    ),
                    {"pid": current[1]},
                ).scalar_one()
                if waiting:
                    return
            connection.rollback()
            time.sleep(0.05)
    raise AssertionError(
        f"the second session never waited for the artifact lock: {thread.is_alive()} {seen[-3:]}"
    )


def _standing(engine: Engine) -> list[int]:
    """List the versions the open pointers name.

    Parameters
    ----------
    engine
        The Postgres engine.

    Returns
    -------
    list of int
        One per open row.
    """
    with Session(engine) as session:
        return list(
            session.scalars(
                select(MlModelPointer.version).where(MlModelPointer.replaced_at.is_(None))
            )
        )


def test_a_delete_during_a_pointer_deploy_waits_and_is_refused(
    engine: Engine, tmp_path: Path
) -> None:
    """The deploy holds version 3's artifact lock in its commit; the delete waits, then 409s."""
    p, run_id = _set_up(engine, tmp_path)
    in_flight = InFlight(engine)
    try:
        with Session(engine) as deploying, Session(engine) as deleting:
            held = _HeldAtCommit(deploying)
            deploy, deployed = _in_thread(lambda: _record(deploying, p, run_id))
            assert held.reached.wait(_JOIN_SECONDS), deployed
            artifacts = artifact_service(deleting, tmp_path, AllowAllAuthorization())
            delete, deleted = _in_thread(lambda: artifacts.delete_version(p, _REF, 3))
            _waits_on_the_artifact_lock(engine, delete, in_flight)
            held.release.set()
            deploy.join(_JOIN_SECONDS)
            delete.join(_JOIN_SECONDS)
        assert "error" not in deployed, deployed
        assert isinstance(deleted.get("error"), ConflictError)
        assert "is the `champion` in dev" in str(deleted["error"])
        assert _standing(engine) == [3]
    finally:
        in_flight.close()


def test_a_pointer_deploy_during_a_delete_waits_and_is_refused(
    engine: Engine, tmp_path: Path
) -> None:
    """The delete holds the lock in its commit; the deploy waits, then refuses version 3."""
    p, run_id = _set_up(engine, tmp_path)
    in_flight = InFlight(engine)
    try:
        with Session(engine) as deploying, Session(engine) as deleting:
            artifacts = artifact_service(deleting, tmp_path, AllowAllAuthorization())
            held = _HeldAtCommit(deleting)  # after the service: building it commits
            delete, deleted = _in_thread(lambda: artifacts.delete_version(p, _REF, 3))
            assert held.reached.wait(_JOIN_SECONDS)
            deploy, deployed = _in_thread(lambda: _record(deploying, p, run_id))
            try:
                _waits_on_the_artifact_lock(engine, deploy, in_flight)
            except AssertionError as exc:
                raise AssertionError(f"{exc}; the deploy gave {deployed!r}") from None
            held.release.set()
            delete.join(_JOIN_SECONDS)
            deploy.join(_JOIN_SECONDS)
        assert "error" not in deleted, deleted
        assert isinstance(deployed.get("error"), ProjectValidationError)
        assert _standing(engine) == []
    finally:
        in_flight.close()
