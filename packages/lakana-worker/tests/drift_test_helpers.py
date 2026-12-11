"""Shared helpers of the drift tests of the worker (#341): `silver.clean` loaded and opted in."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import Session
from task_run_helpers import World, _claim, _engine, _entry, _start, _task

from lakana_core.catalog.metadata import read_metadata
from lakana_core.drift.queue import mark_training_due, model_version
from lakana_core.models import (
    ArtifactVersion,
    DriftProfile,
    MlModelVersion,
    Table,
    TableHealthSignal,
    TableType,
    TaskRun,
    TaskStatus,
)
from lakana_core.projects.drift import DriftConfig, entry_drift
from lakana_core.runs.selection import Selection
from lakana_core.runs.store import scheduler_tick
from lakana_core.storage.resolver import StorageResolver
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


TRAINING_SQL = "SELECT id, amount FROM silver.clean"
"""The worker's own SQL of `silver.m`'s training set in these tests."""


def _clean_snapshot(session: Session) -> int:
    """Read the current snapshot of `silver.clean`.

    Parameters
    ----------
    session
        Database session.

    Returns
    -------
    int
        Its id.
    """
    table = session.scalars(select(Table).where(Table.name == "clean")).one()
    storage = StorageResolver(session).for_environment("dev")
    assert table.metadata_location is not None
    snapshot = read_metadata(storage.file_io, table.metadata_location).current_snapshot()
    assert snapshot is not None
    return snapshot.snapshot_id


@dataclass(frozen=True)
class TrainingMarks:
    """Queue version 1's training profile, as the version's commit does.

    Parameters
    ----------
    task_run_id
        The training attempt's task run.
    principal_id
        The run's principal.
    sql
        The training set's read.
    """

    task_run_id: uuid.UUID
    principal_id: uuid.UUID
    sql: str

    def __call__(self, session: Session) -> None:
        """Queue the profile and commit.

        Parameters
        ----------
        session
            Database session.
        """
        version = model_version(session, "dev", "silver.m", 1)
        task_run = session.get(TaskRun, self.task_run_id)
        assert version is not None and task_run is not None
        session.add_all(
            mark_training_due(
                session,
                version,
                task_run=task_run,
                principal_id=self.principal_id,
                reads={"train": self.sql},
                now=datetime.now(UTC),
            )
        )
        session.commit()


def _trained(
    world: World,
    task_run_id: uuid.UUID,
    *,
    restricted: tuple[str, ...] = (),
    features: tuple[str, ...] = ("amount",),
    numbers: tuple[int, ...] = (1,),
    spine: str = "silver.clean",
) -> TrainingMarks:
    """Store version 1 of `silver.m`, trained on `silver.clean` as it is now.

    Parameters
    ----------
    world
        The world.
    task_run_id
        The task run that stands for the training attempt.
    restricted
        The tables a policy restricted for its training reads.
    features
        The record's features.
    numbers
        The versions to store, each with the same record; the marks are version 1's.
    spine
        The training set's spine, which the features come from: `silver.clean`, or a view
        over it.

    Returns
    -------
    TrainingMarks
        What the version's commit queues: the training set's profile.
    """
    with world.session() as session:
        clean = session.scalars(select(Table).where(Table.name == "clean")).one()
        snapshot = _clean_snapshot(session)
        model = Table(
            id=uuid.uuid4(),
            namespace_id=clean.namespace_id,
            name="m",
            table_type=TableType.ARTIFACT,
        )
        session.add(model)
        session.flush()
        now = datetime.now(UTC)
        for number in numbers:
            version = ArtifactVersion(
                id=uuid.uuid4(),
                artifact_id=model.id,
                version=number,
                manifest_sha256="0" * 64,
                manifest_json={},
                size_bytes=1,
                file_count=1,
                is_directory=False,
                created_at=now,
            )
            session.add(version)
            session.flush()
            session.add(
                MlModelVersion(
                    id=uuid.uuid4(),
                    artifact_version_id=version.id,
                    artifact_id=model.id,
                    version=number,
                    format="skops",
                    runs_code=False,
                    library=None,
                    library_version=None,
                    model_class=None,
                    features_json=[{"name": name, "type": None} for name in features],
                    training_json=[
                        {"parameter": "train", "spine": spine, "time": "t", "tables": []}
                    ],
                    inputs_json={
                        "train": {
                            "name": "silver.clean",
                            "kind": "training_set",
                            "snapshots": {"silver.clean": snapshot},
                            "version": None,
                        }
                    },
                    restricted_json=list(restricted),
                    params_json={},
                    metrics_json={},
                    created_at=now,
                )
            )
        session.commit()
    return TrainingMarks(task_run_id, world.admin.id, f"SELECT id, amount FROM {spine}")
