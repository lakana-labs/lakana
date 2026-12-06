"""The record of a model version: one row per version of an artifact that is a model."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import JSON, BigInteger, Boolean, ForeignKey, Integer, String, Uuid, false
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
