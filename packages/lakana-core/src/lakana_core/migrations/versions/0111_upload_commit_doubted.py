"""table_uploads: when somebody doubted that an upload's commit still runs.

`table_uploads.commit_doubted_at` is the sign of life of a commit that has no result yet: whoever
sends it again sets it, and the server that runs it clears it. Left standing, it shows that the
server was stopped in the middle.

Adds a column that may be empty and changes no row.

Revision ID: 8d41f0c6b2e7
Revises: 5e0b7d2c94a1
Create Date: 2026-12-28 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "8d41f0c6b2e7"
down_revision: str | Sequence[str] | None = "5e0b7d2c94a1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema.

    Adds the column, empty for every row.
    """
    with op.batch_alter_table("table_uploads") as batch:
        batch.add_column(sa.Column("commit_doubted_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    """Downgrade schema.

    Drops the column; the previous release does not read it.
    """
    with op.batch_alter_table("table_uploads") as batch:
        batch.drop_column("commit_doubted_at")
