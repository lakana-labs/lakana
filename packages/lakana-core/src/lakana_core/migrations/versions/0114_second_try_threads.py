"""query_runs: whether a read was tried again with fewer threads.

Adds a column that may be empty and changes no row, so it takes no longer on a large table.

Revision ID: 9d2b6f40c8e1
Revises: 7a4f1d9e2c65
Create Date: 2026-12-30 10:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "9d2b6f40c8e1"
down_revision: str | Sequence[str] | None = "7a4f1d9e2c65"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema.

    Adds the column, empty for every row.
    """
    with op.batch_alter_table("query_runs") as batch:
        batch.add_column(sa.Column("second_try_threads", sa.Integer(), nullable=True))


def downgrade() -> None:
    """Downgrade schema.

    Drops the column; the previous release does not read it.
    """
    with op.batch_alter_table("query_runs") as batch:
        batch.drop_column("second_try_threads")
