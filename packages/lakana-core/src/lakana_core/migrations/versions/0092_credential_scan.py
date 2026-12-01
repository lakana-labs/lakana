"""credential_scan: what looked like a credential in a deploy's project files (#561).

`deploy_runs.credential_scan_json` records, for a deploy or dry run, each line of its project
files that looked like a credential and each one a comment or `secrets_scan: allow:` excused.
`job_versions.credential_scan_json` records the same for the version, and decides which values
Lakana hides where it shows the version's files. Both start empty: the worker's sweep scans each
version deployed before (`lakana_core.projects.credential_sweep`), and until it has, the files
of an unscanned version are scanned with every rule whenever they are shown. `stored_credentials`
holds each line that sweep finds, for Needs your attention.

Revision ID: 9e4a7c2d1b58
Revises: 4b8d2f6a1c93
Create Date: 2026-12-01 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "9e4a7c2d1b58"
down_revision: str | Sequence[str] | None = "4b8d2f6a1c93"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema.

    Adds the two nullable columns and the empty table; nothing is filled in here.
    """
    with op.batch_alter_table("deploy_runs") as batch_op:
        batch_op.add_column(sa.Column("credential_scan_json", sa.JSON(), nullable=True))
    with op.batch_alter_table("job_versions") as batch_op:
        batch_op.add_column(sa.Column("credential_scan_json", sa.JSON(), nullable=True))
    op.create_table(
        "stored_credentials",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("job_version_id", sa.Uuid(), nullable=False),
        sa.Column("environment_id", sa.Uuid(), nullable=False),
        sa.Column("path", sa.Text(), nullable=False),
        sa.Column("line", sa.Integer(), nullable=False),
        sa.Column("rule", sa.String(length=100), nullable=False),
        sa.Column("found_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["job_version_id"], ["job_versions.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["environment_id"], ["environments.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_stored_credentials_job_version_id", "stored_credentials", ["job_version_id"]
    )
    op.create_index(
        "ix_stored_credentials_environment_found",
        "stored_credentials",
        ["environment_id", "found_at"],
    )


def downgrade() -> None:
    """Downgrade schema.

    Drops the table and both columns; the release before neither warns of nor hides a
    credential.
    """
    op.drop_table("stored_credentials")
    with op.batch_alter_table("job_versions") as batch_op:
        batch_op.drop_column("credential_scan_json")
    with op.batch_alter_table("deploy_runs") as batch_op:
        batch_op.drop_column("credential_scan_json")
