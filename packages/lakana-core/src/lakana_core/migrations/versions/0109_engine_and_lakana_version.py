"""query_runs, task_attempts: the versions of the query engine and of Lakana (#982).

Adds columns that may be empty and changes no row, so it takes no longer on a large table. Rows
from before stay empty: nobody recorded what ran them.

Revision ID: c3a7e5d19b64
Revises: 7e1c4b9d2a58
Create Date: 2026-12-25 10:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c3a7e5d19b64"
down_revision: str | Sequence[str] | None = "7e1c4b9d2a58"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLES = ("query_runs", "task_attempts")
"""In the order a task's end locks them, so that the change waits for one and never deadlocks."""
_COLUMNS = ("engine_version", "lakana_version")


def upgrade() -> None:
    """Upgrade schema.

    Adds the two columns to both tables, empty for every row.
    """
    for table in _TABLES:
        with op.batch_alter_table(table) as batch:
            for name in _COLUMNS:
                batch.add_column(sa.Column(name, sa.String(64), nullable=True))


def downgrade() -> None:
    """Downgrade schema.

    Drops the columns; the previous release does not read them.
    """
    for table in _TABLES:
        with op.batch_alter_table(table) as batch:
            for name in reversed(_COLUMNS):
                batch.drop_column(name)
