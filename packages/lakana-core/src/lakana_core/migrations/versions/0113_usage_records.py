"""usage_work, usage_storage, tables: what the instance used, per day.

Adds two empty tables and two columns of `tables` that may be empty, and changes no row. Records
begin with the first worker of this release; nothing is filled in for earlier days. A downgrade
drops the tables, and the records with them.

Revision ID: 7a4f1d9e2c65
Revises: 3c9e5a71d4b8
Create Date: 2026-12-28 22:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "7a4f1d9e2c65"
down_revision: str | Sequence[str] | None = "3c9e5a71d4b8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema.

    Creates the two tables with their indexes and adds the columns, empty for every row.
    """
    op.create_table(
        "usage_work",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("worker_id", sa.String(255), nullable=True),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("environment_id", sa.Uuid(), nullable=True),
        sa.Column("repository_id", sa.Uuid(), nullable=True),
        sa.Column("name", sa.String(1280), nullable=True),
        sa.Column("worker_seconds", sa.Double(), nullable=False),
        sa.Column("failed_worker_seconds", sa.Double(), nullable=False),
        sa.Column("cpu_seconds", sa.Double(), nullable=True),
        sa.Column("memory_gib_seconds", sa.Double(), nullable=True),
        sa.Column("bytes_read", sa.BigInteger(), nullable=True),
        sa.ForeignKeyConstraint(
            ["environment_id"],
            ["environments.id"],
            name=op.f("fk_usage_work_environment_id_environments"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["repository_id"],
            ["repositories.id"],
            name=op.f("fk_usage_work_repository_id_repositories"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_usage_work")),
    )
    op.create_index(op.f("ix_usage_work_day"), "usage_work", ["day"])
    op.create_index(op.f("ix_usage_work_environment_id"), "usage_work", ["environment_id"])
    op.create_index(op.f("ix_usage_work_repository_id"), "usage_work", ["repository_id"])
    op.create_table(
        "usage_storage",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("environment_id", sa.Uuid(), nullable=False),
        sa.Column("repository_id", sa.Uuid(), nullable=True),
        sa.Column("table_id", sa.Uuid(), nullable=True),
        sa.Column("name", sa.String(1280), nullable=True),
        sa.Column("live_bytes", sa.BigInteger(), nullable=True),
        sa.Column("history_bytes", sa.BigInteger(), nullable=True),
        sa.Column("bytes_written", sa.BigInteger(), nullable=True),
        sa.Column("written_total", sa.BigInteger(), nullable=True),
        sa.ForeignKeyConstraint(
            ["environment_id"],
            ["environments.id"],
            name=op.f("fk_usage_storage_environment_id_environments"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["repository_id"],
            ["repositories.id"],
            name=op.f("fk_usage_storage_repository_id_repositories"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_usage_storage")),
    )
    op.create_index(op.f("ix_usage_storage_day"), "usage_storage", ["day"])
    op.create_index(op.f("ix_usage_storage_environment_id"), "usage_storage", ["environment_id"])
    op.create_index(op.f("ix_usage_storage_repository_id"), "usage_storage", ["repository_id"])
    with op.batch_alter_table("tables") as batch:
        batch.add_column(sa.Column("history_bytes", sa.BigInteger(), nullable=True))
        batch.add_column(sa.Column("bytes_written_total", sa.BigInteger(), nullable=True))


def downgrade() -> None:
    """Downgrade schema.

    Drops the columns and the tables; the previous release does not read them.
    """
    with op.batch_alter_table("tables") as batch:
        batch.drop_column("bytes_written_total")
        batch.drop_column("history_bytes")
    op.drop_table("usage_storage")
    op.drop_table("usage_work")
