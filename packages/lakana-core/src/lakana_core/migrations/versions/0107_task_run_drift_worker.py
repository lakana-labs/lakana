"""task_runs: the worker that profiles the drift a task queued, right after it (#1069).

`drift_worker` names the worker that profiles the drift markers a task's writes queued, from the
task's success until that worker is done with them. The scheduler ends a run as soon as its tasks
have ended, so a run can be finished while its drift is still being judged; a reader of the run
counts the markers such a worker still holds (`drift_due`) and waits for them. Existing rows get
null: their markers, if any are left, belong to the sweep.

Revision ID: 5b8e2f1a9c63
Revises: 2d6f9a3c7e41
Create Date: 2026-12-11 21:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "5b8e2f1a9c63"
down_revision: str | Sequence[str] | None = "2d6f9a3c7e41"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema.

    Adds the nullable `drift_worker`; nothing is filled.
    """
    with op.batch_alter_table("task_runs") as batch:
        batch.add_column(sa.Column("drift_worker", sa.String(length=255), nullable=True))


def downgrade() -> None:
    """Downgrade schema.

    Drops `drift_worker`; a run's reader then no longer waits for drift.
    """
    with op.batch_alter_table("task_runs") as batch:
        batch.drop_column("drift_worker")
