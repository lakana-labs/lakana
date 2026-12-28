"""audit_events, query_runs, deploy_runs, runs: the personal access token that acted.

`audit_events.token_key_id` holds the public key id of the token an event's principal was signed in
with, so the log tells an agent's token from the person's own. Queries, deploys and runs keep it
too, because the worker and the scheduler write their last events long after the request.

Adds columns that may be empty and changes no row, so it takes no longer on a large audit log.
Rows from before stay empty: nobody recorded the token.

Revision ID: 5e0b7d2c94a1
Revises: c3a7e5d19b64
Create Date: 2026-12-27 10:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "5e0b7d2c94a1"
down_revision: str | Sequence[str] | None = "c3a7e5d19b64"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLES = ("query_runs", "deploy_runs", "runs", "audit_events")
"""The audit log last: whatever ends a query, a deploy or a run locks that row first and then
writes its event, so the change waits for it and never deadlocks."""


def upgrade() -> None:
    """Upgrade schema.

    Adds the column to the four tables, empty for every row.
    """
    for table in _TABLES:
        with op.batch_alter_table(table) as batch:
            batch.add_column(sa.Column("token_key_id", sa.String(32), nullable=True))


def downgrade() -> None:
    """Downgrade schema.

    Drops the columns; the previous release does not read them. Which token acted is lost.
    """
    for table in _TABLES:
        with op.batch_alter_table(table) as batch:
            batch.drop_column("token_key_id")
