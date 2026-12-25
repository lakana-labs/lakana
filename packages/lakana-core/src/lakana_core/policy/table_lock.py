"""The locks a new row filter or column mask takes, so that it and a drop see each other.

A drop revokes the policies it finds. One whose creation is not committed yet would not be among
them, and two creations at once would each miss the other in their checks. So a creation takes the
table's row lock before it looks at anything, and the later of the two waits: a creation that comes
second finds the table gone, a drop that comes second finds the policy.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection

from sqlalchemy import select
from sqlalchemy.orm import Session

from lakana_core.access.managed import lock_access
from lakana_core.catalog.table_locks import lock_row
from lakana_core.errors import NotFoundError
from lakana_core.identifiers import TableRef
from lakana_core.models import Environment, Table
from lakana_core.policy.columns import NO_SUCH_TABLE


def lock_policy_tables(
    session: Session, targets: Collection[tuple[uuid.UUID, uuid.UUID, TableRef]]
) -> None:
    """Lock the tables of new policies until the transaction ends.

    The order is the one of a drop, a rebuild, an environment's deletion and a retention: the
    access lock, the environments, then the tables, each by id. The environments are locked only
    against their deletion and a change of their retention, as the policies' foreign keys do
    anyway, later.

    Parameters
    ----------
    session
        Database session, without a lock on any table in it.
    targets
        The environment's id, the table's id and its reference, of each new policy. An access
        file's are all locked before its first change.

    Raises
    ------
    NotFoundError
        If a table is gone, in the words of a table that never existed.
    """
    if not targets:
        return
    lock_access(session, shared=True)
    session.scalars(
        select(Environment.id)
        .where(Environment.id.in_({environment_id for environment_id, _, _ in targets}))
        .order_by(Environment.id)
        .with_for_update(read=True, key_share=True)
    ).all()
    for table_id, ref in sorted({table_id: ref for _, table_id, ref in targets}.items()):
        if lock_row(session, Table, table_id) is None:
            raise NotFoundError(
                NO_SUCH_TABLE.format(
                    table=ref.name, environment=ref.environment, namespace=ref.namespace
                )
            )
