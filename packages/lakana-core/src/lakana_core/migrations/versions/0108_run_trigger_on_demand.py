"""runs: `on_demand` for a run somebody asked for, in place of `api` and `manual` (#970).

`api` only said that a service account asked and `manual` that a person did, which the run's
principal (`runs.triggered_by`) says already, and a job's own triggers call the same start
`on_demand`. The column holds the member's name, and `ON_DEMAND` needs more than its 8 characters.

A start that waits for another run (`job_schedules.pending_start`, JSON) names its trigger too: the
release after this step drops a waiting start whose trigger it cannot read, so those are rewritten
as well. Audit events are not: they are a record of what was written then.

Revision ID: 7e1c4b9d2a58
Revises: 5b8e2f1a9c63
Create Date: 2026-12-23 21:30:00.000000

"""

from collections.abc import Callable, Mapping, Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "7e1c4b9d2a58"
down_revision: str | Sequence[str] | None = "5b8e2f1a9c63"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_BATCH = 5000
"""Rows one statement changes, so that a long history is not one statement of minutes."""

_runs = sa.table(
    "runs",
    sa.column("id", sa.Uuid()),
    sa.column("trigger", sa.String()),
    sa.column("triggered_by", sa.Uuid()),
)
_principals = sa.table("principals", sa.column("id", sa.Uuid()), sa.column("type", sa.String()))
_schedules = sa.table(
    "job_schedules",
    sa.column("id", sa.Uuid()),
    sa.column("pending_start", sa.JSON(none_as_null=True)),
)


def _rewrite_runs(old: Sequence[str], new: str | sa.ColumnElement[str]) -> None:
    """Give the runs of some triggers another one, a batch of ids at a time.

    Parameters
    ----------
    old
        The stored triggers to replace.
    new
        The trigger to store, or an expression over the row.
    """
    bind = op.get_bind()
    matching = _runs.c.trigger.in_(old)
    page = sa.select(_runs.c.id).where(matching).order_by(_runs.c.id).limit(_BATCH)
    ids = bind.execute(page).scalars().all()
    while ids:
        bind.execute(
            sa.update(_runs)
            .where(matching, _runs.c.id >= ids[0], _runs.c.id <= ids[-1])
            .values(trigger=new)
        )
        ids = bind.execute(page.where(_runs.c.id > ids[-1])).scalars().all()


def _rewrite_waiting(rename: Callable[[Mapping[str, Any], str], str]) -> None:
    """Rename the triggers of the starts that wait: one row per job, so all of them at once.

    Parameters
    ----------
    rename
        Gives the new name of a trigger of one stored start.
    """
    bind = op.get_bind()
    waiting = bind.execute(
        sa.select(_schedules.c.id, _schedules.c.pending_start).where(
            _schedules.c.pending_start.is_not(None)
        )
    ).all()
    for row_id, stored in waiting:
        if not isinstance(stored, dict):
            continue
        renamed = {
            key: rename(stored, value)
            if key in ("trigger", "requested_trigger") and isinstance(value, str)
            else value
            for key, value in stored.items()
        }
        if renamed != stored:
            bind.execute(
                sa.update(_schedules).where(_schedules.c.id == row_id).values(pending_start=renamed)
            )


def upgrade() -> None:
    """Upgrade schema.

    Widens `runs.trigger` to 16 characters (on Postgres a change of the catalog, no rewrite of the
    table), then stores `ON_DEMAND` for `API` and `MANUAL`, and `on_demand` for `api` and `manual`
    in the starts that wait.
    """
    with op.batch_alter_table("runs") as batch:
        batch.alter_column(
            "trigger",
            existing_type=sa.String(length=8),
            type_=sa.String(length=16),
            existing_nullable=True,
        )
    _rewrite_runs(("API", "MANUAL"), "ON_DEMAND")
    _rewrite_waiting(lambda _, value: "on_demand" if value in ("api", "manual") else value)


def downgrade() -> None:
    """Downgrade schema.

    The release before cannot load `ON_DEMAND`, so each such run is `API` when the principal that
    asked is a service account and `MANUAL` otherwise, which is how that release chose. A waiting
    start goes by its latest requester; the first one, when another asked later, is not stored.
    Then the column is narrowed again.
    """
    accounts = sa.select(_principals.c.id).where(_principals.c.type == "SERVICE_ACCOUNT")
    _rewrite_runs(
        ("ON_DEMAND",), sa.case((_runs.c.triggered_by.in_(accounts), "API"), else_="MANUAL")
    )
    known = {str(row_id) for row_id in op.get_bind().execute(accounts).scalars()}

    def by_requester(stored: Mapping[str, Any], value: str) -> str:
        """Name a trigger as the release before did.

        Parameters
        ----------
        stored
            The stored start.
        value
            Its trigger.

        Returns
        -------
        str
            ``api`` or ``manual`` for ``on_demand``, any other trigger as it is.
        """
        if value != "on_demand":
            return value
        return "api" if stored.get("requested_by") in known else "manual"

    _rewrite_waiting(by_requester)
    with op.batch_alter_table("runs") as batch:
        batch.alter_column(
            "trigger",
            existing_type=sa.String(length=16),
            type_=sa.String(length=8),
            existing_nullable=True,
        )
