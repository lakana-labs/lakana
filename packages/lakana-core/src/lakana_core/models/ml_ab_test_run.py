"""The group sizes of each scoring run of a model's A/B test."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import ForeignKey, Index, Integer, String, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from lakana_core.models.base import Base, UTCDateTime


class MlAbTestRun(Base):
    """How many entities and rows one scoring run acted on in one arm of an A/B test.

    The worker writes one row per arm of the test when a scoring task that splits by it
    succeeds, in the transaction that records the attempt, from the counts the task's harness
    reports in its result record: the distinct keys and the rows of each arm that the run
    marked to act on. They are as trustworthy as the arm columns of the rows, which the same
    process writes (`docs/agent/security.md`, "A/B tests"). A row is never changed. It goes with
    its test period, and with the prediction table.
    """

    __tablename__ = "ml_ab_test_runs"
    __table_args__ = (
        UniqueConstraint("task_run_id", "arm"),
        Index("ix_ml_ab_test_runs_ab_test_id_seq_id", "ab_test_id", "seq", "id"),
        Index("ix_ml_ab_test_runs_seq", "seq"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    ab_test_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ml_ab_tests.id", ondelete="CASCADE"))
    """The test's period that stood when the run was created."""
    run_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    task_run_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    table_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tables.id", ondelete="CASCADE"), index=True
    )
    """The prediction table the run wrote."""
    arm: Mapped[str] = mapped_column(String(32))
    """The arm's pointer: one of the test's arms, or the pointer the asset acts on."""
    entities: Mapped[int] = mapped_column(Integer)
    """The distinct keys of the arm's acted-on rows."""
    rows: Mapped[int] = mapped_column(Integer)
    """The arm's acted-on rows: more than `entities` when an entity has a row per horizon."""
    recorded_at: Mapped[datetime] = mapped_column(UTCDateTime)
    """When the worker recorded the attempt (the database's clock)."""
    seq: Mapped[int] = mapped_column(Integer)
    """The order of the recordings: the same for every row of one recording, larger for a later
    one (one more than the largest stored, in the recording's transaction). Times alone cannot
    order them: SQLite's clock has one-second resolution. Two recordings that commit at the same
    moment on Postgres may share a number; the reads then keep each run's rows together."""
