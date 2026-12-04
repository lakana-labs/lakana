"""The unique index of live grants is the same SQL on both databases, whatever builds it."""

import pytest
from sqlalchemy import Table
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.engine.interfaces import Dialect
from sqlalchemy.schema import CreateIndex

from lakana_core.models.grant import Grant


@pytest.mark.parametrize("dialect", [sqlite.dialect(), postgresql.dialect()])
def test_a_live_grant_index_keeps_to_live_grants_of_its_own_kind(dialect: Dialect) -> None:
    table = Grant.__table__
    assert isinstance(table, Table)
    index = next(i for i in table.indexes if i.name == "ux_grants_live_table")

    ddl = str(CreateIndex(index).compile(dialect=dialect))

    assert ddl.endswith("WHERE revoked_at IS NULL AND kind = 'TABLE'")
