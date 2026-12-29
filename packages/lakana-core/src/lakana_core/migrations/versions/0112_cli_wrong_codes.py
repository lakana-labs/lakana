"""cli_wrong_codes: the wrong user codes of `lakana login --device`, counted for all servers.

Adds an empty table and changes no row. Each server counted in its own memory before; a downgrade
drops the table, and the previous release counts there again.

Revision ID: 3c9e5a71d4b8
Revises: 8d41f0c6b2e7
Create Date: 2026-12-28 19:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "3c9e5a71d4b8"
down_revision: str | Sequence[str] | None = "8d41f0c6b2e7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema.

    Creates the table with its indexes.
    """
    op.create_table(
        "cli_wrong_codes",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("principal_id", sa.Uuid(), nullable=False),
        sa.Column("typed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["principal_id"],
            ["principals.id"],
            name=op.f("fk_cli_wrong_codes_principal_id_principals"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_cli_wrong_codes")),
    )
    op.create_index(
        "ix_cli_wrong_codes_principal_id_typed_at", "cli_wrong_codes", ["principal_id", "typed_at"]
    )
    op.create_index(op.f("ix_cli_wrong_codes_typed_at"), "cli_wrong_codes", ["typed_at"])


def downgrade() -> None:
    """Downgrade schema.

    Drops the table.
    """
    op.drop_table("cli_wrong_codes")
