"""Shared helpers of the drift tests of the worker (#341): `silver.clean` loaded and opted in."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import Session
from task_run_helpers import World, _claim, _engine, _entry, _start, _task

from lakana_core.models import DriftProfile, Table, TableHealthSignal, TaskStatus
from lakana_core.projects.drift import DriftConfig, entry_drift
from lakana_core.runs.selection import Selection
from lakana_core.runs.store import scheduler_tick
from lakana_worker.tasks import run_claimed

_ROWS = "SELECT range AS id, ((range % 97) * {scale})::DOUBLE AS amount FROM range(1000)"


def _load(world: World, scale: float = 1.0) -> uuid.UUID:
    """Build `silver.clean` once, with 1,000 rows of ``amount`` times a scale.

    The project version carries the table's stored `drift:`, as the deploy that stored it did.

    Parameters
    ----------
    world
        The world.
    scale
        What ``amount`` is multiplied by.

    Returns
    -------
    uuid.UUID
        The task run.
    """
    with world.session() as session:
        stored = session.scalar(select(Table.drift_config).where(Table.name == "clean"))
    extra = {} if stored is None else {"drift": stored}
    world.set_manifest(_entry("silver.clean", _ROWS.format(scale=scale), **extra))
    _start(world, Selection(patterns=("silver.clean",)))
    run_claimed(_engine(world), _claim(world))
    task = _task(world, "silver.clean")
    assert task.status is TaskStatus.SUCCEEDED, task.error_message
    with world.session() as session:
        scheduler_tick(session, datetime.now(UTC), lambda: 0.5)
    return task.id


def _opt_in(world: World, config: DriftConfig) -> None:
    """Store a `drift:` on `silver.clean`, as a deploy does.

    Parameters
    ----------
    world
        The world.
    config
        The setting.
    """
    with world.session() as session:
        session.execute(
            update(Table).where(Table.name == "clean").values(drift_config=entry_drift(config))
        )
        session.commit()


def _older(world: World) -> None:
    """Move every profile two hours back, so the next commit is past ``every``.

    Parameters
    ----------
    world
        The world.
    """
    with world.session() as session:
        for row in session.scalars(select(DriftProfile)):
            row.created_at = row.created_at - timedelta(hours=2)
        session.commit()


def _signals(world: World) -> list[tuple[str | None, str]]:
    """List the drift rows, oldest first.

    Parameters
    ----------
    world
        The world.

    Returns
    -------
    list of tuple
        (column, state) per row.
    """
    with world.session() as session:
        return [
            (row.column_name, row.state)
            for row in session.scalars(
                select(TableHealthSignal)
                .where(TableHealthSignal.signal == "drift")
                .order_by(TableHealthSignal.observed_at, TableHealthSignal.sequence_number)
            )
        ]


def _profiles(session: Session) -> list[DriftProfile]:
    """List the profile rows, oldest first.

    Parameters
    ----------
    session
        Database session.

    Returns
    -------
    list of DriftProfile
        The rows.
    """
    return list(session.scalars(select(DriftProfile).order_by(DriftProfile.created_at)))
