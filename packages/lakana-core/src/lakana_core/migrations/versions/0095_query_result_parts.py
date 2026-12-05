"""query_result_parts: a task's read may store its result in parts (#22).

`query_runs.batch_rows` is the rows of one part a task asked for, and `query_runs.result_parts`
how many parts the worker stored. Both are null for every run from before: each of them stored its
result whole.

Revision ID: 3c5e8a1f0d27
Revises: 9e6b1d3f8a72
Create Date: 2026-12-05 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "3c5e8a1f0d27"
down_revision: str | Sequence[str] | None = "9e6b1d3f8a72"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema.

    Adds the two nullable columns; nothing is filled in here.
    """
    with op.batch_alter_table("query_runs") as batch_op:
        batch_op.add_column(sa.Column("batch_rows", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("result_parts", sa.Integer(), nullable=True))


def downgrade() -> None:
    """Downgrade schema.

    Drops both columns. A task's parts live only while the task runs (the worker removes them
    once it is over), so a downgrade with the workers stopped finds none to lose.
    """
    with op.batch_alter_table("query_runs") as batch_op:
        batch_op.drop_column("result_parts")
        batch_op.drop_column("batch_rows")
