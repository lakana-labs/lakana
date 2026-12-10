"""The periods of a model's A/B tests in an environment."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import JSON, ForeignKey, Index, Integer, String, UniqueConstraint, Uuid, text
from sqlalchemy.orm import Mapped, mapped_column

from lakana_core.models.base import Base, UTCDateTime

_OPEN = text("ended_at IS NULL")


class MlAbTest(Base):
    """One period of an A/B test of a model in one environment.

    A deploy of the repository that trains the model writes these from its `lakana.yaml`
    (`environments.<env>.models.ab_tests`) in the deploy's transaction, under the model's
    artifact lock (`lakana_core.ab.tests.apply_tests`): a test that starts or resumes opens a
    row; a change of its share closes its row and opens the next one; a test that ends only
    closes its row. A row is never changed otherwise and never deleted while the artifact and the
    environment exist, so the rows of one model are the history of its tests, and the row open at
    a time is the test that stood then (`lakana_core.ab.tests.test_at`). At most one row per
    model is open (`ix_ml_ab_tests_open`, a partial unique index): one test per model and
    environment.
    """

    __tablename__ = "ml_ab_tests"
    __table_args__ = (
        Index(
            "ix_ml_ab_tests_open",
            "artifact_id",
            unique=True,
            sqlite_where=_OPEN,
            postgresql_where=_OPEN,
        ),
        Index("ix_ml_ab_tests_history", "artifact_id", "name", "started_at"),
        UniqueConstraint("artifact_id", "seq"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    environment_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("environments.id", ondelete="CASCADE"), index=True
    )
    artifact_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tables.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(63))
    """The test's name (`project_config.TEST_NAME_PATTERN`); with the model's name, the salt."""
    seq: Mapped[int] = mapped_column(Integer)
    """The period's place in the model's test history: 1 for its first row, one more for each
    row after (written under the model's artifact lock). Times alone cannot order the rows:
    SQLite's clock has one-second resolution."""
    arms: Mapped[dict] = mapped_column(JSON)
    """Pointer → share in basis points (``{"challenger": 1000}`` is 10 %)."""
    job_version_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    """The project version whose deploy opened the period; kept when that version is gone."""
    commit_sha: Mapped[str] = mapped_column(String(40))
    """That project version's commit."""
    deployed_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("principals.id", ondelete="SET NULL"), nullable=True
    )
    """Who ran the deploy; `None` once that principal is deleted."""
    started_at: Mapped[datetime] = mapped_column(UTCDateTime)
    ended_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True, default=None)
    """When a later deploy ended the test or changed its share; `None` while it stands."""
    ended_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("principals.id", ondelete="SET NULL"), nullable=True, default=None
    )
    """Who ran the deploy, rollback or undeploy that closed the period; `None` while it stands
    and once that principal is deleted."""
    ended_job_version_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, nullable=True, default=None
    )
    """The project version whose deploy closed the period; `None` while it stands and when an
    undeploy ended the test."""
