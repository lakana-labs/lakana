"""table_uploads: a table write sent in parts and committed once (#22).

`table_uploads` holds each staged write: the table and mode it was begun for, who began it and,
for a task, which attempt, how many parts and rows it has, when it expires, and, once committed,
what the commit wrote (so a repeated commit returns the same result). The parts themselves are
files under ``_artifacts/table-uploads/<id>/`` in the environment's storage. The table starts
empty.

Revision ID: 5c1f8e2a7d64
Revises: 3c5e8a1f0d27
Create Date: 2026-12-05 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "5c1f8e2a7d64"
down_revision: str | Sequence[str] | None = "3c5e8a1f0d27"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema.

    Adds the empty table and an index for each foreign key and for the expiry the sweep reads.
    """
    op.create_table(
        "table_uploads",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("table_id", sa.Uuid(), nullable=True),
        sa.Column("environment_id", sa.Uuid(), nullable=False),
        sa.Column("table_name", sa.Text(), nullable=False),
        sa.Column("principal_id", sa.Uuid(), nullable=False),
        sa.Column("write", sa.String(length=16), nullable=False),
        sa.Column("expected_snapshot_id", sa.String(length=64), nullable=True),
        sa.Column("evolve_schema", sa.Boolean(), nullable=False),
        sa.Column("sources_json", sa.JSON(), nullable=False),
        sa.Column("break_glass_reason", sa.Text(), nullable=True),
        sa.Column("task_run_id", sa.Uuid(), nullable=True),
        sa.Column("claim", sa.Integer(), nullable=True),
        sa.Column("schema_ipc", sa.LargeBinary(), nullable=True),
        sa.Column("parts", sa.Integer(), nullable=False),
        sa.Column("rows", sa.BigInteger(), nullable=False),
        sa.Column("last_part_rows", sa.BigInteger(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("committed_snapshot_id", sa.BigInteger(), nullable=True),
        sa.Column("committed_rows", sa.BigInteger(), nullable=True),
        sa.Column("committed_files", sa.Integer(), nullable=True),
        sa.Column("committed_schema_diff", sa.JSON(), nullable=True),
        sa.Column("committed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("commit_unknown", sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(["table_id"], ["tables.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["environment_id"], ["environments.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["principal_id"], ["principals.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["task_run_id"], ["task_runs.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_table_uploads_table_id", "table_uploads", ["table_id"])
    op.create_index("ix_table_uploads_environment_id", "table_uploads", ["environment_id"])
    op.create_index(
        "ix_table_uploads_principal_id_expires_at", "table_uploads", ["principal_id", "expires_at"]
    )
    op.create_index("ix_table_uploads_task_run_id", "table_uploads", ["task_run_id"])
    op.create_index("ix_table_uploads_expires_at", "table_uploads", ["expires_at"])


def downgrade() -> None:
    """Downgrade schema.

    Drops the table; the release before has no staged write to finish.
    """
    op.drop_table("table_uploads")
