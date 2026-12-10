"""ml_ab_tests: the A/B tests of a model, one row per test and period (#859).

`ml_ab_tests` holds one row per test and period: the test's name and arms (pointer → share in
basis points) in an environment, the deploy that opened the period (project version, commit,
principal), and when and by whom a later deploy closed it. At most one row per model is open
(`ended_at` null), by a partial unique index: one test per model and environment. `deploy_runs`
gains `ab_test_changes_json`, the changes a deploy made or a dry run would make. The table starts
empty and existing runs keep null: no test existed before.

Revision ID: 5b0e3c7a9d12
Revises: f7a7ba727ea7
Create Date: 2026-12-10 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "5b0e3c7a9d12"
down_revision: str | Sequence[str] | None = "f7a7ba727ea7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OPEN = sa.text("ended_at IS NULL")


def upgrade() -> None:
    """Upgrade schema.

    Adds the empty table with its open-test and history indexes, and the nullable column on
    `deploy_runs`.
    """
    op.create_table(
        "ml_ab_tests",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("environment_id", sa.Uuid(), nullable=False),
        sa.Column("artifact_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=63), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("arms", sa.JSON(), nullable=False),
        sa.Column("job_version_id", sa.Uuid(), nullable=False),
        sa.Column("commit_sha", sa.String(length=40), nullable=False),
        sa.Column("deployed_by", sa.Uuid(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ended_by", sa.Uuid(), nullable=True),
        sa.Column("ended_job_version_id", sa.Uuid(), nullable=True),
        sa.ForeignKeyConstraint(
            ["environment_id"],
            ["environments.id"],
            name="fk_ml_ab_tests_environment_id_environments",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["artifact_id"],
            ["tables.id"],
            name="fk_ml_ab_tests_artifact_id_tables",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["deployed_by"],
            ["principals.id"],
            name="fk_ml_ab_tests_deployed_by_principals",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["ended_by"],
            ["principals.id"],
            name="fk_ml_ab_tests_ended_by_principals",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_ml_ab_tests"),
        sa.UniqueConstraint("artifact_id", "seq", name="uq_ml_ab_tests_artifact_id_seq"),
    )
    op.create_index("ix_ml_ab_tests_environment_id", "ml_ab_tests", ["environment_id"])
    op.create_index(
        "ix_ml_ab_tests_open",
        "ml_ab_tests",
        ["artifact_id"],
        unique=True,
        sqlite_where=_OPEN,
        postgresql_where=_OPEN,
    )
    op.create_index("ix_ml_ab_tests_history", "ml_ab_tests", ["artifact_id", "name", "started_at"])
    with op.batch_alter_table("deploy_runs") as batch:
        batch.add_column(sa.Column("ab_test_changes_json", sa.JSON(), nullable=True))


def downgrade() -> None:
    """Downgrade schema.

    Drops the column and the table, and with them every test and its history; the prediction
    rows a test labelled stay, and the release before neither reads nor records tests.
    """
    with op.batch_alter_table("deploy_runs") as batch:
        batch.drop_column("ab_test_changes_json")
    op.drop_table("ml_ab_tests")
