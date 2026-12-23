"""The shared Postgres server of the integration tests: a template that fails to build."""

from __future__ import annotations

import pytest
import sqlalchemy
from scripts.test_support import postgres as shared_postgres_module
from scripts.test_support.postgres import shared_postgres

from lakana_core.models import Base

pytestmark = pytest.mark.integration


def test_a_template_that_failed_to_build_is_dropped_and_the_next_ask_builds_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The schema's own error surfaces, every time, and a later ask that can build it succeeds.

    A template left half-built on the server made every later ask fail with "already exists"
    instead of the migration's or the models' error.
    """
    monkeypatch.setattr(shared_postgres_module, "_TEMPLATES", set())  # as if none were built

    def broken(*args: object, **kwargs: object) -> None:
        """Fail like a broken model would.

        Parameters
        ----------
        *args
            Ignored.
        **kwargs
            Ignored.

        Raises
        ------
        RuntimeError
            Always.
        """
        raise RuntimeError("the schema is broken")

    with monkeypatch.context() as patch:
        patch.setattr(Base.metadata, "create_all", broken)
        for _ in range(2):
            with (
                pytest.raises(RuntimeError, match="the schema is broken"),
                shared_postgres(schema="orm"),
            ):
                pass
    with shared_postgres(schema="orm") as pg:
        engine = sqlalchemy.create_engine(pg.get_connection_url())
        try:
            assert "environments" in sqlalchemy.inspect(engine).get_table_names()
        finally:
            engine.dispose()
