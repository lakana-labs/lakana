"""ml_model_pointers: the order of a pointer's periods, and who ended each (#858).

A pointer's history is read from its rows. Two columns make that exact:

- `seq`, the period's place in the pointer's history (1, 2, ...), unique per model and pointer.
  Times alone cannot order the rows: SQLite's clock has one-second resolution, so two deploys in
  one second write equal times. Existing rows are numbered by `set_at`, then a closed row before
  the open one, then by `replaced_at`, then `id`: of two rows set in one second, the one already
  replaced came first.
- `replaced_by_principal`, who ran the deploy, rollback or undeploy that moved or removed the
  pointer: a removal opens no row whose `deployed_by` would say it. Rows closed before keep null;
  the audit event `MODEL_POINTER_MOVED` of that move names the principal.

Revision ID: 7e2b9d4c1a35
Revises: c419648d1da8
Create Date: 2026-12-08 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "7e2b9d4c1a35"
down_revision: str | Sequence[str] | None = "c419648d1da8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema.

    Adds both columns, numbers the existing rows of each model's pointer, then makes `seq`
    required and unique per model and pointer.
    """
    with op.batch_alter_table("ml_model_pointers") as batch:
        batch.add_column(sa.Column("seq", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("replaced_by_principal", sa.Uuid(), nullable=True))
    conn = op.get_bind()
    rows = conn.execute(
        sa.text(
            "SELECT id, artifact_id, pointer FROM ml_model_pointers"
            " ORDER BY artifact_id, pointer, set_at, replaced_at IS NULL, replaced_at, id"
        )
    ).all()
    counts: dict[tuple[object, str], int] = {}
    for row_id, artifact_id, pointer in rows:
        number = counts.get((artifact_id, pointer), 0) + 1
        counts[artifact_id, pointer] = number
        conn.execute(
            sa.text("UPDATE ml_model_pointers SET seq = :seq WHERE id = :id"),
            {"seq": number, "id": row_id},
        )
    with op.batch_alter_table("ml_model_pointers") as batch:
        batch.alter_column("seq", existing_type=sa.Integer(), nullable=False)
        batch.create_unique_constraint(
            "uq_ml_model_pointers_artifact_id_pointer_seq", ["artifact_id", "pointer", "seq"]
        )
        batch.create_foreign_key(
            "fk_ml_model_pointers_replaced_by_principal_principals",
            "principals",
            ["replaced_by_principal"],
            ["id"],
            ondelete="SET NULL",
        )


def downgrade() -> None:
    """Downgrade schema.

    Drops both columns; the history is then read by time again, and a removal names nobody.
    """
    with op.batch_alter_table("ml_model_pointers") as batch:
        batch.drop_constraint(
            "fk_ml_model_pointers_replaced_by_principal_principals", type_="foreignkey"
        )
        batch.drop_constraint("uq_ml_model_pointers_artifact_id_pointer_seq", type_="unique")
        batch.drop_column("replaced_by_principal")
        batch.drop_column("seq")
