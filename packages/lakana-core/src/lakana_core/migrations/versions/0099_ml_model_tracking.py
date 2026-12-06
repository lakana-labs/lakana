"""ml_model_tracking: where a model version's params and metrics went in SQL (#13).

`ml_model_versions` gains `params_snapshot_id` and `metrics_snapshot_id`: the snapshot of
``<model>__params`` and ``<model>__metrics`` that added the version's rows (``0`` when it had none
to add), null until the model commit has written them; `params_table_id` and `metrics_table_id`,
the tables written to; and `tracking_due`, true for a version whose rows are to be written.
Existing versions keep null in the four columns and get `tracking_due` false: they were stored
before their params and metrics went to tables, are never written, and their records still hold
both.

Revision ID: 3d8f1a6c9b27
Revises: 9e4b2c7a1f30
Create Date: 2026-12-06 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "3d8f1a6c9b27"
down_revision: str | Sequence[str] | None = "9e4b2c7a1f30"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema.

    Adds the four nullable columns, null in every existing row (not written), and
    `tracking_due`, false in every existing row (never to be written).
    """
    with op.batch_alter_table("ml_model_versions") as batch:
        batch.add_column(sa.Column("params_snapshot_id", sa.BigInteger(), nullable=True))
        batch.add_column(sa.Column("metrics_snapshot_id", sa.BigInteger(), nullable=True))
        batch.add_column(sa.Column("params_table_id", sa.Uuid(), nullable=True))
        batch.add_column(sa.Column("metrics_table_id", sa.Uuid(), nullable=True))
        batch.add_column(
            sa.Column("tracking_due", sa.Boolean(), nullable=False, server_default=sa.false())
        )


def downgrade() -> None:
    """Downgrade schema.

    Drops the five columns. The tables of params and metrics stay, as ordinary tables the
    release before can read; that release does not write them.
    """
    with op.batch_alter_table("ml_model_versions") as batch:
        batch.drop_column("tracking_due")
        batch.drop_column("metrics_table_id")
        batch.drop_column("params_table_id")
        batch.drop_column("metrics_snapshot_id")
        batch.drop_column("params_snapshot_id")
