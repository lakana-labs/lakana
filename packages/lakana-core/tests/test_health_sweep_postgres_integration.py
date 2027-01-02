"""Table health on a real PostgreSQL: the sweep's retention delete and freshness row; last runs."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from health_test_helpers import (
    _MANIFEST,
    _ORDERS,
    _deployed,
    _rows,
    _seed,
    _table_id,
    health_catalog,
)
from scripts.test_support.postgres import shared_postgres
from sqlalchemy import select, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from test_table_health import _maintenance

from lakana_core.auth import PrincipalRef
from lakana_core.catalog import health_sweep
from lakana_core.catalog.health import last_runs
from lakana_core.catalog.health_sweep import sweep_health
from lakana_core.config import DatabaseConfig
from lakana_core.db import create_engine
from lakana_core.models import NotificationDelivery, QueryRunStatus, TableHealthSignal

pytestmark = pytest.mark.integration


@pytest.fixture
def engine() -> Iterator[Engine]:
    """Give each test an engine on a new database that holds every table.

    Yields
    ------
    Engine
        An engine on it.
    """
    with shared_postgres(schema="orm") as pg:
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
    with Session(engine) as s:
        yield s


def test_retention_keeps_the_newest_unmarked_row_of_each_key_on_postgres(
    session: Session, tmp_path: Path, principal: PrincipalRef, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(health_sweep, "RETENTION_BATCH", 2)
    health_catalog(session, tmp_path, principal)
    _seed(session, "volume", {"added": 1, "total": 1}, count=9)
    _seed(session, "range", {}, count=1)
    _seed(session, "range", {}, count=3, column="id")
    session.execute(
        update(TableHealthSignal)
        .where(TableHealthSignal.signal == "volume", TableHealthSignal.snapshot_id == 9)
        .values(set_back_at=datetime(2026, 10, 10, tzinfo=UTC))
    )
    session.commit()
    swept = sweep_health(
        session,
        now=datetime(2027, 3, 1, tzinfo=UTC),
        retention_days=90,
        rotation=0,
        should_stop=lambda: False,
    )
    remaining = session.execute(
        select(
            TableHealthSignal.signal, TableHealthSignal.column_name, TableHealthSignal.snapshot_id
        )
    ).all()
    spared = [("volume", None, n) for n in range(1, 9)]  # the data commits freshness reads
    assert sorted(remaining, key=str) == sorted(
        [*spared, ("range", None, 1), ("range", "id", 3), ("freshness", None, 8)], key=str
    )
    assert (swept.deleted, swept.evaluated, swept.recorded) == (3, 1, 1)


def test_a_table_another_sweep_holds_is_skipped_on_postgres(
    session: Session, engine: Engine, tmp_path: Path, principal: PrincipalRef
) -> None:
    """Two leaders sweeping one table at once record one freshness row, not two."""
    health_catalog(session, tmp_path, principal)
    _seed(session, "volume", {"added": 1, "total": 1})
    table_id = _table_id(session)
    now = datetime(2026, 10, 20, tzinfo=UTC)
    with Session(engine) as other:
        assert health_sweep._lock_table(other, table_id) is True
        held = sweep_health(
            session, now=now, retention_days=90, rotation=0, should_stop=lambda: False
        )
        other.rollback()
    free = sweep_health(session, now=now, retention_days=90, rotation=0, should_stop=lambda: False)
    rows = session.scalars(
        select(TableHealthSignal).where(TableHealthSignal.signal == "freshness")
    ).all()
    assert (held.evaluated, free.evaluated, len(rows)) == (0, 1, 1)


def test_a_pipeline_that_stays_broken_sends_one_health_message_on_postgres(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    """Fired, fired, ok, fired: two messages, the second only after the signal was ok."""
    catalog = health_catalog(session, tmp_path, principal)
    _deployed(session, _MANIFEST)
    _seed(session, "volume", {"added": 1_000, "total": 1_000}, first_day=-10)
    catalog.append(principal, _ORDERS, _rows([1, 2, 3]))
    catalog.append(principal, _ORDERS, _rows([4, 5, 6]))
    catalog.append(principal, _ORDERS, _rows(list(range(10, 1_010))))
    catalog.append(principal, _ORDERS, _rows([7, 8, 9]))
    assert len(session.scalars(select(NotificationDelivery)).all()) == 2


def test_the_newest_maintenance_and_compaction_that_count_are_found_on_postgres(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    health_catalog(session, tmp_path, principal)
    table_id = _table_id(session)
    ends = (datetime(2026, 10, 10, hour, tzinfo=UTC) for hour in range(23, 0, -1))

    def ran(
        report: dict | None, operation: str | None = None, *, succeeded: bool = True
    ) -> uuid.UUID:
        return _maintenance(
            session,
            principal,
            finished_at=next(ends),
            status=QueryRunStatus.SUCCEEDED if succeeded else QueryRunStatus.FAILED,
            report=report,
            table_id=table_id,
            operation=operation,
        ).id

    assert last_runs(session, table_id) == (None, None)
    for operation in (None, "compact"):
        ran({"dry_run": True}, operation)
        ran({}, operation, succeeded=False)
    ran({"dry_run": False, "conflict": True})
    ran({"dry_run": False}, succeeded=False)
    maintained = ran({"dry_run": False, "stopped": True}, succeeded=False)
    compacted = ran({"dry_run": False, "conflict": True}, "compact")
    ran({"dry_run": False})
    ran({"dry_run": False}, "compact")

    maintenance, compaction = last_runs(session, table_id)
    assert maintenance is not None and compaction is not None
    assert (maintenance.run_id, maintenance.status) == (maintained, "stopped")
    assert (compaction.run_id, compaction.status) == (compacted, "gave_way")
