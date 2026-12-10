"""The drift queue on Postgres: a claim skips the rows another worker holds (`SKIP LOCKED`)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from health_test_helpers import health_catalog
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from test_drift_queue import _NOW, _due
from testcontainers.postgres import PostgresContainer

from lakana_core.auth import PrincipalRef
from lakana_core.config import DatabaseConfig
from lakana_core.db import create_engine
from lakana_core.drift.queue import claim_due
from lakana_core.models import Base

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def engine() -> Iterator[Engine]:
    """Start one Postgres.

    Yields
    ------
    Engine
        An engine on it.
    """
    with PostgresContainer("postgres:16-alpine", driver="pg8000") as pg:
        engine = create_engine(DatabaseConfig(url=pg.get_connection_url()))
        yield engine
        engine.dispose()


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    """Give each test a fresh schema.

    Parameters
    ----------
    engine
        The engine.

    Yields
    ------
    Session
        A session on the fresh schema.
    """
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        yield s


def test_claim_skips_locked_rows_and_counts_attempts(
    engine: Engine, session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    """A row one worker has claimed and not yet committed is skipped by another, not waited for."""
    health_catalog(session, tmp_path, principal)
    _due(session)
    _due(session)
    first = claim_due(session, limit=1, now=_NOW)
    assert [row.attempts for row in first] == [1]
    with Session(engine) as other:
        other.execute(text("SET lock_timeout = '2s'"))
        second = claim_due(other, limit=10, now=_NOW)
        assert [row.id for row in second] != [row.id for row in first]
        assert len(second) == 1
        other.commit()
    session.commit()
    with Session(engine) as late:
        assert claim_due(late, limit=10, now=_NOW) == []
