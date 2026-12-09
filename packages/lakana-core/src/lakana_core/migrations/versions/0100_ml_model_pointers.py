"""ml_model_pointers: named pointers to model versions, with their history (#858).

`ml_model_pointers` holds one row per pointer and period: the model version a pointer named in
an environment, the deploy that set it (project version, commit, principal) and when a later
deploy replaced it. At most one row per model and pointer is open (`replaced_at` null), by a
partial unique index. `deploy_runs` gains `pointer_moves_json`, the moves a deploy made or a dry
run would make. The table starts empty and existing runs keep null: no pointer existed before.

Revision ID: c419648d1da8
Revises: 3d8f1a6c9b27
Create Date: 2026-12-07 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c419648d1da8"
down_revision: str | Sequence[str] | None = "3d8f1a6c9b27"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OPEN = sa.text("replaced_at IS NULL")


def upgrade() -> None:
    """Upgrade schema.

    Adds the empty table with its open-pointer and history indexes, and the nullable column on
    `deploy_runs`.
    """
    op.create_table(
        "ml_model_pointers",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("environment_id", sa.Uuid(), nullable=False),
        sa.Column("artifact_id", sa.Uuid(), nullable=False),
        sa.Column("pointer", sa.String(length=32), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("job_version_id", sa.Uuid(), nullable=False),
        sa.Column("commit_sha", sa.String(length=40), nullable=False),
        sa.Column("deployed_by", sa.Uuid(), nullable=True),
        sa.Column("set_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("replaced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("replaced_by", sa.Uuid(), nullable=True),
        sa.ForeignKeyConstraint(
            ["environment_id"],
            ["environments.id"],
            name="fk_ml_model_pointers_environment_id_environments",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["artifact_id"],
            ["tables.id"],
            name="fk_ml_model_pointers_artifact_id_tables",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["deployed_by"],
            ["principals.id"],
            name="fk_ml_model_pointers_deployed_by_principals",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_ml_model_pointers"),
    )
    op.create_index("ix_ml_model_pointers_environment_id", "ml_model_pointers", ["environment_id"])
    op.create_index(
        "ix_ml_model_pointers_open",
        "ml_model_pointers",
        ["artifact_id", "pointer"],
        unique=True,
        sqlite_where=_OPEN,
        postgresql_where=_OPEN,
    )
    op.create_index(
        "ix_ml_model_pointers_history", "ml_model_pointers", ["artifact_id", "pointer", "set_at"]
    )
    with op.batch_alter_table("deploy_runs") as batch:
        batch.add_column(sa.Column("pointer_moves_json", sa.JSON(), nullable=True))


def downgrade() -> None:
    """Downgrade schema.

    Drops the column and the table, and with it every pointer and its history; the model
    versions stay, and the release before neither reads nor protects pointers.
    """
    with op.batch_alter_table("deploy_runs") as batch:
        batch.drop_column("pointer_moves_json")
    op.drop_table("ml_model_pointers")
