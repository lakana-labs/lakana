"""ml_model_tracking: where a model version's params and metrics went in SQL (#13).

`ml_model_versions` gains `params_snapshot_id` and `metrics_snapshot_id`: the snapshot of
``<model>__params`` and ``<model>__metrics`` that added the version's rows (``0`` when it had none
to add), null until the model commit has written them. Existing versions keep null: they were
stored before their params and metrics went to tables, and their records still hold both.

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

    Adds the two nullable columns; every existing row keeps null (not written).
    """
    with op.batch_alter_table("ml_model_versions") as batch:
        batch.add_column(sa.Column("params_snapshot_id", sa.BigInteger(), nullable=True))
        batch.add_column(sa.Column("metrics_snapshot_id", sa.BigInteger(), nullable=True))


def downgrade() -> None:
    """Downgrade schema.

    Drops the two columns. The tables of params and metrics stay, as ordinary tables the
    release before can read; that release does not write them.
    """
    with op.batch_alter_table("ml_model_versions") as batch:
        batch.drop_column("metrics_snapshot_id")
        batch.drop_column("params_snapshot_id")
