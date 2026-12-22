"""Each bound core uses in several places is defined once (#71, item 7)."""

from __future__ import annotations

from sqlalchemy import String

from lakana_core.catalog import writes
from lakana_core.models.namespace import Namespace
from lakana_core.models.table import Table


def test_the_source_name_bound_follows_the_columns() -> None:
    namespace_path = Namespace.__table__.c.path.type
    table_name = Table.__table__.c.name.type
    assert isinstance(namespace_path, String) and isinstance(table_name, String)
    assert (namespace_path.length, table_name.length) == (1024, 255)
    assert writes.MAX_SOURCE_NAME == 1024 + 1 + 255
