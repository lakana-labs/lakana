"""The stop of an upgrade that finds old forms, on Postgres."""

from __future__ import annotations

import pytest
import sqlalchemy as sa
from scripts.test_support.postgres import shared_postgres
from sqlalchemy.orm import Session
from upgrade_check_helpers import (
    RELEASE_0_25,
    a_name_taken_meanwhile_moves_no_right,
    contents,
    names_change_and_no_right_moves,
    old_deployment,
    old_dropped_table,
    old_environment,
    old_policy,
    old_table,
)

from lakana_core import migrate
from lakana_core.models import ColumnMask, Table
from lakana_core.upgrade_check import UpgradeStoppedError

pytestmark = pytest.mark.integration


def test_a_stopped_upgrade_leaves_the_database_as_it_was_and_goes_on_once_fixed() -> None:
    """Every query of the check runs on Postgres; nothing is written until nothing is found."""
    with shared_postgres(schema=RELEASE_0_25) as database:
        engine = sa.create_engine(database.get_connection_url(), poolclass=sa.pool.NullPool)
        url = engine.url.render_as_string(hide_password=False)
        with Session(engine) as session:
            env = old_environment(session)
            table = old_table(session, env, ("sales",), "le.gacy")
            mask = old_policy(session, table, "unbound").id
            old_dropped_table(
                session, old_environment(session, "old", deleted=True), "sales", "a%b"
            )
            old_deployment(session, env, "shop", {"path": "assets/a.sql", "target": "sales.a"})
            table_id = table.id
            session.commit()
        before = contents(engine)

        with pytest.raises(UpgradeStoppedError) as stopped:
            migrate.upgrade(url)

        assert contents(engine) == before
        message = str(stopped.value)
        for command in (
            "lakana table rename --parts --to le_gacy --env prod sales le.gacy",
            "lakana env restore old",
            "lakana deploy --env prod shop",
        ):
            assert command in message
        assert f"revoke {mask}" not in message

        with Session(engine) as session:  # what the commands do
            session.execute(sa.update(Table).where(Table.id == table_id).values(name="le_gacy"))
            session.execute(sa.update(ColumnMask).values(binding="field_ids"))
            session.execute(sa.text("DELETE FROM table_locations"))
            session.execute(sa.text("DELETE FROM environment_deployments"))
            session.commit()
        migrate.upgrade(url)
        assert contents(engine)["alembic_version"] != before["alembic_version"]


def test_the_script_gives_every_name_a_free_one_and_moves_no_right() -> None:
    with shared_postgres(schema=RELEASE_0_25) as database:
        engine = sa.create_engine(database.get_connection_url(), poolclass=sa.pool.NullPool)
        names_change_and_no_right_moves(engine)


@pytest.mark.parametrize("go_on", [False, True], ids=["stops", "goes-on"])
def test_the_script_changes_nothing_when_a_new_name_is_taken_by_then(go_on: bool) -> None:
    with shared_postgres(schema=RELEASE_0_25) as database:
        engine = sa.create_engine(database.get_connection_url(), poolclass=sa.pool.NullPool)
        a_name_taken_meanwhile_moves_no_right(engine, go_on=go_on)
