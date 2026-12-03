"""worker_package_cache_limit: the size above which a worker trims its package cache (#832).

`workers.cache_packages_limit_bytes` is what each worker reports with the sizes of its caches: the
limit it trims uv's package cache to (`LAKANA_WORKER__PACKAGE_CACHE_MAX_BYTES`), or 0 when it never
trims. A worker row from before has none (null): a worker of an earlier release did not report it,
which is not the same as a limit of 0. The worker fills it in with its next measurement.

Revision ID: 9e6b1d3f8a72
Revises: 9e4a7c2d1b58
Create Date: 2026-12-03 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "9e6b1d3f8a72"
down_revision: str | Sequence[str] | None = "9e4a7c2d1b58"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema.

    Adds the nullable column; nothing is filled in here.
    """
    with op.batch_alter_table("workers") as batch_op:
        batch_op.add_column(sa.Column("cache_packages_limit_bytes", sa.BigInteger(), nullable=True))


def downgrade() -> None:
    """Downgrade schema.

    Drops the column; the release before does not show the limit.
    """
    with op.batch_alter_table("workers") as batch_op:
        batch_op.drop_column("cache_packages_limit_bytes")
