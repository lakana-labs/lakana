"""The row locks on tables: one row's, and the one order in which several are locked, by id.

A leaf module, so read recording (`lakana_core.catalog.health`), the deletion of an environment
(`lakana_core.catalog.environment_deletion`) and the creation of a policy
(`lakana_core.policy.table_lock.lock_policy_tables`) take the same locks without importing each
other's modules.
"""

from __future__ import annotations

import uuid
from typing import TypeVar

from sqlalchemy import ColumnElement, select, update
from sqlalchemy.orm import Session

from lakana_core.db import rowcount
from lakana_core.models import Environment, Table

_M = TypeVar("_M", Table, Environment)


def lock_tables_in_id_order(
    session: Session, *criteria: ColumnElement[bool], no_key: bool = False
) -> list[uuid.UUID]:
    """Lock every table row that matches, in id order, before anything else touches them.

    ``SELECT … ORDER BY id FOR UPDATE``: Postgres takes the locks in the order it returns the
    rows. Read recording (`lakana_core.catalog.health.record_table_reads`) locks the tables a
    query read with it, and a delete of several tables locks the tables it deletes with it, so
    the two wait for each other instead of deadlocking (#558). A delete takes it after the
    environment's row lock and before any location record's. SQLite has no row locks; its write
    lock orders the two there.

    With `no_key` the lock is ``FOR NO KEY UPDATE``: it still conflicts with the deletion's
    ``FOR UPDATE``, but not with the ``FOR KEY SHARE`` that an insert into any child table of
    ``tables`` takes, so a deploy that is not yet committed does not block read recording.

    Parameters
    ----------
    session
        Database session; the locks last until the caller commits or rolls back.
    *criteria
        What selects the tables, as for `Select.where`.
    no_key
        Lock ``FOR NO KEY UPDATE`` instead of ``FOR UPDATE`` (read recording); a delete keeps
        the default.

    Returns
    -------
    list of uuid.UUID
        The ids of the locked tables, in the order they were locked.
    """
    return list(
        session.scalars(
            select(Table.id).where(*criteria).order_by(Table.id).with_for_update(key_share=no_key)
        )
    )


def lock_row(session: Session, model: type[_M], row_id: uuid.UUID) -> _M | None:
    """Take a table's or an environment's row lock for the transaction and read it again.

    A no-op `UPDATE` that keeps `updated_at` (a row lock on Postgres, the write lock on SQLite),
    so a commit or a change of the row's retention waits for the transaction, or comes first
    and is seen.

    Parameters
    ----------
    session
        Database session.
    model
        `Table` or `Environment`.
    row_id
        The row.

    Returns
    -------
    Table or Environment or None
        The row as it is now; `None` when it is gone.
    """
    locked = session.execute(
        update(model)
        .where(model.id == row_id)
        .values(name=model.name, updated_at=model.updated_at)
        .execution_options(synchronize_session=False)
    )
    if rowcount(locked) != 1:
        return None
    return session.scalars(
        select(model).where(model.id == row_id).execution_options(populate_existing=True)
    ).one()
