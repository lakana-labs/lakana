"""Loads and compactions that meet on real infrastructure: Postgres and SeaweedFS."""

from __future__ import annotations

import threading
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from unittest import mock

import pyarrow as pa
import pytest
from compaction_test_helpers import compact, live_files, ref_of, rows_of
from scripts.test_support.postgres import shared_postgres
from scripts.test_support.seaweedfs import shared_seaweedfs
from sqlalchemy import select, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from lakana_core.auth import AllowAllAuthorization, PrincipalRef
from lakana_core.bootstrap import ensure_bootstrap_principal
from lakana_core.catalog import service as service_module
from lakana_core.catalog.rewrite import CompactionReport
from lakana_core.catalog.service import CatalogService
from lakana_core.compaction_mark import compaction_of
from lakana_core.config import DatabaseConfig, StorageConfig
from lakana_core.db import create_engine
from lakana_core.errors import ConflictError
from lakana_core.models import (
    AuditEvent,
    AuditEventType,
    Environment,
    QueryOrigin,
    QueryRun,
    QueryRunStatus,
    WriteMode,
)
from lakana_core.storage.resolver import StorageResolver

pytestmark = pytest.mark.integration


@dataclass
class Stack:
    """A catalog on Postgres with the environment `dev` on SeaweedFS.

    Parameters
    ----------
    engine
        The Postgres engine.
    admin
        The bootstrap principal.
    """

    engine: Engine
    admin: PrincipalRef


@pytest.fixture(scope="module")
def stack() -> Iterator[Stack]:
    """Start Postgres and SeaweedFS once and create `dev`.

    Yields
    ------
    Stack
        The engine and the principal.
    """
    with shared_postgres(schema="orm") as pg, shared_seaweedfs() as seaweedfs:
        engine = create_engine(DatabaseConfig(url=pg.get_connection_url()))
        seaweedfs.get_client().make_bucket("lakana")
        with Session(engine) as session:
            admin = ensure_bootstrap_principal(session, "admin")
            _catalog(session).create_environment(
                admin,
                name="dev",
                storage=StorageConfig(
                    scheme="s3",
                    root="s3://lakana/dev",
                    options={
                        "s3.endpoint": f"http://{seaweedfs.get_config()['endpoint']}",
                        "s3.access-key-id": seaweedfs.access_key,
                        "s3.secret-access-key": seaweedfs.secret_key,
                    },
                ),
            )
        yield Stack(engine=engine, admin=admin)
        engine.dispose()


def _catalog(session: Session) -> CatalogService:
    """Build an allow-all catalog on a session.

    Parameters
    ----------
    session
        The session.

    Returns
    -------
    CatalogService
        The catalog.
    """
    return CatalogService(session, StorageResolver(session), AllowAllAuthorization())


def _rows(ids: list[int]) -> pa.Table:
    """Build one column of ids.

    Parameters
    ----------
    ids
        The ids.

    Returns
    -------
    pa.Table
        The rows.
    """
    return pa.table({"id": pa.array(ids, pa.int64())})


_LOADS: dict[str, Callable[[CatalogService, PrincipalRef, str], object]] = {
    "append": lambda catalog, p, name: catalog.append(p, ref_of(name), _rows([3])),
    "merge": lambda catalog, p, name: catalog.merge(p, ref_of(name), _rows([2, 3]), key=["id"]),
    "query": lambda catalog, p, name: catalog.write_batches(
        p,
        ref_of(name),
        mode=WriteMode.APPEND,
        schema=_rows([3]).schema,
        batches=iter(_rows([3]).to_batches()),
    ),
}


def _table(stack: Stack, session: Session, name: str) -> None:
    """Create a table of two files.

    Parameters
    ----------
    stack
        The stack.
    session
        The session.
    name
        The dotted name.
    """
    catalog = _catalog(session)
    for number, mode in ((1, WriteMode.CREATE), (2, WriteMode.APPEND)):
        data = _rows([number])
        catalog.write_batches(
            stack.admin, ref_of(name), mode=mode, schema=data.schema, batches=data.to_batches()
        )


def _before_the_swap(race: Callable[[], object]) -> object:
    """Let something happen once, right before the next swap of a table's pointer.

    Parameters
    ----------
    race
        What happens; its own swap is left alone.

    Returns
    -------
    object
        The side effect for a patch of `commit_metadata_pointer`.
    """
    real = service_module.commit_metadata_pointer
    races = [race]

    def swap(*args: object, **kwargs: object) -> object:
        """Race, then swap.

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
        if races:
            races.pop()()
        return real(*args, **kwargs)  # ty: ignore[invalid-argument-type]

    return swap


def _state(stack: Stack, name: str) -> tuple[list[int], int, int]:
    """Read a table in a session of its own.

    Parameters
    ----------
    stack
        The stack.
    name
        The dotted name.

    Returns
    -------
    tuple
        Its ids, its number of files and its number of compactions.
    """
    with Session(stack.engine) as session:
        catalog = _catalog(session)
        loaded = catalog.load_table(stack.admin, ref_of(name))
        ids = sorted(rows_of(catalog, loaded).column("id").to_pylist())
        marks = [s for s in loaded.metadata.snapshots if compaction_of(s) is not None]
        return ids, len(live_files(catalog, loaded)), len(marks)


@pytest.mark.parametrize("load", _LOADS)
def test_a_load_that_loses_the_swap_to_a_compaction_lands_once(stack: Stack, load: str) -> None:
    name = f"gold.t_{uuid.uuid4().hex[:8]}"
    with Session(stack.engine) as a, Session(stack.engine) as b:
        _table(stack, a, name)
        swap = _before_the_swap(lambda: compact(_catalog(b), stack.admin, name))
        with mock.patch.object(service_module, "commit_metadata_pointer", side_effect=swap):
            _LOADS[load](_catalog(a), stack.admin, name)
    ids, _, compactions = _state(stack, name)
    assert (ids, compactions) == ([1, 2, 3], 1)


@pytest.mark.parametrize("load", _LOADS)
def test_a_write_into_a_protected_environment_is_audited_once_when_it_runs_again(
    stack: Stack, load: str
) -> None:
    """The first try loses its swap before its row is written; the second writes it."""
    name = f"gold.t_{uuid.uuid4().hex[:8]}"
    glass = replace(stack.admin, break_glass_reason="load the late rows")
    with Session(stack.engine) as a, Session(stack.engine) as b:
        _table(stack, a, name)
        a.execute(update(Environment).values(is_protected=True))
        a.commit()
        try:
            swap = _before_the_swap(lambda: compact(_catalog(b), stack.admin, name))
            with mock.patch.object(service_module, "commit_metadata_pointer", side_effect=swap):
                _LOADS[load](_catalog(a), glass, name)
        finally:
            a.rollback()
            a.execute(update(Environment).values(is_protected=False))
            a.commit()
        events = a.scalars(
            select(AuditEvent).where(AuditEvent.event_type == AuditEventType.BREAK_GLASS_WRITE)
        )
        found = [e.detail["operation"] for e in events if e.detail["target"] == name]
    assert found == ["write" if load == "query" else load]


def test_a_compaction_that_loses_the_swap_plans_again(stack: Stack) -> None:
    """To a load, whose file it then takes too, or to another compaction, which left nothing."""
    for race, files_before in ((_LOADS["append"], 3), (compact, 0)):
        name = f"gold.t_{uuid.uuid4().hex[:8]}"
        with Session(stack.engine) as a, Session(stack.engine) as b:
            _table(stack, a, name)
            swap = _before_the_swap(
                lambda race=race, name=name: race(_catalog(a), stack.admin, name)
            )
            with mock.patch.object(service_module, "commit_metadata_pointer", side_effect=swap):
                report = _catalog(b).compact(stack.admin, ref_of(name))
        assert (report.files_before, report.conflict) == (files_before, False)
        ids = [1, 2, 3] if files_before else [1, 2]
        assert _state(stack, name) == (ids, 1, 1)


def test_a_compaction_that_loses_the_swap_to_a_load_changes_nothing(stack: Stack) -> None:
    name = f"gold.t_{uuid.uuid4().hex[:8]}"
    with Session(stack.engine) as a, Session(stack.engine) as b:
        _table(stack, a, name)
        swap = _before_the_swap(lambda: _LOADS["append"](_catalog(a), stack.admin, name))
        with (
            mock.patch.object(service_module, "commit_metadata_pointer", side_effect=swap),
            pytest.raises(ConflictError),
        ):
            compact(_catalog(b), stack.admin, name)
    assert _state(stack, name) == ([1, 2, 3], 3, 0)


def test_of_two_compactions_at_the_same_moment_one_merges_the_files(stack: Stack) -> None:
    """Two connections, two threads, and both have copied the files before either commits."""
    name = f"gold.t_{uuid.uuid4().hex[:8]}"
    runs = [uuid.uuid4(), uuid.uuid4()]
    with Session(stack.engine) as session:
        _table(stack, session, name)
        environment = session.scalars(select(Environment.id)).one()
    both = threading.Barrier(2, timeout=60)
    first_copy = threading.local()
    real = service_module.copy_rows

    def copy(*args: object) -> object:
        """Copy, and wait for the other one the first time.

        Parameters
        ----------
        *args
            As the real one.

        Returns
        -------
        object
            What the real one returns.
        """
        copied = real(*args)  # ty: ignore[invalid-argument-type]
        if not getattr(first_copy, "done", False):
            first_copy.done = True
            both.wait()
        return copied

    def run(run_id: uuid.UUID) -> CompactionReport:
        """Compact in a session of its own, and end the run.

        Parameters
        ----------
        run_id
            The query run.

        Returns
        -------
        CompactionReport
            The report.
        """
        with Session(stack.engine) as session:
            report = _catalog(session).compact(stack.admin, ref_of(name), run_id=run_id)
            session.execute(
                update(QueryRun)
                .where(QueryRun.id == run_id)
                .values(status=QueryRunStatus.SUCCEEDED)
            )
            session.commit()
            return report

    def recorded(run_id: uuid.UUID) -> None:
        """Record a running compaction.

        Parameters
        ----------
        run_id
            Its id.
        """
        with Session(stack.engine) as session:
            session.add(
                QueryRun(
                    id=run_id,
                    environment_id=environment,
                    principal_id=stack.admin.id,
                    sql_text="-- compact",
                    status=QueryRunStatus.RUNNING,
                    origin=QueryOrigin.MAINTENANCE,
                    write_mode=WriteMode.MAINTAIN,
                    target_name=name,
                    maintenance={"request": {"operation": "compact", "dry_run": False}},
                )
            )
            session.commit()

    # Neither may see the other at its start, or it would give way before it copied anything.
    with (
        mock.patch.object(service_module, "copy_rows", side_effect=copy),
        ThreadPoolExecutor(2) as pool,
    ):
        starts = threading.Barrier(2, timeout=60)
        asked = service_module.comes_before_a_compaction

        def first_look(*args: object) -> object:
            """Look past the other one until both have copied.

            Parameters
            ----------
            *args
                As the real one.

            Returns
            -------
            object
                What the real one returns, or `None`.
            """
            if not getattr(first_copy, "looked", False):
                first_copy.looked = True
                starts.wait()
                return None
            return asked(*args)  # ty: ignore[invalid-argument-type]

        for run_id in runs:
            recorded(run_id)
        with mock.patch.object(service_module, "comes_before_a_compaction", side_effect=first_look):
            reports = list(pool.map(run, runs))
    assert (reports[0].files_before, reports[0].conflict) == (2, False)
    assert reports[1].files_before == 0
    assert _state(stack, name) == ([1, 2], 1, 1)
