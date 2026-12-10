"""The drift profile model: the queue of profiles to compute, and their store (#341)."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, Boolean, ForeignKey, Index, Integer, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from lakana_core.models.base import Base, UTCDateTime


class DriftProfile(Base):
    """One profile of a read: due, done or failed.

    A row in state ``due`` is the queue: a commit of a table that opts into drift adds one in its
    own transaction (`lakana_core.drift.queue.mark_table_due`), and a worker claims it, profiles
    the read and stores the profile (`finish_profile`), so a profile is never lost when a worker
    dies.

    Attributes
    ----------
    id : uuid.UUID
        Unique identifier.
    environment_id : uuid.UUID
        The environment; the rows go with it.
    subject : str
        ``table``; the model subjects ``training``, ``scoring`` and ``predictions`` come with
        model drift.
    table_id : uuid.UUID
        The profiled table, or for a model subject the model's catalog row; the rows go with it.
    snapshot_id : int or None
        The snapshot profiled.
    sequence_number : int or None
        Its Iceberg sequence number (0 for a format v1 table).
    model_version_id : uuid.UUID or None
        The model version, for a model subject.
    run_id : uuid.UUID or None
        The run that wrote the snapshot, or scored.
    task_run_id : uuid.UUID or None
        The task run that wrote the snapshot: its worker profiles its own markers right after
        the task.
    parameter : str or None
        The training or scoring set, for a model subject.
    segment : dict or None
        The segment of a prediction profile, such as ``{"horizon": 3}``.
    read : dict or None
        What a model subject's read needs (SQL, pins, principal); cleared when done.
    state : str
        ``due``, ``done`` or ``failed``.
    attempts : int
        The claims so far; a row is ``failed`` after `lakana_core.drift.queue.MAX_ATTEMPTS`.
    claimed_at : datetime.datetime or None
        When a worker last claimed the due row; another claims it only once that is
        `lakana_core.drift.queue.CLAIM_SECONDS` old (the worker died).
    reference : bool
        Whether a `drift:` setting names this profile as its reference: kept past retention.
    profile : dict or None
        The profile (`lakana_core.drift.profile.Profile.to_json`) once done.
    created_at : datetime.datetime
        When the row was added, by the database's clock.
    done_at : datetime.datetime or None
        When it was done or failed.
    """

    __tablename__ = "drift_profiles"
    __table_args__ = (
        # The queue: the oldest due rows first.
        Index("ix_drift_profiles_state_created_at", "state", "created_at"),
        # A table's profiles, newest first: the previous profile, `every`, the reads.
        Index("ix_drift_profiles_table_id_subject_created_at", "table_id", "subject", "created_at"),
        # A model version's profiles.
        Index("ix_drift_profiles_model_version_id_subject", "model_version_id", "subject"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    environment_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("environments.id", ondelete="CASCADE")
    )
    subject: Mapped[str] = mapped_column(String(16))
    table_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tables.id", ondelete="CASCADE"))
    snapshot_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    sequence_number: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    model_version_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("ml_model_versions.id", ondelete="CASCADE"), nullable=True
    )
    run_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    task_run_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    parameter: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    segment: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    read: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    state: Mapped[str] = mapped_column(String(8))
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    claimed_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    reference: Mapped[bool] = mapped_column(Boolean, default=False)
    profile: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime)
    done_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
