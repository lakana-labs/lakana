"""ml_ab_test_runs: the order the worker recorded the group sizes in (#859).

`seq` numbers the recordings: every row of one recording (one task run, one row per arm) gets
the same number, and a later recording a larger one. Times alone cannot order them: SQLite's
clock has one-second resolution, so two runs recorded in one second write equal times, and the
ids are random. Existing rows are numbered by `recorded_at`, then by task run. The index the
reads page by moves from `recorded_at` to `seq`.

Revision ID: 2d6f9a3c7e41
Revises: 8e1c4b7d2a90
Create Date: 2026-12-11 18:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "2d6f9a3c7e41"
down_revision: str | Sequence[str] | None = "8e1c4b7d2a90"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema.

    Adds `seq`, numbers the existing recordings, makes it required and indexes it. A recording
    is a task run's rows, numbered by when it was recorded. Recordings stored within one second
    (SQLite's clock has one-second resolution) are numbered in task run id order: arbitrary, as
    the ids are random, but stable, and each recording keeps one number for all its arms.
    """
    with op.batch_alter_table("ml_ab_test_runs") as batch:
        batch.add_column(sa.Column("seq", sa.Integer(), nullable=True))
    conn = op.get_bind()
    recordings = conn.execute(
        sa.text(
            "SELECT task_run_id, MIN(recorded_at) AS at FROM ml_ab_test_runs"
            " GROUP BY task_run_id ORDER BY at, task_run_id"
        )
    ).all()
    for number, (task_run_id, _) in enumerate(recordings, start=1):
        conn.execute(
            sa.text("UPDATE ml_ab_test_runs SET seq = :seq WHERE task_run_id = :task_run_id"),
            {"seq": number, "task_run_id": task_run_id},
        )
    with op.batch_alter_table("ml_ab_test_runs") as batch:
        batch.alter_column("seq", existing_type=sa.Integer(), nullable=False)
        batch.drop_index("ix_ml_ab_test_runs_ab_test_id_recorded_at_id")
        batch.create_index("ix_ml_ab_test_runs_ab_test_id_seq_id", ["ab_test_id", "seq", "id"])
        batch.create_index("ix_ml_ab_test_runs_seq", ["seq"])


def downgrade() -> None:
    """Downgrade schema.

    Drops `seq` and its indexes and restores the index by time; the reads then order by time.
    """
    with op.batch_alter_table("ml_ab_test_runs") as batch:
        batch.drop_index("ix_ml_ab_test_runs_seq")
        batch.drop_index("ix_ml_ab_test_runs_ab_test_id_seq_id")
        batch.create_index(
            "ix_ml_ab_test_runs_ab_test_id_recorded_at_id", ["ab_test_id", "recorded_at", "id"]
        )
        batch.drop_column("seq")
