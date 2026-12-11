"""ml_ab_test_runs: the group sizes of each scoring run of an A/B test (#859).

One row per scoring run and arm: the test period that stood when the run was created, the run, its
task run, the prediction table, the arm, and how many distinct entities and rows the run acted on
in that arm, as the task reported them. The table starts empty: no run split before.

Revision ID: 8e1c4b7d2a90
Revises: 3c5e8d1f0b6a
Create Date: 2026-12-11 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "8e1c4b7d2a90"
down_revision: str | Sequence[str] | None = "3c5e8d1f0b6a"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema.

    Adds the empty table with its history index.
    """
    op.create_table(
        "ml_ab_test_runs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("ab_test_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("task_run_id", sa.Uuid(), nullable=False),
        sa.Column("table_id", sa.Uuid(), nullable=False),
        sa.Column("arm", sa.String(length=32), nullable=False),
        sa.Column("entities", sa.Integer(), nullable=False),
        sa.Column("rows", sa.Integer(), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["ab_test_id"],
            ["ml_ab_tests.id"],
            name="fk_ml_ab_test_runs_ab_test_id_ml_ab_tests",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["table_id"],
            ["tables.id"],
            name="fk_ml_ab_test_runs_table_id_tables",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_ml_ab_test_runs"),
        sa.UniqueConstraint("task_run_id", "arm", name="uq_ml_ab_test_runs_task_run_id_arm"),
    )
    op.create_index(
        "ix_ml_ab_test_runs_ab_test_id_recorded_at_id",
        "ml_ab_test_runs",
        ["ab_test_id", "recorded_at", "id"],
    )
    op.create_index("ix_ml_ab_test_runs_table_id", "ml_ab_test_runs", ["table_id"])


def downgrade() -> None:
    """Downgrade schema.

    Drops the table, and with it every run's group sizes; the prediction rows keep their arm
    columns, and the release before neither reads nor records sizes.
    """
    op.drop_table("ml_ab_test_runs")
