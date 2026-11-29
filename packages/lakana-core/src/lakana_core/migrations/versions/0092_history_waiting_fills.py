"""history_waiting_fills: the open versions that wait for a first value of an added column (#426).

A run that adds a column to a history table fills the open versions it has a value for in place
and stores, per added column, the surrogate keys of the open versions it left without one. A later
run fills those in place too, the first time it sees a value. The table is new and empty; no
history table has an added column before this release.

Revision ID: 9e2c5a7d1b40
Revises: 4b8d2f6a1c93
Create Date: 2026-11-29 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "9e2c5a7d1b40"
down_revision: str | Sequence[str] | None = "4b8d2f6a1c93"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema.

    Creates `history_waiting_fills`, keyed by table and field id; its rows go with the table.
    """
    op.create_table(
        "history_waiting_fills",
        sa.Column("table_id", sa.Uuid(), nullable=False),
        sa.Column("field_id", sa.Integer(), nullable=False),
        sa.Column("surrogate_keys", sa.LargeBinary(), nullable=False),
        sa.ForeignKeyConstraint(
            ["table_id"],
            ["tables.id"],
            name=op.f("fk_history_waiting_fills_table_id_tables"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("table_id", "field_id", name=op.f("pk_history_waiting_fills")),
    )


def downgrade() -> None:
    """Downgrade schema.

    Drops `history_waiting_fills`. The release before refuses a run that adds a column; a table
    that already has one keeps it, and a first value for a version that waited then opens a new
    version instead of filling it in place.
    """
    op.drop_table("history_waiting_fills")
