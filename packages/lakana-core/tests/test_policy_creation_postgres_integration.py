"""A new policy and a drop, or two new policies, at once on a real PostgreSQL see each other.

The first change stays uncommitted in the test's thread, and the second runs in a thread of its
own. The test sees the second one wait for a lock in `pg_locks`, then commits the first.
Without the lock of `lakana_core.policy.table_lock` the second finishes beside it, unaware.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from core_test_helpers import ActionAllowList, FakeColumnCatalog, _prepared_catalog, deploy_assets
from scripts.test_support.postgres import shared_postgres
from sqlalchemy import event, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from test_policy_own import _GOLD, _ON, _REF, _authz, _make_admin, _person

from lakana_core.auth import Action, PrincipalRef
from lakana_core.catalog.rebuild import TableRebuild
from lakana_core.catalog.service import CatalogService
from lakana_core.config import DatabaseConfig
from lakana_core.db import create_engine
from lakana_core.errors import LakanaError
from lakana_core.models import ColumnMask, Table
from lakana_core.policy.column_masks import ColumnMaskService
from lakana_core.runs.service import RunService

pytestmark = pytest.mark.integration

_WAIT_LIMIT = 30.0
"""Seconds the test waits at most for the second change to block or finish."""


def _bounded_lock_waits(connection: object, _record: object) -> None:
    """Make every lock wait of a new connection give up after 20 seconds.

    Parameters
    ----------
    connection
        The DBAPI connection.
    _record
        The pool's record, unused.
    """
    cursor = connection.cursor()  # ty: ignore[missing-attribute]
    cursor.execute("SET lock_timeout = '20s'")
    cursor.close()


@pytest.fixture(scope="module")
def engine() -> Iterator[Engine]:
    """Start one Postgres, migrated to head.

    Yields
    ------
    Engine
        An engine on it.
    """
    with shared_postgres(schema="migrated") as pg:
        engine = create_engine(DatabaseConfig(url=pg.get_connection_url()))
        event.listen(engine, "connect", _bounded_lock_waits)
        yield engine
        engine.dispose()


@dataclass(frozen=True)
class _World:
    """A table on Postgres and two people who may manage policies, drop tables and environments.

    Attributes
    ----------
    engine
        The engine.
    catalog
        A catalog in a session of its own, for the second change.
    session
        That session.
    maya
        Holds no role.
    root
        An administrator.
    """

    engine: Engine
    catalog: CatalogService
    session: Session
    maya: PrincipalRef
    root: PrincipalRef

    def mask(self, session: Session, by: PrincipalRef, column: str, expression: str) -> None:
        """Mask a column for maya without committing it.

        Parameters
        ----------
        session
            The creation's session.
        by
            Who creates it.
        column
            The masked column.
        expression
            Its replacement.
        """
        ColumnMaskService(
            session, _authz(session, Action.MANAGE_POLICY), FakeColumnCatalog()
        ).create(by, **_ON, principal="maya", column=column, expression=expression, commit=False)
        session.flush()

    def while_uncommitted(
        self, first: Callable[[Session], None], second: Callable[[], object]
    ) -> str:
        """Run a change while another is not committed yet, and commit that once this one waits.

        Parameters
        ----------
        first
            The uncommitted change, run in the session it is given.
        second
            The change that runs beside it, which commits itself.

        Returns
        -------
        str
            ``done``, or the code of the error the second change ended with.
        """
        outcome: list[str] = []

        def run() -> None:
            """Run the second change and keep how it ended."""
            try:
                second()
                outcome.append("done")
            except LakanaError as refused:
                outcome.append(str(refused.code))
            except Exception as failed:  # reported through the outcome
                outcome.append(repr(failed))

        with Session(self.engine) as session:
            first(session)
            racing = threading.Thread(target=run)
            racing.start()
            deadline = time.monotonic() + _WAIT_LIMIT
            while racing.is_alive() and not self._someone_waits():
                assert time.monotonic() < deadline
                racing.join(timeout=0.02)
            session.commit()
        racing.join(timeout=_WAIT_LIMIT)
        return outcome[0]

    def _someone_waits(self) -> bool:
        """Say whether a transaction waits for a lock.

        Returns
        -------
        bool
            Whether one does.
        """
        with self.engine.connect() as connection:
            return bool(
                connection.execute(
                    text(
                        "SELECT count(*) FROM pg_locks JOIN pg_stat_activity USING (pid)"
                        " WHERE NOT granted AND datname = current_database()"
                    )
                ).scalar_one()
            )


@pytest.fixture
def world(engine: Engine, tmp_path: Path) -> Iterator[_World]:
    """Empty the database and create `dev.gold.customers`, maya and an administrator.

    Parameters
    ----------
    engine
        The engine.
    tmp_path
        Holds the environment's storage.

    Yields
    ------
    _World
        The table and the people.
    """
    with engine.begin() as connection:
        names = connection.execute(
            text(
                "SELECT quote_ident(tablename) FROM pg_tables WHERE schemaname = 'public'"
                " AND tablename <> 'alembic_version'"
            )
        ).scalars()
        connection.execute(text(f"TRUNCATE {', '.join(names)} CASCADE"))
    with Session(engine) as session:
        maya, root = _person(session, "maya"), _person(session, "root")
        _make_admin(session, root)
        catalog = _prepared_catalog(
            session,
            tmp_path,
            _authz(session, Action.DROP_TABLE, Action.MANAGE_ENVIRONMENT),
            namespaces=[_GOLD],
            tables=[_REF],
        )
        session.commit()
        yield _World(engine, catalog, session, maya, root)


def _rebuild(world: _World) -> object:
    """Rebuild the table, which a deployed project builds, as maya.

    Parameters
    ----------
    world
        The table and the people.

    Returns
    -------
    object
        What the rebuild did.
    """
    authz = ActionAllowList(Action.DROP_TABLE, Action.RUN)
    runs = RunService(world.session, authz)
    return TableRebuild(world.session, world.catalog, runs, authz, undo_days=7).rebuild(
        world.maya, _REF, reason="the source was corrected upstream"
    )


@pytest.mark.parametrize(
    "act",
    [
        "drop",
        "rebuild",
        "delete the environment",
        "set a retention",
        "set the environment's",
        "end the protection",
    ],
)
def test_letting_a_table_go_waits_for_a_mask_that_is_not_committed_yet(
    world: _World, act: str
) -> None:
    """The mask counts, so the person it applies to is refused and it stays on its table."""
    catalog, maya = world.catalog, world.maya
    if act == "rebuild":
        deploy_assets(world.session, "dev", "analytics", {"gold.customers": {}})
        world.session.commit()
    if act == "end the protection":
        catalog.set_environment_retention(maya, "dev", 30)
        catalog.set_environment_protection(maya, "dev", True)
    run: dict[str, Callable[[], object]] = {
        "drop": lambda: catalog.drop_table(maya, _REF),
        "rebuild": lambda: _rebuild(world),
        "delete the environment": lambda: catalog.delete_environment(maya, "dev"),
        "set a retention": lambda: catalog.set_table_retention(maya, _REF, days=1),
        "end the protection": lambda: catalog.set_environment_protection(maya, "dev", False),
        "set the environment's": lambda: catalog.set_environment_retention(maya, "dev", 1),
    }
    outcome = world.while_uncommitted(
        lambda session: world.mask(session, world.root, "email", "'***'"), run[act]
    )
    assert outcome == "policy_applies_to_you"
    world.session.expire_all()
    mask = world.session.scalars(select(ColumnMask)).one()
    assert mask.revoked_at is None
    table = world.session.scalars(select(Table)).one()
    assert (mask.table_id, table.retention_days) == (table.id, None)


def test_a_mask_created_while_the_table_is_dropped_finds_no_table(world: _World) -> None:
    """The creation waits for the drop and leaves no policy without a table behind."""

    def create() -> None:
        with Session(world.engine) as session:
            world.mask(session, world.root, "email", "'***'")
            session.commit()

    def drop(session: Session) -> None:
        session.execute(text("DELETE FROM tables"))

    # The bare row's deletion: the drop itself commits, so it cannot be held open here.
    world.session.execute(text("DELETE FROM table_locations"))
    world.session.commit()
    assert world.while_uncommitted(drop, create) == "not_found"
    assert world.session.scalars(select(ColumnMask)).all() == []


def test_two_masks_at_once_do_not_both_pass_the_check_for_a_masked_column(world: _World) -> None:
    """A mask that hides what the other one reads is refused, as it is when they come in turn."""

    def hide() -> None:
        with Session(world.engine) as session:
            world.mask(session, world.root, "email", "'***'")
            session.commit()

    outcome = world.while_uncommitted(
        lambda session: world.mask(session, world.maya, "region", "email"), hide
    )
    assert outcome == "mask_read_by_policy"
    assert [mask.column for mask in world.session.scalars(select(ColumnMask))] == ["region"]
