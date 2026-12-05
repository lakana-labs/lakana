"""ml_model_versions: a model version's training record (#13).

`ml_model_versions` holds one row per version of an artifact that is a model: its format, whether
loading it runs code, its features, training sets, the snapshots its inputs were read at, the
tables a policy applied to, its params and its metrics. The table starts empty: no artifact
version from before is a model.

Revision ID: 9e4b2c7a1f30
Revises: 7a2d4f9c1e85
Create Date: 2026-12-05 21:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "9e4b2c7a1f30"
down_revision: str | Sequence[str] | None = "7a2d4f9c1e85"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema.

    Adds the empty table, unique on its artifact version, with an index on its artifact.
    """
    op.create_table(
        "ml_model_versions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("artifact_version_id", sa.Uuid(), nullable=False),
        sa.Column("artifact_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("format", sa.String(length=16), nullable=False),
        sa.Column("runs_code", sa.Boolean(), nullable=False),
        sa.Column("library", sa.String(length=128), nullable=True),
        sa.Column("library_version", sa.String(length=64), nullable=True),
        sa.Column("model_class", sa.String(length=255), nullable=True),
        sa.Column("features_json", sa.JSON(), nullable=False),
        sa.Column("training_json", sa.JSON(), nullable=False),
        sa.Column("inputs_json", sa.JSON(), nullable=False),
        sa.Column("restricted_json", sa.JSON(), nullable=False),
        sa.Column("params_json", sa.JSON(), nullable=False),
        sa.Column("metrics_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["artifact_version_id"],
            ["artifact_versions.id"],
            name="fk_ml_model_versions_artifact_version_id_artifact_versions",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["artifact_id"],
            ["tables.id"],
            name="fk_ml_model_versions_artifact_id_tables",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_ml_model_versions"),
        sa.UniqueConstraint("artifact_version_id", name="uq_ml_model_versions_artifact_version_id"),
    )
    op.create_index("ix_ml_model_versions_artifact_id", "ml_model_versions", ["artifact_id"])


def downgrade() -> None:
    """Downgrade schema.

    Drops the table, and with it every model version's record; the artifact versions stay, as
    plain versions the release before can read and download.
    """
    op.drop_table("ml_model_versions")
