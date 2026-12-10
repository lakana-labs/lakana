"""drift_profiles and tables.drift_config: the profiles of drift (#341).

- `tables.drift_config`: what the `drift:` of the asset that builds a table says, written by each
  deploy (`NULL` for no drift).
- `drift_profiles`: one row per profile of a read, due, done or failed. A due row is the queue a
  worker takes the profiles to compute from; a done row holds the profile.

Both start empty: a table opts in with its next deploy, and its first profile comes with the
write after it.

Revision ID: f7a7ba727ea7
Revises: 7e2b9d4c1a35
Create Date: 2026-12-10 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f7a7ba727ea7"
down_revision: str | Sequence[str] | None = "7e2b9d4c1a35"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("tables") as batch:
        batch.add_column(sa.Column("drift_config", sa.JSON(), nullable=True))
    op.create_table(
        "drift_profiles",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("environment_id", sa.Uuid(), nullable=False),
        sa.Column("subject", sa.String(length=16), nullable=False),
        sa.Column("table_id", sa.Uuid(), nullable=False),
        sa.Column("snapshot_id", sa.BigInteger(), nullable=True),
        sa.Column("sequence_number", sa.BigInteger(), nullable=True),
        sa.Column("model_version_id", sa.Uuid(), nullable=True),
        sa.Column("run_id", sa.Uuid(), nullable=True),
        sa.Column("task_run_id", sa.Uuid(), nullable=True),
        sa.Column("parameter", sa.String(length=1024), nullable=True),
        sa.Column("segment", sa.JSON(), nullable=True),
        sa.Column("read", sa.JSON(), nullable=True),
        sa.Column("state", sa.String(length=8), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reference", sa.Boolean(), nullable=False),
        sa.Column("profile", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("done_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["environment_id"],
            ["environments.id"],
            name=op.f("fk_drift_profiles_environment_id_environments"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["table_id"],
            ["tables.id"],
            name=op.f("fk_drift_profiles_table_id_tables"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["model_version_id"],
            ["ml_model_versions.id"],
            name=op.f("fk_drift_profiles_model_version_id_ml_model_versions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_drift_profiles")),
    )
    op.create_index(
        "ix_drift_profiles_state_created_at", "drift_profiles", ["state", "created_at"]
    )
    op.create_index(
        "ix_drift_profiles_table_id_subject_created_at",
        "drift_profiles",
        ["table_id", "subject", "created_at"],
    )
    op.create_index(
        "ix_drift_profiles_model_version_id_subject",
        "drift_profiles",
        ["model_version_id", "subject"],
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("ix_drift_profiles_model_version_id_subject", table_name="drift_profiles")
    op.drop_index("ix_drift_profiles_table_id_subject_created_at", table_name="drift_profiles")
    op.drop_index("ix_drift_profiles_state_created_at", table_name="drift_profiles")
    op.drop_table("drift_profiles")
    with op.batch_alter_table("tables") as batch:
        batch.drop_column("drift_config")
