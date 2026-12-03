"""credential_scan: what looked like a credential in a deploy's project files (#561).

`deploy_runs.credential_scan_json` records, for a deploy or dry run, each line of its project
files that looked like a credential and each one a comment or `secrets_scan: allow:` excused.
`job_versions.credential_scan_json` records the same for the version; a version without one has
not been scanned, and Lakana withholds its files' texts. Both start empty: the worker's sweep
scans each version deployed before (`lakana_core.projects.credential_sweep`).
`stored_credentials` holds each line that sweep finds, for Needs your attention until someone marks
it rotated; `credential_texts` the values found in each text Lakana shows, by the text's digest,
which a read applies without scanning.

Revision ID: 9e4a7c2d1b58
Revises: 9e2c5a7d1b40
Create Date: 2026-12-01 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "9e4a7c2d1b58"
down_revision: str | Sequence[str] | None = "9e2c5a7d1b40"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema.

    Adds the two nullable columns and the two empty tables; nothing is filled in here.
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
        sa.Column("rotated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rotated_by", sa.Uuid(), nullable=True),
        sa.ForeignKeyConstraint(["job_version_id"], ["job_versions.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["rotated_by"], ["principals.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["environment_id"], ["environments.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_stored_credentials_job_version_id", "stored_credentials", ["job_version_id"]
    )
    op.create_table(
        "credential_texts",
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("spans", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("sha256"),
    )
    op.create_index(
        "ix_stored_credentials_environment_found",
        "stored_credentials",
        ["environment_id", "found_at"],
    )


def downgrade() -> None:
    """Downgrade schema.

    Drops the two tables and both columns; the release before neither warns of nor hides a
    credential.
    """
    op.drop_table("credential_texts")
    op.drop_table("stored_credentials")
    with op.batch_alter_table("job_versions") as batch_op:
        batch_op.drop_column("credential_scan_json")
    with op.batch_alter_table("deploy_runs") as batch_op:
        batch_op.drop_column("credential_scan_json")
