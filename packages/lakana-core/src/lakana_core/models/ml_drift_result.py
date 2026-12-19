"""How a model version drifted in one scoring run: a row per asset and column (#341)."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import JSON, ForeignKey, Index, Integer, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from lakana_core.models.base import Base, UTCDateTime


class MlDriftResult(Base):
    """How one column of a model version's scoring run compares with what it is judged against.

    A scoring run's worker judges each version it scored (`lakana_core.drift.model_drift`):
    every feature of a scoring set against the version's training profile (kind ``feature``),
    and every prediction column a scoring asset's `drift:` names against the version's first run
    or its previous one (kind ``prediction``), per segment of ``by:``. The row links the version,
    the run and the snapshots of the data it judged, and is never changed; the health sweep
    deletes rows older than the kept period (`lakana_core.catalog.health_sweep`).

    Attributes
    ----------
    id : uuid.UUID
        Unique identifier.
    environment_id : uuid.UUID
        The environment; the rows go with it.
    artifact_id : uuid.UUID
        The model's catalog row; the rows go with it.
    model_version_id : uuid.UUID
        The version's training record; the rows go with it.
    version : int
        The version's number, kept so a listing needs no join.
    pointer : str or None
        The pointer the run scored the version through (``champion``), when it recorded one.
    run_id : uuid.UUID
        The scoring run.
    task_run_id : uuid.UUID
        The scoring asset's task run.
    table_id : uuid.UUID or None
        The scoring asset's catalog row, the table it writes or its artifact: each scoring
        asset's results are its own, and a prediction column is compared with the same asset's
        earlier runs. Set on every result: an asset whose row is gone when its attempt is
        recorded is not judged, since results filed under no asset would share one key.
    scoring_set : str or None
        The scoring set's parameter, for a ``feature`` result: an asset may read several.
        `None` for a ``prediction`` result.
    kind : str
        ``feature`` or ``prediction``.
    column_name : str
        The feature or the prediction column.
    segment : dict or None
        The segment's values (``{"horizon": 3}``) of a prediction column split by ``by:``.
    state : str
        ``ok``, ``fired``, ``no_history`` or ``no_metrics`` (with ``observed.reason``).
    observed : dict or None
        The new values and the measure (`lakana_core.drift.measures.Judgement.observed`).
    band : dict or None
        The usual values and the threshold (`Judgement.band`), with ``reference``.
    snapshots : dict
        ``{table: snapshot_id}``: the snapshots the scoring set's read or the prediction write
        used.
    profile_id : uuid.UUID or None
        The profile judged (`DriftProfile`); `None` when nothing was profiled.
    reference_profile_id : uuid.UUID or None
        The profile it was compared with: the training profile, or an earlier run's.
    observed_at : datetime.datetime
        When it was judged, by the database's clock.
    """

    __tablename__ = "ml_drift_results"
    __table_args__ = (
        # A model's results, newest first, paged.
        Index("ix_ml_drift_results_artifact_id_observed_at_id", "artifact_id", "observed_at", "id"),
        # A version's results of one column: the previous one, for the once-per-firing rule.
        Index(
            "ix_ml_drift_results_version_kind_column_observed_at",
            "model_version_id",
            "kind",
            "column_name",
            "observed_at",
        ),
        # A table's results, for its cascading delete.
        Index("ix_ml_drift_results_table_id", "table_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    environment_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("environments.id", ondelete="CASCADE")
    )
    artifact_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tables.id", ondelete="CASCADE"))
    model_version_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("ml_model_versions.id", ondelete="CASCADE")
    )
    version: Mapped[int] = mapped_column(Integer)
    pointer: Mapped[str | None] = mapped_column(String(32), nullable=True)
    run_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    task_run_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    table_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("tables.id", ondelete="CASCADE"), nullable=True
    )
    scoring_set: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    kind: Mapped[str] = mapped_column(String(16))
    column_name: Mapped[str] = mapped_column(String(1024))
    segment: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    state: Mapped[str] = mapped_column(String(16))
    observed: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    band: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    snapshots: Mapped[dict[str, Any]] = mapped_column(JSON)
    profile_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    reference_profile_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    observed_at: Mapped[datetime] = mapped_column(UTCDateTime)
