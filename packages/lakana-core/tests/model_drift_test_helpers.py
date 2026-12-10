"""Shared helpers of the model drift tests of the core (#341): versions, profiles and reads."""

from __future__ import annotations

import secrets
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from core_test_helpers import stored_model_version
from sqlalchemy import select
from sqlalchemy.orm import Session

from lakana_core.drift.profile import QUANTILES, ColumnProfile, Profile
from lakana_core.drift.queue import PREDICTIONS, SCORING, TRAINING
from lakana_core.models import (
    DriftProfile,
    Environment,
    MlModelVersion,
    QueryOrigin,
    QueryRun,
    QueryRunStatus,
    TaskRun,
    TaskToken,
)

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
"""The time of the judgements."""


def amounts(scale: float = 1.0, rows: int = 1_000, *, name: str = "amount") -> Profile:
    """Build a profile of one number column with evenly spread values.

    Parameters
    ----------
    scale
        What the values are multiplied by.
    rows
        The rows.
    name
        The column.

    Returns
    -------
    Profile
        The profile.
    """
    column = ColumnProfile(
        name=name,
        kind="number",
        rows=rows,
        nulls=0,
        counts_only=False,
        quantiles=tuple(scale * (10.0 + p) for p in range(QUANTILES)),
    )
    return Profile(rows=rows, sampled=None, columns=(column,))


def versions(session: Session, *numbers: int, model: str = "gold.m") -> list[MlModelVersion]:
    """Store versions of a model with the one feature ``amount``.

    Parameters
    ----------
    session
        Database session; commits. The environment `dev` exists.
    *numbers
        The versions.
    model
        The model's dotted name.

    Returns
    -------
    list of MlModelVersion
        The records, in the order given.
    """
    for number in numbers:
        stored_model_version(session, "dev", model, number, features=("amount",))
    found = {
        row.version: row
        for row in session.scalars(
            select(MlModelVersion).where(MlModelVersion.version.in_(numbers))
        )
    }
    return [found[number] for number in numbers]


def profile_row(
    session: Session,
    version: MlModelVersion,
    profile: Profile | None,
    *,
    subject: str = TRAINING,
    task: TaskRun | None = None,
    read: dict[str, object] | None = None,
    state: str = "done",
    created_at: datetime = NOW,
) -> DriftProfile:
    """Store a training profile, or a scoring marker, of a version.

    Parameters
    ----------
    session
        Database session; commits.
    version
        The version.
    profile
        The profile of a done row; `None` for a due one.
    subject
        `TRAINING` or `SCORING`.
    task
        The task run; a random run when `None`.
    read
        The marker's read.
    state
        Its state.
    created_at
        When it was queued.

    Returns
    -------
    DriftProfile
        The row.
    """
    row = DriftProfile(
        id=uuid.uuid4(),
        environment_id=session.scalars(
            select(Environment.id).where(Environment.name == "dev")
        ).one(),
        subject=subject,
        table_id=version.artifact_id,
        model_version_id=version.id,
        run_id=uuid.uuid4() if task is None else task.run_id,
        task_run_id=uuid.uuid4() if task is None else task.id,
        parameter="train" if subject == TRAINING else "scores",
        read=read,
        state=state,
        attempts=1,
        reference=False,
        profile=None if profile is None else profile.to_json(),
        created_at=created_at,
        done_at=None if profile is None else created_at,
    )
    session.add(row)
    session.commit()
    return row


def scoring_marker(
    session: Session,
    version: MlModelVersion,
    task: TaskRun,
    *,
    pins: dict[str, int] | None = None,
    pointer: str | None = "champion",
    asset: uuid.UUID | None = None,
    parameter: str = "scores",
) -> DriftProfile:
    """Store a claimed scoring marker of a version, as `mark_scoring_due` leaves it.

    Parameters
    ----------
    session
        Database session; commits.
    version
        The version scored.
    task
        The scoring task run.
    pins
        The snapshots the task's read recorded; ``{"gold.s": 21}`` when `None`.
    pointer
        The pointer the run scored through.
    asset
        The scoring asset's table.
    parameter
        The scoring set.

    Returns
    -------
    DriftProfile
        The row.
    """
    row = profile_row(
        session,
        version,
        None,
        subject=SCORING,
        task=task,
        state="due",
        read={
            "sql": "SELECT 1",
            "pins": {"gold.s": 21} if pins is None else pins,
            "principal_id": str(uuid.uuid4()),
            "columns": ["amount"],
            "restricted": [],
            "tables": ["gold.s", "gold.f"],
            "asset": None if asset is None else str(asset),
            "model": "gold.m",
            "pointer": pointer,
        },
    )
    row.parameter = parameter
    session.commit()
    return row


def attempt_read(
    session: Session,
    principal_id: uuid.UUID,
    task: TaskRun,
    sql: str,
    snapshots: dict[str, int | None],
    restricted: Sequence[str] = (),
) -> QueryRun:
    """Record a read of a task's attempt that succeeded, as the worker leaves it.

    Parameters
    ----------
    session
        Database session; commits.
    principal_id
        The run principal.
    task
        The task run, at its current claim.
    sql
        The read's SQL.
    snapshots
        Its `read_snapshots`.
    restricted
        Its `restricted_tables`.

    Returns
    -------
    QueryRun
        The read.
    """
    token = TaskToken(
        id=uuid.uuid4(),
        principal_id=principal_id,
        environment="dev",
        asset_scope=[],
        key_id=secrets.token_hex(8),
        secret_hash="0" * 64,
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        task_run_id=task.id,
        claim=task.claim_count,
    )
    session.add(token)
    session.flush()
    run = QueryRun(
        id=uuid.uuid4(),
        environment_id=session.scalars(
            select(Environment.id).where(Environment.name == "dev")
        ).one(),
        principal_id=principal_id,
        sql_text=sql,
        origin=QueryOrigin.TASK,
        status=QueryRunStatus.SUCCEEDED,
        task_token_id=token.id,
        read_snapshots=snapshots,
        restricted_tables=list(restricted),
    )
    session.add(run)
    session.commit()
    return run


def forecast(scale: float = 1.0, *, columns: Sequence[str] = ("q50",)) -> Profile:
    """Build a profile of prediction columns with evenly spread values.

    Parameters
    ----------
    scale
        What the values are multiplied by.
    columns
        The prediction columns.

    Returns
    -------
    Profile
        The profile.
    """
    built = [amounts(scale, name=name).columns[0] for name in columns]
    return Profile(rows=1_000, sampled=None, columns=tuple(built))


def predictions_marker(
    session: Session,
    table_id: uuid.UUID,
    task: TaskRun,
    *,
    reference: str = "first_run",
    by: Sequence[str] = (),
    pointers: dict[str, str | None] | None = None,
) -> DriftProfile:
    """Store a claimed predictions marker of `gold.m`'s scoring run, as `mark_predictions_due` does.

    Parameters
    ----------
    session
        Database session; commits.
    table_id
        The prediction table.
    task
        The scoring task run.
    reference
        ``first_run`` or ``previous``.
    by
        The segment columns.
    pointers
        Each version scored to its pointer; version 1 as the champion when `None`.

    Returns
    -------
    DriftProfile
        The row.
    """
    row = DriftProfile(
        id=uuid.uuid4(),
        environment_id=session.scalars(
            select(Environment.id).where(Environment.name == "dev")
        ).one(),
        subject=PREDICTIONS,
        table_id=table_id,
        snapshot_id=31,
        run_id=task.run_id,
        task_run_id=task.id,
        read={
            "sql": "SELECT * FROM gold.scores",
            "pins": {"gold.scores": 31},
            "principal_id": str(uuid.uuid4()),
            "columns": ["q50"],
            "by": list(by),
            "lakanas": ["model_version", "scored_at"],
            "version_column": "model_version",
            "scored_at_column": "scored_at",
            "scored_at": NOW.isoformat(),
            "reference": reference,
            "threshold": 0.2,
            "model": "gold.m",
            "pointers": {"1": "champion"} if pointers is None else pointers,
        },
        state="due",
        attempts=1,
        reference=False,
        created_at=NOW,
    )
    session.add(row)
    session.commit()
    return row
