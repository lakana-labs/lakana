"""ml_drift_results and notification_deliveries.ml_drift_result_id: model drift (#341).

- `ml_drift_results`: one row per model version, scoring run, scoring asset, scoring set, kind
  (``feature`` or ``prediction``), column and segment: how the run's data compares with the
  version's training data or its earlier predictions, and the snapshots it read.
- `notification_deliveries.ml_drift_result_id`: the fired result a ``drift`` message tells of,
  unique per job.

Both start empty: a version's training profile comes with its next training, and its results
with the scoring runs after it.

Revision ID: 3c5e8d1f0b6a
Revises: f7a7ba727ea7
Create Date: 2026-12-10 18:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "3c5e8d1f0b6a"
down_revision: str | Sequence[str] | None = "f7a7ba727ea7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "ml_drift_results",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("environment_id", sa.Uuid(), nullable=False),
        sa.Column("artifact_id", sa.Uuid(), nullable=False),
        sa.Column("model_version_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("pointer", sa.String(length=32), nullable=True),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("task_run_id", sa.Uuid(), nullable=False),
        sa.Column("table_id", sa.Uuid(), nullable=True),
        sa.Column("scoring_set", sa.String(length=1024), nullable=True),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("column_name", sa.String(length=1024), nullable=False),
        sa.Column("segment", sa.JSON(), nullable=True),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("observed", sa.JSON(), nullable=True),
        sa.Column("band", sa.JSON(), nullable=True),
        sa.Column("snapshots", sa.JSON(), nullable=False),
        sa.Column("profile_id", sa.Uuid(), nullable=True),
        sa.Column("reference_profile_id", sa.Uuid(), nullable=True),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["environment_id"],
            ["environments.id"],
            name=op.f("fk_ml_drift_results_environment_id_environments"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["artifact_id"],
            ["tables.id"],
            name=op.f("fk_ml_drift_results_artifact_id_tables"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["table_id"],
            ["tables.id"],
            name=op.f("fk_ml_drift_results_table_id_tables"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["model_version_id"],
            ["ml_model_versions.id"],
            name=op.f("fk_ml_drift_results_model_version_id_ml_model_versions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ml_drift_results")),
    )
    op.create_index(
        "ix_ml_drift_results_artifact_id_observed_at_id",
        "ml_drift_results",
        ["artifact_id", "observed_at", "id"],
    )
    op.create_index(
        "ix_ml_drift_results_version_kind_column_observed_at",
        "ml_drift_results",
        ["model_version_id", "kind", "column_name", "observed_at"],
    )
    op.create_index("ix_ml_drift_results_table_id", "ml_drift_results", ["table_id"])
    with op.batch_alter_table("notification_deliveries") as batch_op:
        batch_op.add_column(sa.Column("ml_drift_result_id", sa.Uuid(), nullable=True))
        batch_op.create_foreign_key(
            op.f("fk_notification_deliveries_ml_drift_result_id_ml_drift_results"),
            "ml_drift_results",
            ["ml_drift_result_id"],
            ["id"],
            ondelete="CASCADE",
        )
        batch_op.create_unique_constraint(
            op.f("uq_notification_deliveries_ml_drift_result_id_job"),
            ["ml_drift_result_id", "job"],
        )


def downgrade() -> None:
    """Downgrade schema."""
    op.execute(sa.text("DELETE FROM notification_deliveries WHERE ml_drift_result_id IS NOT NULL"))
    with op.batch_alter_table("notification_deliveries") as batch_op:
        batch_op.drop_constraint(
            op.f("uq_notification_deliveries_ml_drift_result_id_job"), type_="unique"
        )
        batch_op.drop_constraint(
            op.f("fk_notification_deliveries_ml_drift_result_id_ml_drift_results"),
            type_="foreignkey",
        )
        batch_op.drop_column("ml_drift_result_id")
    op.drop_index("ix_ml_drift_results_table_id", table_name="ml_drift_results")
    op.drop_index(
        "ix_ml_drift_results_version_kind_column_observed_at",
        table_name="ml_drift_results",
    )
    op.drop_index("ix_ml_drift_results_artifact_id_observed_at_id", table_name="ml_drift_results")
    op.drop_table("ml_drift_results")
