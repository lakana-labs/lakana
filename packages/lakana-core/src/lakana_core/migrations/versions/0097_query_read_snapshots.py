"""query_read_snapshots: a task's read keeps the snapshots it read (#13).

`query_runs.read_snapshots` holds, for a task's read that succeeded, the snapshot of every Iceberg
table it read, and `query_runs.restricted_tables` the tables a row filter or column mask of the
reader applied to. Both are null for every run from before: no snapshot was kept then.

Revision ID: 7a2d4f9c1e85
Revises: 5c1f8e2a7d64
Create Date: 2026-12-05 18:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "7a2d4f9c1e85"
down_revision: str | Sequence[str] | None = "5c1f8e2a7d64"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema.

    Adds the two nullable columns; nothing is filled in here.
    """
    with op.batch_alter_table("query_runs") as batch_op:
        batch_op.add_column(sa.Column("read_snapshots", sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column("restricted_tables", sa.JSON(), nullable=True))


def downgrade() -> None:
    """Downgrade schema.

    Drops both columns, and with them the snapshots the task reads since the upgrade kept; the
    release before neither writes nor reads them.
    """
    with op.batch_alter_table("query_runs") as batch_op:
        batch_op.drop_column("restricted_tables")
        batch_op.drop_column("read_snapshots")
