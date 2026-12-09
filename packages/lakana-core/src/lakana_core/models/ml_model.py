"""The record of a model version, and the named pointers to a model's versions."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
    false,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from lakana_core.models.base import Base, UTCDateTime


class MlModelVersion(Base):
    """What one version of a model was trained on, and how it is stored.

    A model is an artifact (`TableType.ARTIFACT`) whose versions each have one of these rows,
    written in the transaction that adds the artifact version, by a run of the asset that
    trains it (`lakana_core.ml.service.MlModelService.commit_model`). Like the version, the row
    is never deleted while the artifact exists: a version deleted by hand or by
    `keep_versions` keeps its record, and the artifact version's `deleted_at` says it is gone.

    Every field but `runs_code` comes from the task's record after the server checked it
    (`lakana_core.ml.record.parse_model_record`); `inputs_json` and `restricted_json` come from
    the attempt's own query runs, never from the record. Nothing here is shown to a reader
    without the reader's filter (`lakana_core.ml.service`): a table is named only to a reader
    of it, and a row filter or column mask only to a reader who may see policies.
    """

    __tablename__ = "ml_model_versions"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    artifact_version_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("artifact_versions.id", ondelete="CASCADE"), unique=True
    )
    artifact_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tables.id", ondelete="CASCADE"), index=True
    )
    version: Mapped[int] = mapped_column(Integer)
    """The artifact version's number, kept here so a listing needs no join."""
    format: Mapped[str] = mapped_column(String(16))
    """One of `lakana_core.ml.formats.MODEL_FORMATS`."""
    runs_code: Mapped[bool] = mapped_column(Boolean)
    """Whether loading the file runs code it carries; from the format, never from a request."""
    library: Mapped[str | None] = mapped_column(String(128), nullable=True)
    library_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    model_class: Mapped[str | None] = mapped_column(String(255), nullable=True)
    features_json: Mapped[list] = mapped_column(JSON)
    """``[{"name", "type"}]``, in the order the model takes them."""
    training_json: Mapped[list] = mapped_column(JSON)
    """``[{"parameter", "spine", "time", "tables": [{"table", "key", "time", "columns"}]}]``."""
    inputs_json: Mapped[dict] = mapped_column(JSON)
    """``{parameter: {"name", "kind", "snapshots": {table: snapshot_id}, "version"}}`` for every
    input and training set the deployed asset declares; `snapshots` from the attempt's reads."""
    restricted_json: Mapped[list] = mapped_column(JSON)
    """The dotted tables on which a row filter or column mask applied to a training read."""
    params_json: Mapped[dict] = mapped_column(JSON)
    metrics_json: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime)
    params_snapshot_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, default=None)
    """The snapshot of ``<model>__params`` that added this version's params; ``0`` when it had
    none to add; `None` until written (`lakana_core.ml.tracking.write_tracking`)."""
    metrics_snapshot_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, default=None)
    """As `params_snapshot_id`, for ``<model>__metrics``. A version is *tracked* when both are
    set."""
    params_table_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True, default=None)
    """The table the version's params were written to, set with `params_snapshot_id`: the
    model's own ``<model>__params``, created empty or not."""
    metrics_table_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True, default=None)
    """As `params_table_id`, for ``<model>__metrics``."""
    tracking_due: Mapped[bool] = mapped_column(Boolean, default=True, server_default=false())
    """Whether this version's params and metrics are to be written to tables: true for every
    version stored now (the default); false only for a row that migration 0099 found, from a
    database built from unreleased sources, which is never written and answers `tracked: null`."""


_OPEN = text("replaced_at IS NULL")
"""The rows of `ml_model_pointers` that say where a pointer stands now."""


class MlModelPointer(Base):
    """One period of a named pointer to a model's version in one environment.

    A deploy of the repository that trains the model writes these from its `lakana.yaml`
    (`environments.<env>.models.pointers`) in the deploy's transaction
    (`lakana_core.ml.pointers.apply_pointers`): a pointer that is set or moved opens a row and
    closes the one before it (`replaced_at`, `replaced_by`); a pointer that is removed only
    closes its row. A row is never changed otherwise and never deleted while the artifact and
    the environment exist, so the rows of one pointer are its history. At most one row per
    artifact and pointer is open (`ix_ml_model_pointers_open`, a partial unique index).
    """

    __tablename__ = "ml_model_pointers"
    __table_args__ = (
        Index(
            "ix_ml_model_pointers_open",
            "artifact_id",
            "pointer",
            unique=True,
            sqlite_where=_OPEN,
            postgresql_where=_OPEN,
        ),
        Index("ix_ml_model_pointers_history", "artifact_id", "pointer", "set_at"),
        UniqueConstraint("artifact_id", "pointer", "seq"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    environment_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("environments.id", ondelete="CASCADE"), index=True
    )
    artifact_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tables.id", ondelete="CASCADE"))
    pointer: Mapped[str] = mapped_column(String(32))
    """The pointer's name, such as ``champion`` (`project_config.POINTER_PATTERN`)."""
    seq: Mapped[int] = mapped_column(Integer)
    """The period's place in the pointer's history: 1 for its first row, one more for each row
    after (written under the model's artifact lock). Times alone cannot order the rows: SQLite's
    clock has one-second resolution."""
    version: Mapped[int] = mapped_column(Integer)
    """The model version it names: a live version with a training record when it was set."""
    job_version_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    """The project version whose deploy set it; kept when that version is gone."""
    commit_sha: Mapped[str] = mapped_column(String(40))
    """That project version's commit."""
    deployed_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("principals.id", ondelete="SET NULL"), nullable=True
    )
    """Who ran the deploy; `None` once that principal is deleted."""
    set_at: Mapped[datetime] = mapped_column(UTCDateTime)
    replaced_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True, default=None)
    """When a later deploy moved or removed the pointer; `None` while it stands."""
    replaced_by: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True, default=None)
    """The project version whose deploy moved or removed it; `None` when an undeploy removed it."""
    replaced_by_principal: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("principals.id", ondelete="SET NULL"), nullable=True, default=None
    )
    """Who ran the deploy, rollback or undeploy that moved or removed it; `None` while it
    stands, once that principal is deleted, and for a row closed before migration 0101."""
