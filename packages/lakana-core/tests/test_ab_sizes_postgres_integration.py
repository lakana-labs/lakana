"""Numbering A/B group sizes on a real PostgreSQL: two recordings of one test wait in turn."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from core_test_helpers import ensure_table
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session
from testcontainers.postgres import PostgresContainer

from lakana_core.ab.tests import next_sizes_seq
from lakana_core.config import DatabaseConfig
from lakana_core.db import create_engine
from lakana_core.models import Base, MlAbTest, MlAbTestRun

pytestmark = pytest.mark.integration

_LOCK_NOT_AVAILABLE = "55P03"
"""The SQLSTATE of a lock wait that ran past `lock_timeout`."""
_T0 = datetime(2026, 12, 7, 12, tzinfo=UTC)


@pytest.fixture(scope="module")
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


def _period(session: Session, model: str, name: str, seq: int, *, ended: bool) -> uuid.UUID:
    """Store one period of a test of a model.

    Parameters
    ----------
    session
        Database session; committed here.
    model
        The model's table name in `gold`.
    name
        The test's name.
    seq
        The period's place in the model's history.
    ended
        Whether the period is closed.

    Returns
    -------
    uuid.UUID
        The period's id.
    """
    environment_id, artifact_id = ensure_table(session, "dev", "gold", model)
    period = MlAbTest(
        id=uuid.uuid4(),
        environment_id=environment_id,
        artifact_id=artifact_id,
        name=name,
        seq=seq,
        arms={"challenger": 1000},
        job_version_id=uuid.uuid4(),
        commit_sha="a" * 40,
        started_at=_T0,
        ended_at=_T0 if ended else None,
    )
    session.add(period)
    session.commit()
    return period.id


def _waits(engine: Engine, period_id: uuid.UUID) -> bool:
    """Try to number a recording in a second session, waiting at most a moment.

    Parameters
    ----------
    engine
        The engine.
    period_id
        The period the recording saw.

    Returns
    -------
    bool
        True when the wait ran out (SQLSTATE 55P03); False when the number was given.
    """
    with Session(engine) as other:
        other.execute(text("SET LOCAL lock_timeout = '200ms'"))
        try:
            next_sizes_seq(other, period_id)
        except DBAPIError as exc:
            other.rollback()
            return _LOCK_NOT_AVAILABLE in str(exc.orig)
        other.rollback()
        return False


def test_a_second_recording_of_a_test_waits_and_numbers_after_the_first(engine: Engine) -> None:
    """Every period of the test is held; another test's recording does not wait."""
    with Session(engine) as setup:
        closed = _period(setup, "m", "retention_jan", 1, ended=True)
        standing = _period(setup, "m", "retention_jan", 2, ended=False)
        elsewhere = _period(setup, "n", "retention_jan", 1, ended=False)
        table_id = ensure_table(setup, "dev", "gold", "scores")[1]
        setup.commit()
    with Session(engine) as first:
        seq = next_sizes_seq(first, standing)
        assert _waits(engine, standing)
        assert _waits(engine, closed)
        assert not _waits(engine, elsewhere)
        first.add(
            MlAbTestRun(
                id=uuid.uuid4(),
                ab_test_id=standing,
                run_id=uuid.uuid4(),
                task_run_id=uuid.uuid4(),
                table_id=table_id,
                arm="challenger",
                entities=1,
                rows=1,
                recorded_at=_T0,
                seq=seq,
            )
        )
        first.commit()
    with Session(engine) as second:
        assert next_sizes_seq(second, closed) == seq + 1
        second.rollback()
