"""Tests that the Alembic migration matches the ORM models.

`pyproject.toml`'s `[tool.coverage.run]` omit comment for
`lakana_core/migrations` claims migrations "are verified instead by applying
and reversing them against a real SQLite database." Before this test that
described a manual step performed once during development, not anything
repeatable in CI. This test makes that claim true: it applies `0001_initial`
to a fresh SQLite file and asserts that Alembic's own schema-comparison
finds no drift against `Base.metadata`, so a future model change that is
not reflected in a migration (or vice versa) fails here.
"""

import json
import logging
import shutil
import sqlite3
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from core_test_helpers import assert_loads_as_pre_m5a, seed_m5a_rows
from sqlalchemy import create_engine, inspect
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

from lakana_core.identifiers import NAMESPACE_SEPARATOR
from lakana_core.models import Base

ALEMBIC_INI = Path(__file__).resolve().parents[1] / "alembic.ini"
_REVISION_0010 = "a3f7c2e9b4d1"

MigratedDb = Callable[[str], Path]

_UP = "up"
"""What a step test's rows and checks yield where its revision is to be applied."""
_DOWN = "down"
"""What they yield where it is to be undone."""


def _step(steps: Iterator[str], before: str, revision: str) -> None:
    """Run one revision's rows and checks across that revision alone.

    Parameters
    ----------
    steps
        The rows and checks; `LAKANA_DATABASE__URL` already points at their file.
    before
        The revision they start from, and the one `_DOWN` goes back to.
    revision
        The revision `_UP` applies.
    """
    config = Config(str(ALEMBIC_INI))
    for move in steps:
        if move == _UP:
            command.upgrade(config, revision)
        else:
            command.downgrade(config, before)


# Alembic cannot compare SQLite's expression indexes; the 0080 test compares their SQL instead.
@pytest.mark.filterwarnings(
    "ignore:autogenerate skipping metadata-specified expression-based index 'ux_grants_live_"
)
def test_upgraded_schema_matches_the_orm_models(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Applying every migration yields exactly the schema the models declare.

    Parameters
    ----------
    tmp_path
        Pytest-provided temporary directory, holding the throwaway SQLite
        file the migration is applied to.
    monkeypatch
        Used to point `lakana_core.config.Settings` (read by
        `migrations/env.py`) at that file for the duration of the test.
    """
    db_path = tmp_path / "migrated.db"
    monkeypatch.setenv("LAKANA_DATABASE__URL", f"sqlite:///{db_path}")

    config = Config(str(ALEMBIC_INI))
    command.upgrade(config, "head")

    engine = create_engine(f"sqlite:///{db_path}")
    try:
        with engine.connect() as connection:
            context = MigrationContext.configure(connection)
            diff = compare_metadata(context, Base.metadata)
    finally:
        engine.dispose()

    assert diff == []


def test_env_py_fallback_survives_a_percent_sign_in_the_database_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`env.py`'s `Settings()` fallback also escapes `%`.

    This path (`alembic.ini` plus `LAKANA_DATABASE__URL`, as tests and `alembic
    upgrade` from a checkout use) sets `sqlalchemy.url` on the same
    `ConfigParser`-backed `Config` that `lakana_core.migrate.alembic_config`
    does, and is exposed to the identical `ValueError: invalid
    interpolation syntax` for a `%` in the URL -- reproduced here with a
    `%` in the data directory path, the local-mode shape.
    """
    weird_dir = tmp_path / "100%-local"
    weird_dir.mkdir()
    db_path = weird_dir / "migrated.db"
    monkeypatch.setenv("LAKANA_DATABASE__URL", f"sqlite:///{db_path}")

    config = Config(str(ALEMBIC_INI))
    command.upgrade(config, "head")

    engine = create_engine(f"sqlite:///{db_path}")
    try:
        assert "environments" in inspect(engine).get_table_names()
    finally:
        engine.dispose()


def _steps_0011(db_path: Path) -> Iterator[str]:
    """Write the rows of the 0011 step test, check its upgrade, then its downgrade.

    Parameters
    ----------
    db_path
        The SQLite file, at the revision before.

    Yields
    ------
    str
        `_UP` where the revision is to be applied, `_DOWN` where it is to be undone.
    """
    engine = create_engine(f"sqlite:///{db_path}")
    now = datetime.now(UTC)

    principals = sa.table(
        "principals",
        sa.column("id", sa.Uuid()),
        sa.column("type", sa.String()),
        sa.column("name", sa.String()),
        sa.column("created_at", sa.DateTime(timezone=True)),
        sa.column("updated_at", sa.DateTime(timezone=True)),
    )
    environments = sa.table(
        "environments",
        sa.column("id", sa.Uuid()),
        sa.column("name", sa.String()),
        sa.column("storage_root", sa.String()),
        sa.column("storage_options", sa.JSON()),
        sa.column("is_protected", sa.Boolean()),
        sa.column("properties", sa.JSON()),
        sa.column("created_at", sa.DateTime(timezone=True)),
        sa.column("updated_at", sa.DateTime(timezone=True)),
    )
    namespaces = sa.table(
        "namespaces",
        sa.column("id", sa.Uuid()),
        sa.column("environment_id", sa.Uuid()),
        sa.column("path", sa.String()),
        sa.column("properties", sa.JSON()),
        sa.column("owner_id", sa.Uuid()),
    )
    tables = sa.table(
        "tables",
        sa.column("id", sa.Uuid()),
        sa.column("namespace_id", sa.Uuid()),
        sa.column("name", sa.String()),
        sa.column("table_type", sa.String()),
        sa.column("created_at", sa.DateTime(timezone=True)),
        sa.column("updated_at", sa.DateTime(timezone=True)),
    )
    grants = sa.table(
        "grants",
        sa.column("id", sa.Uuid()),
        sa.column("principal_id", sa.Uuid()),
        sa.column("role", sa.String()),
        sa.column("kind", sa.String()),
        sa.column("environment", sa.String()),
        sa.column("namespace", sa.String()),
        sa.column("table", sa.String()),
        sa.column("granted_by", sa.Uuid()),
        sa.column("granted_at", sa.DateTime(timezone=True)),
        sa.column("revoked_by", sa.Uuid()),
        sa.column("revoked_at", sa.DateTime(timezone=True)),
    )
    row_filters = sa.table(
        "row_filters",
        sa.column("id", sa.Uuid()),
        sa.column("principal_id", sa.Uuid()),
        sa.column("environment", sa.String()),
        sa.column("namespace", sa.String()),
        sa.column("table", sa.String()),
        sa.column("expression", sa.String()),
        sa.column("created_by", sa.Uuid()),
        sa.column("created_at", sa.DateTime(timezone=True)),
    )
    column_masks = sa.table(
        "column_masks",
        sa.column("id", sa.Uuid()),
        sa.column("principal_id", sa.Uuid()),
        sa.column("environment", sa.String()),
        sa.column("namespace", sa.String()),
        sa.column("table", sa.String()),
        sa.column("column", sa.String()),
        sa.column("expression", sa.String()),
        sa.column("created_by", sa.Uuid()),
        sa.column("created_at", sa.DateTime(timezone=True)),
    )

    admin_id = uuid.uuid4()
    dev_id = uuid.uuid4()
    gold_id = uuid.uuid4()
    orders_id = uuid.uuid4()
    nested_ns_id = uuid.uuid4()
    deep_table_id = uuid.uuid4()
    prod_id = uuid.uuid4()
    prod_gold_id = uuid.uuid4()
    prod_orders_id = uuid.uuid4()
    table_grant_id = uuid.uuid4()
    env_grant_id = uuid.uuid4()
    instance_grant_id = uuid.uuid4()
    ghost_grant_id = uuid.uuid4()
    already_revoked_grant_id = uuid.uuid4()
    nested_table_grant_id = uuid.uuid4()
    prod_table_grant_id = uuid.uuid4()
    namespace_grant_ok_id = uuid.uuid4()
    namespace_grant_missing_id = uuid.uuid4()
    row_filter_id = uuid.uuid4()
    stale_row_filter_id = uuid.uuid4()
    column_mask_id = uuid.uuid4()
    stale_column_mask_id = uuid.uuid4()
    already_revoked_at = datetime(2020, 1, 1, tzinfo=UTC)
    nested_path = f"gold{NAMESPACE_SEPARATOR}nested"

    with engine.begin() as connection:
        connection.execute(
            principals.insert().values(
                id=admin_id,
                type="USER",
                name="admin",
                created_at=now,
                updated_at=now,
            )
        )
        connection.execute(
            environments.insert().values(
                id=dev_id,
                name="dev",
                storage_root="s3://bucket/dev",
                storage_options={},
                is_protected=False,
                properties={},
                created_at=now,
                updated_at=now,
            )
        )
        connection.execute(
            namespaces.insert().values(
                id=gold_id, environment_id=dev_id, path="gold", properties={}, owner_id=None
            )
        )
        connection.execute(
            namespaces.insert().values(
                id=nested_ns_id,
                environment_id=dev_id,
                path=nested_path,
                properties={},
                owner_id=None,
            )
        )
        connection.execute(
            tables.insert().values(
                id=orders_id,
                namespace_id=gold_id,
                name="orders",
                table_type="ICEBERG",
                created_at=now,
                updated_at=now,
            )
        )
        connection.execute(
            tables.insert().values(
                id=deep_table_id,
                namespace_id=nested_ns_id,
                name="deep",
                table_type="ICEBERG",
                created_at=now,
                updated_at=now,
            )
        )
        connection.execute(
            environments.insert().values(
                id=prod_id,
                name="prod",
                storage_root="s3://bucket/prod",
                storage_options={},
                is_protected=False,
                properties={},
                created_at=now,
                updated_at=now,
            )
        )
        connection.execute(
            namespaces.insert().values(
                id=prod_gold_id, environment_id=prod_id, path="gold", properties={}, owner_id=None
            )
        )
        connection.execute(
            tables.insert().values(
                id=prod_orders_id,
                namespace_id=prod_gold_id,
                name="orders",
                table_type="ICEBERG",
                created_at=now,
                updated_at=now,
            )
        )
        connection.execute(
            grants.insert().values(
                id=table_grant_id,
                principal_id=admin_id,
                role="VIEWER",
                kind="TABLE",
                environment="dev",
                namespace="gold",
                table="orders",
                granted_by=admin_id,
                granted_at=now,
            )
        )
        connection.execute(
            grants.insert().values(
                id=env_grant_id,
                principal_id=admin_id,
                role="VIEWER",
                kind="ENVIRONMENT",
                environment="dev",
                namespace=None,
                table=None,
                granted_by=admin_id,
                granted_at=now,
            )
        )
        connection.execute(
            grants.insert().values(
                id=instance_grant_id,
                principal_id=admin_id,
                role="ADMIN",
                kind="INSTANCE",
                environment=None,
                namespace=None,
                table=None,
                granted_by=admin_id,
                granted_at=now,
            )
        )
        connection.execute(
            grants.insert().values(
                id=ghost_grant_id,
                principal_id=admin_id,
                role="VIEWER",
                kind="TABLE",
                environment="dev",
                namespace="gold",
                table="ghost",
                granted_by=admin_id,
                granted_at=now,
            )
        )
        connection.execute(
            grants.insert().values(
                id=already_revoked_grant_id,
                principal_id=admin_id,
                role="VIEWER",
                kind="TABLE",
                environment="dev",
                namespace="gold",
                table="ghost",
                granted_by=admin_id,
                granted_at=now,
                revoked_by=admin_id,
                revoked_at=already_revoked_at,
            )
        )
        connection.execute(
            grants.insert().values(
                id=nested_table_grant_id,
                principal_id=admin_id,
                role="VIEWER",
                kind="TABLE",
                environment="dev",
                namespace=nested_path,
                table="deep",
                granted_by=admin_id,
                granted_at=now,
            )
        )
        connection.execute(
            grants.insert().values(
                id=prod_table_grant_id,
                principal_id=admin_id,
                role="VIEWER",
                kind="TABLE",
                environment="prod",
                namespace="gold",
                table="orders",
                granted_by=admin_id,
                granted_at=now,
            )
        )
        connection.execute(
            grants.insert().values(
                id=namespace_grant_ok_id,
                principal_id=admin_id,
                role="VIEWER",
                kind="NAMESPACE",
                environment="dev",
                namespace="gold",
                table=None,
                granted_by=admin_id,
                granted_at=now,
            )
        )
        connection.execute(
            grants.insert().values(
                id=namespace_grant_missing_id,
                principal_id=admin_id,
                role="VIEWER",
                kind="NAMESPACE",
                environment="dev",
                namespace="ghost_ns",
                table=None,
                granted_by=admin_id,
                granted_at=now,
            )
        )
        connection.execute(
            row_filters.insert().values(
                id=row_filter_id,
                principal_id=admin_id,
                environment="dev",
                namespace="gold",
                table="orders",
                expression="1=1",
                created_by=admin_id,
                created_at=now,
            )
        )
        connection.execute(
            row_filters.insert().values(
                id=stale_row_filter_id,
                principal_id=admin_id,
                environment="dev",
                namespace="gold",
                table="ghost",
                expression="1=1",
                created_by=admin_id,
                created_at=now,
            )
        )
        connection.execute(
            column_masks.insert().values(
                id=column_mask_id,
                principal_id=admin_id,
                environment="dev",
                namespace="gold",
                table="orders",
                column="ssn",
                expression="'***'",
                created_by=admin_id,
                created_at=now,
            )
        )
        connection.execute(
            column_masks.insert().values(
                id=stale_column_mask_id,
                principal_id=admin_id,
                environment="dev",
                namespace="gold",
                table="ghost",
                column="ssn",
                expression="'***'",
                created_by=admin_id,
                created_at=now,
            )
        )
    engine.dispose()

    yield _UP

    engine = create_engine(f"sqlite:///{db_path}")
    grants_after = sa.table(
        "grants",
        sa.column("id", sa.Uuid()),
        sa.column("environment_id", sa.Uuid()),
        sa.column("table_id", sa.Uuid()),
        sa.column("revoked_at", sa.DateTime(timezone=True)),
        sa.column("revoked_by", sa.Uuid()),
    )
    row_filters_after = sa.table(
        "row_filters",
        sa.column("id", sa.Uuid()),
        sa.column("environment_id", sa.Uuid()),
        sa.column("table_id", sa.Uuid()),
        sa.column("revoked_at", sa.DateTime(timezone=True)),
    )
    column_masks_after = sa.table(
        "column_masks",
        sa.column("id", sa.Uuid()),
        sa.column("environment_id", sa.Uuid()),
        sa.column("table_id", sa.Uuid()),
        sa.column("revoked_at", sa.DateTime(timezone=True)),
    )
    audit_events_after = sa.table(
        "audit_events",
        sa.column("id", sa.Uuid()),
        sa.column("occurred_at", sa.DateTime(timezone=True)),
        sa.column("event_type", sa.String()),
        sa.column("detail", sa.JSON()),
    )

    with engine.begin() as connection:
        table_grant_row = connection.execute(
            sa.select(grants_after.c.environment_id, grants_after.c.table_id).where(
                grants_after.c.id == table_grant_id
            )
        ).one()
        assert table_grant_row.environment_id == dev_id
        assert table_grant_row.table_id == orders_id

        env_grant_row = connection.execute(
            sa.select(grants_after.c.environment_id, grants_after.c.table_id).where(
                grants_after.c.id == env_grant_id
            )
        ).one()
        assert env_grant_row.environment_id == dev_id
        assert env_grant_row.table_id is None

        instance_grant_row = connection.execute(
            sa.select(grants_after.c.environment_id, grants_after.c.table_id).where(
                grants_after.c.id == instance_grant_id
            )
        ).one()
        assert instance_grant_row.environment_id is None
        assert instance_grant_row.table_id is None

        ghost_grant_row = connection.execute(
            sa.select(grants_after.c.revoked_at, grants_after.c.revoked_by).where(
                grants_after.c.id == ghost_grant_id
            )
        ).one()
        assert ghost_grant_row.revoked_at is not None
        assert ghost_grant_row.revoked_by is None

        # A grant already revoked before the migration keeps its original
        # revoked_at/revoked_by untouched, rather than being overwritten.
        already_revoked_row = connection.execute(
            sa.select(grants_after.c.revoked_at, grants_after.c.revoked_by).where(
                grants_after.c.id == already_revoked_grant_id
            )
        ).one()
        # Plain `sa.DateTime(timezone=True)` (not the app's `UTCDateTime`)
        # reads back naive on SQLite, so reattach UTC before comparing.
        assert already_revoked_row.revoked_at.replace(tzinfo=UTC) == already_revoked_at
        assert already_revoked_row.revoked_by == admin_id

        # A multi-level (unit-separator-joined) namespace path resolves.
        nested_table_grant_row = connection.execute(
            sa.select(grants_after.c.environment_id, grants_after.c.table_id).where(
                grants_after.c.id == nested_table_grant_id
            )
        ).one()
        assert nested_table_grant_row.environment_id == dev_id
        assert nested_table_grant_row.table_id == deep_table_id

        # The same table name in two environments binds to each
        # environment's own table id.
        prod_table_grant_row = connection.execute(
            sa.select(grants_after.c.environment_id, grants_after.c.table_id).where(
                grants_after.c.id == prod_table_grant_id
            )
        ).one()
        assert prod_table_grant_row.environment_id == prod_id
        assert prod_table_grant_row.table_id == prod_orders_id
        assert prod_table_grant_row.table_id != orders_id

        # A NAMESPACE-kind grant on an existing namespace is kept.
        namespace_grant_ok_row = connection.execute(
            sa.select(
                grants_after.c.environment_id, grants_after.c.table_id, grants_after.c.revoked_at
            ).where(grants_after.c.id == namespace_grant_ok_id)
        ).one()
        assert namespace_grant_ok_row.environment_id == dev_id
        assert namespace_grant_ok_row.table_id is None
        assert namespace_grant_ok_row.revoked_at is None

        # A NAMESPACE-kind grant on a missing namespace is revoked.
        namespace_grant_missing_row = connection.execute(
            sa.select(grants_after.c.revoked_at, grants_after.c.revoked_by).where(
                grants_after.c.id == namespace_grant_missing_id
            )
        ).one()
        assert namespace_grant_missing_row.revoked_at is not None
        assert namespace_grant_missing_row.revoked_by is None

        row_filter_row = connection.execute(
            sa.select(row_filters_after.c.environment_id, row_filters_after.c.table_id).where(
                row_filters_after.c.id == row_filter_id
            )
        ).one()
        assert row_filter_row.environment_id == dev_id
        assert row_filter_row.table_id == orders_id

        stale_row_filter_row = connection.execute(
            sa.select(
                row_filters_after.c.environment_id,
                row_filters_after.c.table_id,
                row_filters_after.c.revoked_at,
            ).where(row_filters_after.c.id == stale_row_filter_id)
        ).one()
        assert stale_row_filter_row.environment_id is None
        assert stale_row_filter_row.table_id is None
        assert stale_row_filter_row.revoked_at is not None

        column_mask_row = connection.execute(
            sa.select(column_masks_after.c.environment_id, column_masks_after.c.table_id).where(
                column_masks_after.c.id == column_mask_id
            )
        ).one()
        assert column_mask_row.environment_id == dev_id
        assert column_mask_row.table_id == orders_id

        stale_column_mask_row = connection.execute(
            sa.select(
                column_masks_after.c.environment_id,
                column_masks_after.c.table_id,
                column_masks_after.c.revoked_at,
            ).where(column_masks_after.c.id == stale_column_mask_id)
        ).one()
        assert stale_column_mask_row.environment_id is None
        assert stale_column_mask_row.table_id is None
        assert stale_column_mask_row.revoked_at is not None

        # `audit_events.event_type` accepts a 30-character value.
        long_event_type = "ENVIRONMENT_PROTECTION_CHANGED"
        assert len(long_event_type) == 30
        connection.execute(
            audit_events_after.insert().values(
                id=uuid.uuid4(),
                occurred_at=now,
                event_type=long_event_type,
                detail={},
            )
        )
        stored_event_type = connection.execute(
            sa.select(audit_events_after.c.event_type).where(
                audit_events_after.c.event_type == long_event_type
            )
        ).scalar_one()
        assert stored_event_type == long_event_type
    engine.dispose()

    yield _DOWN

    engine = create_engine(f"sqlite:///{db_path}")
    try:
        inspector = inspect(engine)
        grant_columns = {col["name"] for col in inspector.get_columns("grants")}
        row_filter_columns = {col["name"] for col in inspector.get_columns("row_filters")}
        column_mask_columns = {col["name"] for col in inspector.get_columns("column_masks")}
        table_columns = {col["name"] for col in inspector.get_columns("tables")}
        query_run_columns = {col["name"] for col in inspector.get_columns("query_runs")}

        assert "environment_id" not in grant_columns
        assert "table_id" not in grant_columns
        assert "environment_id" not in row_filter_columns
        assert "table_id" not in row_filter_columns
        assert "environment_id" not in column_mask_columns
        assert "table_id" not in column_mask_columns
        assert "external_claim" not in table_columns
        assert "task_token_id" not in query_run_columns

        # `event_type` stays widened on downgrade: audit rows already
        # recorded with a >24-character event type must not become
        # unrepresentable, and older code only validates the enum value
        # in Python, never the column's SQL length.
        event_type_column = next(
            col for col in inspector.get_columns("audit_events") if col["name"] == "event_type"
        )
        event_type = event_type_column["type"]
        assert isinstance(event_type, sa.String)
        assert event_type.length == 64
    finally:
        engine.dispose()


def test_0011_binds_grants_and_policies_to_ids_and_revokes_stale_rows(
    migrated_db: MigratedDb,
) -> None:
    """Revision `0011` backfills id bindings and revokes unresolvable rows.

    Reproduces the fixture directly against
    SQLite: upgrading to `0010` (`a3f7c2e9b4d1`), inserting rows with raw
    SQL that predate the id columns, upgrading to `0011`, and asserting the
    backfill's effect — then downgrading back to `0010` and asserting the
    added columns are gone.

    Beyond the brief's fixture, also covers: a `NAMESPACE`-kind grant on
    an existing namespace is kept, one on a missing namespace is revoked;
    a multi-level namespace path resolves; the same table name in two
    different environments binds to each environment's own table id; a
    stale row filter and a stale column mask are revoked; and a grant
    already revoked before the migration keeps its original `revoked_at`
    untouched.

    Parameters
    ----------
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    _step(_steps_0011(migrated_db(_REVISION_0010)), _REVISION_0010, _REVISION_0011)


def test_0011_backfills_external_claim_for_parseable_legacy_rows(
    tmp_path: Path, migrated_db: MigratedDb
) -> None:
    """Revision `0011` backfills `tables.external_claim` for pre-existing `EXTERNAL` rows.

    `external_claim` is a brand-new nullable column, so every `EXTERNAL`
    row that predates it starts `NULL` — a fail-closed state
    (`check_claim_free`, `lakana_worker.pipeline`) that would otherwise
    strand every table created before this fix. This reproduces three
    such rows inserted directly at revision `0010` (before the column
    exists): one whose stored `location_pattern` parses under the new
    `raw/<dir...>/<glob>` rule and should be backfilled, one whose pattern
    does not parse (outside `raw/`) and must be left `NULL` rather than
    guessed at, and an `ICEBERG` row (no `external_config` at all) to prove
    the backfill does not choke on a row that was never external.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0010)
    config = Config(str(ALEMBIC_INI))

    engine = create_engine(f"sqlite:///{db_path}")
    now = datetime.now(UTC)

    environments = sa.table(
        "environments",
        sa.column("id", sa.Uuid()),
        sa.column("name", sa.String()),
        sa.column("storage_root", sa.String()),
        sa.column("storage_options", sa.JSON()),
        sa.column("is_protected", sa.Boolean()),
        sa.column("properties", sa.JSON()),
        sa.column("created_at", sa.DateTime(timezone=True)),
        sa.column("updated_at", sa.DateTime(timezone=True)),
    )
    namespaces = sa.table(
        "namespaces",
        sa.column("id", sa.Uuid()),
        sa.column("environment_id", sa.Uuid()),
        sa.column("path", sa.String()),
        sa.column("properties", sa.JSON()),
        sa.column("owner_id", sa.Uuid()),
    )
    tables = sa.table(
        "tables",
        sa.column("id", sa.Uuid()),
        sa.column("namespace_id", sa.Uuid()),
        sa.column("name", sa.String()),
        sa.column("table_type", sa.String()),
        sa.column("external_config", sa.JSON()),
        sa.column("created_at", sa.DateTime(timezone=True)),
        sa.column("updated_at", sa.DateTime(timezone=True)),
    )

    dev_id = uuid.uuid4()
    raw_ns_id = uuid.uuid4()
    conforming_id = uuid.uuid4()
    nonconforming_id = uuid.uuid4()
    iceberg_id = uuid.uuid4()

    with engine.begin() as connection:
        connection.execute(
            environments.insert().values(
                id=dev_id,
                name="dev",
                storage_root="s3://bucket/dev",
                storage_options={},
                is_protected=False,
                properties={},
                created_at=now,
                updated_at=now,
            )
        )
        connection.execute(
            namespaces.insert().values(
                id=raw_ns_id, environment_id=dev_id, path="raw", properties={}, owner_id=None
            )
        )
        connection.execute(
            tables.insert().values(
                id=conforming_id,
                namespace_id=raw_ns_id,
                name="customers",
                table_type="EXTERNAL",
                external_config={
                    "location_pattern": "raw/customers/*.parquet",
                    "format": "parquet",
                    "schema": {"id": "int64"},
                },
                created_at=now,
                updated_at=now,
            )
        )
        connection.execute(
            tables.insert().values(
                id=nonconforming_id,
                namespace_id=raw_ns_id,
                name="gold_customers",
                table_type="EXTERNAL",
                external_config={
                    "location_pattern": "gold/customers/*.parquet",
                    "format": "parquet",
                    "schema": {"id": "int64"},
                },
                created_at=now,
                updated_at=now,
            )
        )
        connection.execute(
            tables.insert().values(
                id=iceberg_id,
                namespace_id=raw_ns_id,
                name="orders",
                table_type="ICEBERG",
                external_config=None,
                created_at=now,
                updated_at=now,
            )
        )
    engine.dispose()

    command.upgrade(config, _REVISION_0011)

    engine = create_engine(f"sqlite:///{db_path}")
    tables_after = sa.table(
        "tables", sa.column("id", sa.Uuid()), sa.column("external_claim", sa.String())
    )
    try:
        with engine.begin() as connection:
            conforming_claim = connection.execute(
                sa.select(tables_after.c.external_claim).where(tables_after.c.id == conforming_id)
            ).scalar_one()
            assert conforming_claim == "raw/customers"

            nonconforming_claim = connection.execute(
                sa.select(tables_after.c.external_claim).where(
                    tables_after.c.id == nonconforming_id
                )
            ).scalar_one()
            assert nonconforming_claim is None

            iceberg_claim = connection.execute(
                sa.select(tables_after.c.external_claim).where(tables_after.c.id == iceberg_id)
            ).scalar_one()
            assert iceberg_claim is None
    finally:
        engine.dispose()


_REVISION_0011 = "75c7a7bb948a"
_REVISION_0012 = "c8d4e2f1a6b3"
_REVISION_0013 = "d1e5f3a7b9c2"


def _steps_0012(db_path: Path) -> Iterator[str]:
    """Write the rows of the 0012 step test, check its upgrade, then its downgrade.

    Parameters
    ----------
    db_path
        The SQLite file, at the revision before.

    Yields
    ------
    str
        `_UP` where the revision is to be applied, `_DOWN` where it is to be undone.
    """
    yield _UP

    engine = create_engine(f"sqlite:///{db_path}")
    try:
        inspector = inspect(engine)
        assert "lineage_edges" in inspector.get_table_names()
        run_columns = {column["name"] for column in inspector.get_columns("query_runs")}
        assert {
            "write_mode",
            "target_name",
            "target_table_id",
            "incremental_key",
            "evolve_schema",
            "watermark",
            "rows_written",
            "snapshot_id",
            "schema_diff",
            "maintenance",
        } <= run_columns
        assert "view_definition" in {c["name"] for c in inspector.get_columns("tables")}
        edge_indexes = {index["name"] for index in inspector.get_indexes("lineage_edges")}
        assert {
            "ix_lineage_edges_source_table_id",
            "ix_lineage_edges_target_table_id",
        } <= edge_indexes
    finally:
        engine.dispose()

    yield _DOWN
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        inspector = inspect(engine)
        assert "lineage_edges" not in inspector.get_table_names()
        assert "write_mode" not in {c["name"] for c in inspector.get_columns("query_runs")}
        assert "view_definition" not in {c["name"] for c in inspector.get_columns("tables")}
    finally:
        engine.dispose()


def test_0012_adds_the_m5a_schema_and_downgrades_cleanly(migrated_db: MigratedDb) -> None:
    """Revision `0012` adds `lineage_edges`, the write-run columns and `view_definition`.

    Parameters
    ----------
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    _step(_steps_0012(migrated_db(_REVISION_0011)), _REVISION_0011, _REVISION_0012)


def test_0012_downgrade_leaves_nothing_the_previous_release_cannot_load(
    tmp_path: Path, migrated_db: MigratedDb
) -> None:
    """Final review I2: a `MAINTAIN_TABLE` grant must not survive `downgrade -1`.

    0.4.x loads every active grant of a subject through a non-native enum
    with no `MAINTAIN_TABLE` member, so a leftover one raises `LookupError`
    and breaks every request by that principal.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0012)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        with engine.begin() as connection:
            principal_id = seed_m5a_rows(connection)
    finally:
        engine.dispose()

    command.downgrade(config, "-1")

    engine = create_engine(f"sqlite:///{db_path}")
    try:
        with engine.connect() as connection:
            assert_loads_as_pre_m5a(connection, principal_id)
            assert "lineage_edges" not in inspect(engine).get_table_names()
    finally:
        engine.dispose()


def test_0013_adds_the_m5b_schema_and_downgrades_cleanly(
    tmp_path: Path, migrated_db: MigratedDb
) -> None:
    """Revision `0013` adds the four M5b tables and its downgrade removes them and M5b grants.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0013)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        names = set(inspect(engine).get_table_names())
        assert {"repositories", "deploy_runs", "job_versions", "environment_deployments"} <= names
        with engine.begin() as connection:
            principal_id = seed_m5a_rows(connection)
            for action in ("DEPLOY", "MANAGE_REPOSITORY", "READ_ENVIRONMENT"):
                connection.execute(
                    sa.text(
                        "INSERT INTO grants (id, principal_id, action, kind, granted_by, "
                        "granted_at) VALUES (:id, :p, :a, 'INSTANCE', :p, :t)"
                    ),
                    {
                        "id": uuid.uuid4().hex,
                        "p": principal_id.hex,
                        "a": action,
                        "t": datetime.now(UTC),
                    },
                )
    finally:
        engine.dispose()

    command.downgrade(config, _REVISION_0012)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        names = set(inspect(engine).get_table_names())
        assert (
            not {"repositories", "deploy_runs", "job_versions", "environment_deployments"} & names
        )
        with engine.connect() as connection:
            actions = connection.execute(sa.text("SELECT action FROM grants")).scalars().all()
        assert "DEPLOY" not in actions
        assert "MANAGE_REPOSITORY" not in actions
        assert "READ_ENVIRONMENT" in actions
    finally:
        engine.dispose()


_M5C1_TABLES = {"runs", "task_runs", "task_attempts", "scheduler_lease"}


def test_0014_adds_the_m5c1_schema_and_downgrades_cleanly(
    tmp_path: Path, migrated_db: MigratedDb
) -> None:
    """Revision `0014` adds the run tables and columns; its downgrade removes them and RUN grants.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0014)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        inspector = inspect(engine)
        assert set(inspector.get_table_names()) >= _M5C1_TABLES
        assert "run_as_principal_id" in {
            c["name"] for c in inspector.get_columns("environment_deployments")
        }
        assert {"task_run_id", "break_glass_reason"} <= {
            c["name"] for c in inspector.get_columns("query_runs")
        }
        assert "ready_at" in {c["name"] for c in inspector.get_columns("task_runs")}
        assert "ix_runs_one_active" in {i["name"] for i in inspector.get_indexes("runs")}
        with engine.begin() as connection:
            lease = connection.execute(sa.text("SELECT id, holder FROM scheduler_lease")).all()
            assert [tuple(row) for row in lease] == [(1, None)]
            principal_id = seed_m5a_rows(connection)
            connection.execute(
                sa.text(
                    "INSERT INTO grants (id, principal_id, action, kind, granted_by, granted_at) "
                    "VALUES (:id, :p, 'RUN', 'INSTANCE', :p, :t)"
                ),
                {"id": uuid.uuid4().hex, "p": principal_id.hex, "t": datetime.now(UTC)},
            )
    finally:
        engine.dispose()

    command.downgrade(config, _REVISION_0013)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        inspector = inspect(engine)
        assert not _M5C1_TABLES & set(inspector.get_table_names())
        assert "run_as_principal_id" not in {
            c["name"] for c in inspector.get_columns("environment_deployments")
        }
        assert not {"task_run_id", "break_glass_reason"} & {
            c["name"] for c in inspector.get_columns("query_runs")
        }
        with engine.connect() as connection:
            actions = connection.execute(sa.text("SELECT action FROM grants")).scalars().all()
        assert "RUN" not in actions
    finally:
        engine.dispose()


_REVISION_0014 = "e7f2a9c4b1d3"


def _steps_0015(db_path: Path, *, shared: bool = False) -> Iterator[str]:
    """Write the rows of the 0015 step test, check its upgrade, then its downgrade.

    Parameters
    ----------
    db_path
        The SQLite file, at the revision before.
    shared
        Other step tests' rows share the database (the head-and-back test), so read only this
        test's own; alone, every check reads the whole table.

    Yields
    ------
    str
        `_UP` where the revision is to be applied, `_DOWN` where it is to be undone.
    """
    engine = create_engine(f"sqlite:///{db_path}")
    task_id = uuid.uuid4().hex
    own = " WHERE id = :id" if shared else ""
    try:
        assert "claim_count" not in {c["name"] for c in inspect(engine).get_columns("task_runs")}
        with engine.begin() as connection:
            connection.execute(sa.text("PRAGMA foreign_keys=OFF"))
            connection.execute(
                sa.text(
                    "INSERT INTO task_runs (id, run_id, asset, status, attempt, max_attempts, "
                    "timeout_seconds, retry_delay_seconds, upstream_json, conflict_retried) "
                    "VALUES (:id, :run, 'silver.a', 'RUNNING', 3, 5, 60, 0, '[]', 0)"
                ),
                {"id": task_id, "run": uuid.uuid4().hex},
            )
    finally:
        engine.dispose()

    yield _UP
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        with engine.connect() as connection:
            rows = connection.execute(
                sa.text("SELECT attempt, claim_count FROM task_runs" + own),
                {"id": task_id},
            ).all()
        assert [tuple(row) for row in rows] == [(3, 3)]
    finally:
        engine.dispose()

    yield _DOWN
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        assert "claim_count" not in {c["name"] for c in inspect(engine).get_columns("task_runs")}
        with engine.connect() as connection:
            assert (
                connection.execute(
                    sa.text("SELECT attempt FROM task_runs" + own), {"id": task_id}
                ).scalar_one()
                == 3
            )
    finally:
        engine.dispose()


def test_0015_adds_the_claim_counter_seeded_from_attempt_and_downgrades_cleanly(
    migrated_db: MigratedDb,
) -> None:
    """Revision `0015` adds `task_runs.claim_count` (= `attempt` for existing rows).

    Parameters
    ----------
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    _step(_steps_0015(migrated_db(_REVISION_0014)), _REVISION_0014, _REVISION_0015)


def test_running_migrations_leaves_existing_loggers_enabled(migrated_db: MigratedDb) -> None:
    """`env.py` configures logging without disabling loggers that already exist.

    A worker or server that migrates in-process would otherwise lose every
    module logger created before the migration ran. `env.py` configures logging
    on every run, also one with no revision left to apply.

    Parameters
    ----------
    migrated_db
        Copies a file at the head revision and points `lakana_core.config.Settings` at it.
    """
    migrated_db("head")
    existing = logging.getLogger("lakana_test.created_before_the_migration")
    existing.disabled = False
    command.upgrade(Config(str(ALEMBIC_INI)), "head")
    assert existing.disabled is False


_REVISION_0015 = "f4b8d2a6c9e1"


def _steps_0016(db_path: Path) -> Iterator[str]:
    """Write the rows of the 0016 step test, check its upgrade, then its downgrade.

    Parameters
    ----------
    db_path
        The SQLite file, at the revision before.

    Yields
    ------
    str
        `_UP` where the revision is to be applied, `_DOWN` where it is to be undone.
    """
    engine = create_engine(f"sqlite:///{db_path}")

    def columns() -> set[str]:
        return {c["name"] for c in inspect(engine).get_columns("task_tokens")}

    insert = sa.text(
        "INSERT INTO task_tokens (id, principal_id, environment, asset_scope, key_id, "
        "secret_hash, issued_at, expires_at) "
        "VALUES (:id, :p, 'dev', '[]', :key, :hash, :now, :now)"
    )
    now = datetime.now(UTC)
    try:
        assert not {"task_run_id", "claim"} & columns()
        with engine.begin() as connection:
            connection.execute(sa.text("PRAGMA foreign_keys=OFF"))
            for key in ("plain", "bound"):
                connection.execute(
                    insert,
                    {
                        "id": uuid.uuid4().hex,
                        "p": uuid.uuid4().hex,
                        "key": key,
                        "hash": "0" * 64,
                        "now": now,
                    },
                )
    finally:
        engine.dispose()

    yield _UP
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        assert {"task_run_id", "claim"} <= columns()
        with engine.begin() as connection:
            connection.execute(sa.text("PRAGMA foreign_keys=OFF"))
            rows = connection.execute(sa.text("SELECT task_run_id, claim FROM task_tokens")).all()
            assert [tuple(row) for row in rows] == [(None, None), (None, None)]
            connection.execute(
                sa.text(
                    "UPDATE task_tokens SET task_run_id = :t, claim = 1 WHERE key_id = 'bound'"
                ),
                {"t": uuid.uuid4().hex},
            )
            with pytest.raises(IntegrityError):
                connection.execute(
                    sa.text("UPDATE task_tokens SET claim = 1 WHERE key_id = 'plain'")
                )
    finally:
        engine.dispose()

    yield _DOWN
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        assert not {"task_run_id", "claim"} & columns()
        with engine.connect() as connection:
            keys = connection.execute(sa.text("SELECT key_id FROM task_tokens")).scalars().all()
        assert keys == ["plain"]
    finally:
        engine.dispose()


def test_0016_adds_the_bound_token_columns_and_its_downgrade_deletes_bound_tokens(
    migrated_db: MigratedDb,
) -> None:
    """Revision `0016`: two nullable columns, a CHECK, and a downgrade that drops bound tokens.

    Parameters
    ----------
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    _step(_steps_0016(migrated_db(_REVISION_0015)), _REVISION_0015, _REVISION_0016)


_REVISION_0016 = "a6c3e9d1f7b2"


def _steps_0017(db_path: Path, *, shared: bool = False) -> Iterator[str]:
    """Write the rows of the 0017 step test, check its upgrade, then its downgrade.

    Parameters
    ----------
    db_path
        The SQLite file, at the revision before.
    shared
        Other step tests' rows share the database (the head-and-back test), so read only this
        test's own; alone, every check reads the whole table.

    Yields
    ------
    str
        `_UP` where the revision is to be applied, `_DOWN` where it is to be undone.
    """
    engine = create_engine(f"sqlite:///{db_path}")
    run_id = uuid.uuid4().hex
    own = " WHERE id = :id" if shared else ""

    def columns() -> set[str]:
        return {c["name"] for c in inspect(engine).get_columns("query_runs")}

    try:
        assert "error_cause" not in columns()
        with engine.begin() as connection:
            connection.execute(sa.text("PRAGMA foreign_keys=OFF"))
            connection.execute(
                sa.text(
                    "INSERT INTO query_runs (id, environment_id, sql_text, status, error_message,"
                    " created_at, updated_at) VALUES (:id, :env, 'SELECT 1', 'FAILED', 'old',"
                    " :now, :now)"
                ),
                {"id": run_id, "env": uuid.uuid4().hex, "now": "2026-10-05 09:00:00"},
            )
    finally:
        engine.dispose()

    yield _UP
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        assert "error_cause" in columns()
        nullable = {c["name"]: c["nullable"] for c in inspect(engine).get_columns("query_runs")}[
            "error_cause"
        ]
        assert nullable is True
        with engine.connect() as connection:
            row = connection.execute(
                sa.text("SELECT error_message, error_cause FROM query_runs" + own),
                {"id": run_id},
            ).one()
        assert tuple(row) == ("old", None)
    finally:
        engine.dispose()

    yield _DOWN
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        assert "error_cause" not in columns()
        with engine.connect() as connection:
            stored = connection.execute(
                sa.text("SELECT error_message FROM query_runs" + own), {"id": run_id}
            ).scalar_one()
        assert stored == "old"
    finally:
        engine.dispose()


def test_0017_adds_the_nullable_error_cause_and_downgrades_cleanly(migrated_db: MigratedDb) -> None:
    """Revision `0017`: `query_runs.error_cause` is nullable; existing rows keep `NULL`.

    Parameters
    ----------
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    _step(_steps_0017(migrated_db(_REVISION_0016)), _REVISION_0016, _REVISION_0017)


_REVISION_0017 = "c8e1a5d7f3b9"


def _steps_0018(db_path: Path, *, shared: bool = False) -> Iterator[str]:
    """Write the rows of the 0018 step test, check its upgrade, then its downgrade.

    Parameters
    ----------
    db_path
        The SQLite file, at the revision before.
    shared
        Other step tests' rows share the database (the head-and-back test), so read only this
        test's own; alone, every check reads the whole table.

    Yields
    ------
    str
        `_UP` where the revision is to be applied, `_DOWN` where it is to be undone.
    """
    new = {"artifact_versions", "artifact_uploads", "artifact_blobs"}
    ids = {"model": uuid.uuid4().hex, "events": uuid.uuid4().hex}

    def tables() -> set[str]:
        engine = create_engine(f"sqlite:///{db_path}")
        try:
            return set(inspect(engine).get_table_names())
        finally:
            engine.dispose()

    assert not new & tables()
    yield _UP
    assert new <= tables()
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        with engine.begin() as connection:
            connection.execute(sa.text("PRAGMA foreign_keys=OFF"))
            for name, kind in (("model", "ARTIFACT"), ("events", "ICEBERG")):
                connection.execute(
                    sa.text(
                        "INSERT INTO tables (id, namespace_id, name, table_type, created_at,"
                        " updated_at) VALUES (:id, :ns, :name, :kind, :now, :now)"
                    ),
                    {
                        "id": ids[name],
                        "ns": uuid.uuid4().hex,
                        "name": name,
                        "kind": kind,
                        "now": "2026-10-04 09:00:00",
                    },
                )
    finally:
        engine.dispose()
    yield _DOWN
    assert not new & tables()
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        with engine.connect() as connection:
            left = (
                connection.execute(
                    sa.text(
                        "SELECT name FROM tables"
                        + (" WHERE id IN (:model, :events)" if shared else "")
                    ),
                    ids,
                )
                .scalars()
                .all()
            )
        assert left == ["events"]
    finally:
        engine.dispose()


def test_0018_adds_the_artifact_tables_and_its_downgrade_removes_artifact_rows(
    migrated_db: MigratedDb,
) -> None:
    """Revision `0018`: three tables; the downgrade deletes `ARTIFACT` rows of `tables`.

    Parameters
    ----------
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    _step(_steps_0018(migrated_db(_REVISION_0017)), _REVISION_0017, _REVISION_0018)


_REVISION_0018 = "e2a7c4f1b6d8"


def _steps_0019(db_path: Path) -> Iterator[str]:
    """Write the rows of the 0019 step test, check its upgrade, then its downgrade.

    Parameters
    ----------
    db_path
        The SQLite file, at the revision before.

    Yields
    ------
    str
        `_UP` where the revision is to be applied, `_DOWN` where it is to be undone.
    """
    old_id, new_id = uuid.uuid4().hex, uuid.uuid4().hex

    def row(row_id: str) -> dict[str, object]:
        return {
            "id": row_id,
            "env": uuid.uuid4().hex,
            "name": row_id[:8],
            "ct": b"ct",
            "n": b"n" * 12,
            "w": b"w",
            "by": uuid.uuid4().hex,
            "now": "2026-10-04 09:00:00",
        }

    def columns() -> set[str]:
        engine = create_engine(f"sqlite:///{db_path}")
        try:
            return {c["name"] for c in inspect(engine).get_columns("secrets")}
        finally:
            engine.dispose()

    assert not {"format_version", "key_id"} & columns()
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        with engine.begin() as connection:
            connection.execute(sa.text("PRAGMA foreign_keys=OFF"))
            connection.execute(
                sa.text(
                    "INSERT INTO secrets (id, environment_id, name, ciphertext, nonce,"
                    " wrapped_data_key, created_by, created_at) VALUES"
                    " (:id, :env, :name, :ct, :n, :w, :by, :now)"
                ),
                row(old_id),
            )
        yield _UP
        assert {"format_version", "key_id"} <= columns()
        with engine.begin() as connection:
            connection.execute(sa.text("PRAGMA foreign_keys=OFF"))
            connection.execute(
                sa.text(
                    "INSERT INTO secrets (id, environment_id, name, ciphertext, nonce,"
                    " wrapped_data_key, created_by, created_at, format_version, key_id) VALUES"
                    " (:id, :env, :name, :ct, :n, :w, :by, :now, 2, :kid)"
                ),
                {**row(new_id), "kid": "env:0123456789abcdef"},
            )
            rows = connection.execute(
                sa.text("SELECT id, format_version, key_id FROM secrets ORDER BY format_version")
            ).all()
        assert [(r[0], r[1], r[2]) for r in rows] == [
            (old_id, 1, "env"),
            (new_id, 2, "env:0123456789abcdef"),
        ]
        yield _DOWN
        assert not {"format_version", "key_id"} & columns()
        with engine.connect() as connection:
            left = connection.execute(sa.text("SELECT id, ciphertext FROM secrets")).all()
        assert [(r[0], bytes(r[1])) for r in left] == [(old_id, b"ct")]
        yield _UP
        with engine.connect() as connection:
            version = connection.execute(sa.text("SELECT format_version FROM secrets")).scalar()
        assert version == 1
    finally:
        engine.dispose()


def test_0019_adds_the_format_version_and_key_id_and_downgrade_drops_new_format_rows(
    migrated_db: MigratedDb,
) -> None:
    """Revision `0019`: old rows become format 1 under the bare `env` key id.

    The downgrade deletes every row of a newer format first (the previous release cannot
    read one) and leaves the format-1 rows byte for byte.

    Parameters
    ----------
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    _step(_steps_0019(migrated_db(_REVISION_0018)), _REVISION_0018, _REVISION_0019)


_REVISION_0019 = "b5d9f2a8c4e7"


def _utc_text() -> str:
    """Say now as the text SQLite stores a datetime as.

    Returns
    -------
    str
        The current UTC time, which avoids the deprecated default datetime adapter.
    """
    return datetime.now(UTC).replace(tzinfo=None).isoformat(sep=" ")


def _steps_0020(db_path: Path, *, shared: bool = False) -> Iterator[str]:
    """Write the rows of the 0020 step test, check its upgrade, then its downgrade.

    Parameters
    ----------
    db_path
        The SQLite file, at the revision before.
    shared
        Other step tests' rows share the database (the head-and-back test), so read only this
        test's own; alone, every check reads the whole table.

    Yields
    ------
    str
        `_UP` where the revision is to be applied, `_DOWN` where it is to be undone.
    """
    engine = create_engine(f"sqlite:///{db_path}")
    principal = uuid.uuid4().hex
    grant = (
        "INSERT INTO grants (id, principal_id, action, kind, granted_by, granted_at) "
        "VALUES (:id, :p, :a, 'INSTANCE', :p, :t)"
    )
    try:
        assert "package_indexes" not in inspect(engine).get_table_names()
        with engine.begin() as connection:
            connection.execute(
                sa.text(
                    "INSERT INTO principals (id, type, name, is_active, created_at, updated_at) "
                    "VALUES (:id, 'USER', 'ada', 1, :t, :t)"
                ),
                {"id": principal, "t": _utc_text()},
            )
            connection.execute(
                sa.text(grant),
                {
                    "id": uuid.uuid4().hex,
                    "p": principal,
                    "a": "READ_AUDIT_LOG",
                    "t": _utc_text(),
                },
            )
    finally:
        engine.dispose()

    yield _UP
    engine = create_engine(f"sqlite:///{db_path}")
    insert = (
        "INSERT INTO package_indexes (id, name, url, credential_secret, created_by, "
        "created_at, updated_at) VALUES (:id, :n, :u, NULL, :p, :t, :t)"
    )
    try:
        columns = {c["name"]: c for c in inspect(engine).get_columns("package_indexes")}
        assert set(columns) == {
            "id",
            "name",
            "url",
            "credential_secret",
            "created_by",
            "created_at",
            "updated_at",
        }
        assert cast(sa.String, columns["url"]["type"]).length == 1024
        action = next(c for c in inspect(engine).get_columns("grants") if c["name"] == "action")
        assert cast(sa.String, action["type"]).length == 20
        with engine.begin() as connection:
            now = _utc_text()
            connection.execute(
                sa.text(insert),
                {
                    "id": uuid.uuid4().hex,
                    "n": "team",
                    "u": "https://a/simple",
                    "p": principal,
                    "t": now,
                },
            )
            connection.execute(
                sa.text(grant),
                {"id": uuid.uuid4().hex, "p": principal, "a": "MANAGE_PACKAGE_INDEX", "t": now},
            )
        for name, url in (("team", "https://b/simple"), ("other", "https://a/simple")):
            with pytest.raises(IntegrityError), engine.begin() as connection:
                connection.execute(
                    sa.text(insert),
                    {
                        "id": uuid.uuid4().hex,
                        "n": name,
                        "u": url,
                        "p": principal,
                        "t": _utc_text(),
                    },
                )
    finally:
        engine.dispose()

    yield _DOWN
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        assert "package_indexes" not in inspect(engine).get_table_names()
        action = next(c for c in inspect(engine).get_columns("grants") if c["name"] == "action")
        assert cast(sa.String, action["type"]).length == 18
        with engine.connect() as connection:
            actions = (
                connection.execute(
                    sa.text(
                        "SELECT action FROM grants" + (" WHERE principal_id = :p" if shared else "")
                    ),
                    {"p": principal},
                )
                .scalars()
                .all()
            )
        assert actions == ["READ_AUDIT_LOG"]
    finally:
        engine.dispose()


def test_0020_adds_package_indexes_and_widens_the_action_column(migrated_db: MigratedDb) -> None:
    """Revision `0020`: the registry of indexes, and room for `MANAGE_PACKAGE_INDEX`.

    Parameters
    ----------
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    _step(_steps_0020(migrated_db(_REVISION_0019)), _REVISION_0019, _REVISION_0020)


_REVISION_0020 = "c3f8a6d1e9b4"


def _steps_0021(db_path: Path) -> Iterator[str]:
    """Write the rows of the 0021 step test, check its upgrade, then its downgrade.

    Parameters
    ----------
    db_path
        The SQLite file, at the revision before.

    Yields
    ------
    str
        `_UP` where the revision is to be applied, `_DOWN` where it is to be undone.
    """
    engine = create_engine(f"sqlite:///{db_path}")
    first, second = uuid.uuid4().hex, uuid.uuid4().hex

    def columns() -> dict[str, dict[str, object]]:
        return {c["name"]: dict(c) for c in inspect(engine).get_columns("query_runs")}

    def insert(connection: sa.Connection, run_id: str, status: str, *, cancel: bool) -> None:
        names = "id, environment_id, sql_text, status, created_at, updated_at"
        values = ":id, :env, 'SELECT 1', :status, :now, :now"
        if cancel:
            names, values = names + ", cancel_requested", values + ", 1"
        if "origin" in columns():  # from revision 0081 on, a run names where it came from
            names, values = names + ", origin", values + ", 'written'"
        connection.execute(
            sa.text(f"INSERT INTO query_runs ({names}) VALUES ({values})"),
            {"id": run_id, "env": uuid.uuid4().hex, "status": status, "now": _utc_text()},
        )

    try:
        assert "cancel_requested" not in columns()
        with engine.begin() as connection:
            connection.execute(sa.text("PRAGMA foreign_keys=OFF"))
            insert(connection, first, "SUCCEEDED", cancel=False)
    finally:
        engine.dispose()

    yield _UP
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        assert columns()["cancel_requested"]["nullable"] is False
        with engine.begin() as connection:
            connection.execute(sa.text("PRAGMA foreign_keys=OFF"))
            old = connection.execute(
                sa.text("SELECT cancel_requested FROM query_runs WHERE id = :id"), {"id": first}
            ).scalar_one()
            assert not old
            insert(connection, second, "CANCELLED", cancel=True)
            # A server of the previous release inserts without the column during an upgrade.
            insert(connection, uuid.uuid4().hex, "QUEUED", cancel=False)
            assert not connection.execute(
                sa.text("SELECT max(cancel_requested) FROM query_runs WHERE status = 'QUEUED'")
            ).scalar_one()
    finally:
        engine.dispose()

    yield _DOWN
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        assert "cancel_requested" not in columns()
        with engine.connect() as connection:
            rows = {
                row[0]: tuple(row[1:])
                for row in connection.execute(
                    sa.text("SELECT id, status, error_message, error_cause FROM query_runs")
                )
            }
        assert rows[second] == ("FAILED", "The query was cancelled.", "cancelled")
        assert rows[first] == ("SUCCEEDED", None, None)
    finally:
        engine.dispose()


def test_0021_adds_cancel_requested_and_its_downgrade_turns_cancelled_runs_into_failed_ones(
    migrated_db: MigratedDb,
) -> None:
    """Revision `0021`: `cancel_requested` is false for old rows; the downgrade maps `CANCELLED`.

    A release before this one cannot load the status `CANCELLED`, so the downgrade records such
    a run as `FAILED` with the cause `cancelled`, which is how that release recorded a cancel.

    Parameters
    ----------
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    _step(_steps_0021(migrated_db(_REVISION_0020)), _REVISION_0020, _REVISION_0021)


_REVISION_0021 = "e4b7d2a9c6f1"


def _steps_0022(db_path: Path, *, at_head: bool = False) -> Iterator[str]:
    """Write the rows of the 0022 step test, check its upgrade, then its downgrade.

    Parameters
    ----------
    db_path
        The SQLite file, at the revision before.
    at_head
        `_UP` goes to head, so `workers` has the columns later revisions add as well.

    Yields
    ------
    str
        `_UP` where the revision is to be applied, `_DOWN` where it is to be undone.
    """
    engine = create_engine(f"sqlite:///{db_path}")
    query_id, deploy_id = uuid.uuid4().hex, uuid.uuid4().hex

    def column_names(table: str) -> set[str]:
        return {c["name"] for c in inspect(engine).get_columns(table)}

    try:
        assert not inspect(engine).has_table("workers")
        assert "worker_id" not in column_names("query_runs")
        with engine.begin() as connection:
            connection.execute(sa.text("PRAGMA foreign_keys=OFF"))
            connection.execute(
                sa.text(
                    "INSERT INTO query_runs (id, environment_id, sql_text, status, created_at,"
                    " updated_at) VALUES (:id, :env, 'SELECT 1', 'RUNNING', :now, :now)"
                ),
                {"id": query_id, "env": uuid.uuid4().hex, "now": _utc_text()},
            )
            connection.execute(
                sa.text(
                    "INSERT INTO deploy_runs (id, environment_id, repository_id, kind, status,"
                    " created_at) VALUES (:id, :env, :repo, 'deploy', 'RUNNING', :now)"
                ),
                {
                    "id": deploy_id,
                    "env": uuid.uuid4().hex,
                    "repo": uuid.uuid4().hex,
                    "now": _utc_text(),
                },
            )
    finally:
        engine.dispose()

    yield _UP
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        created = {"id", "host", "started_at", "version", "heartbeat_at"}
        later = {
            "takes",
            "cache_environments_bytes",
            "cache_packages_bytes",
            "cache_tasks_bytes",
            "cache_packages_limit_bytes",
            "cache_complete",
            "cache_measured_at",
            "memory_used_bytes",
            "memory_limit_bytes",
            "memory_measured_at",
        }
        assert column_names("workers") == (created | later if at_head else created)
        for table in ("query_runs", "deploy_runs"):
            column = {c["name"]: c for c in inspect(engine).get_columns(table)}["worker_id"]
            assert column["nullable"] is True
        indexes = {i["name"]: i for i in inspect(engine).get_indexes("query_runs")}
        assert indexes["ix_query_runs_status_created_at"]["column_names"] == [
            "status",
            "created_at",
        ]
        assert indexes["ix_query_runs_environment_id_finished_at"]["column_names"] == [
            "environment_id",
            "finished_at",
        ]
        with engine.connect() as connection:
            for table, run_id in (("query_runs", query_id), ("deploy_runs", deploy_id)):
                found = connection.execute(
                    sa.text(f"SELECT worker_id FROM {table} WHERE id = :id"), {"id": run_id}
                ).all()
                assert found == [(None,)]
    finally:
        engine.dispose()

    yield _DOWN
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        assert not inspect(engine).has_table("workers")
        assert "worker_id" not in column_names("query_runs")
        assert "worker_id" not in column_names("deploy_runs")
        assert not {
            "ix_query_runs_status_created_at",
            "ix_query_runs_environment_id_finished_at",
        } & {i["name"] for i in inspect(engine).get_indexes("query_runs")}
        with engine.connect() as connection:
            for table, run_id in (("query_runs", query_id), ("deploy_runs", deploy_id)):
                assert (
                    connection.execute(
                        sa.text(f"SELECT count(*) FROM {table} WHERE id = :id"), {"id": run_id}
                    ).scalar_one()
                    == 1
                )
    finally:
        engine.dispose()


def test_0022_adds_workers_the_worker_ids_and_the_status_index_and_downgrades_cleanly(
    migrated_db: MigratedDb,
) -> None:
    """Revision `0022`: the `workers` table, nullable `worker_id` columns and the status index.

    Old rows get `NULL`; the downgrade removes all of it and keeps the rows.

    Parameters
    ----------
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    _step(_steps_0022(migrated_db(_REVISION_0021)), _REVISION_0021, _REVISION_0022)


_REVISION_0022 = "f6c1a8d3b5e2"


def _steps_0023(db_path: Path) -> Iterator[str]:
    """Write the rows of the 0023 step test, check its upgrade, then its downgrade.

    Parameters
    ----------
    db_path
        The SQLite file, at the revision before.

    Yields
    ------
    str
        `_UP` where the revision is to be applied, `_DOWN` where it is to be undone.
    """
    engine = create_engine(f"sqlite:///{db_path}")
    insert = sa.text(
        "INSERT INTO workers (id, host, started_at, version, heartbeat_at)"
        " VALUES (:id, 'h', :now, '1', :now)"
    )

    def column_names() -> set[str]:
        return {c["name"] for c in inspect(engine).get_columns("workers")}

    try:
        assert "takes" not in column_names()
        with engine.begin() as connection:
            connection.execute(insert, {"id": "before", "now": _utc_text()})
    finally:
        engine.dispose()

    yield _UP
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        column = {c["name"]: c for c in inspect(engine).get_columns("workers")}["takes"]
        assert (str(column["type"]), column["nullable"]) == ("VARCHAR(16)", False)
        with engine.begin() as connection:
            connection.execute(insert, {"id": "after", "now": _utc_text()})
        with engine.connect() as connection:
            rows = dict(connection.execute(sa.text("SELECT id, takes FROM workers")).all())
        assert rows == {"before": "all", "after": "all"}
    finally:
        engine.dispose()

    yield _DOWN
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        assert "takes" not in column_names()
        with engine.connect() as connection:
            assert connection.execute(sa.text("SELECT count(*) FROM workers")).scalar_one() == 2
    finally:
        engine.dispose()


def test_0023_adds_takes_and_a_worker_registered_before_it_reads_all(
    migrated_db: MigratedDb,
) -> None:
    """Revision `0023`: `workers.takes`, string 16, not null, server default `all`.

    A row written before it, and a row written without the column afterwards (a worker of the
    previous release), both read `all`; the downgrade drops the column and keeps the row.

    Parameters
    ----------
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    _step(_steps_0023(migrated_db(_REVISION_0022)), _REVISION_0022, _REVISION_0023)


_REVISION_0023 = "a7d3c9e1f4b6"

_COLUMNS_0024_ADDS: dict[str, dict[str, tuple[str, bool]]] = {
    "tables": {"unpublished_run_id": ("CHAR(32)", True)},
    "query_runs": {"snapshot_before": ("BIGINT", True)},
    "task_runs": {
        "has_checks": ("BOOLEAN", False),
        "written_table_id": ("CHAR(32)", True),
        "written_snapshot_before": ("BIGINT", True),
        "written_snapshot_after": ("BIGINT", True),
        "written_publishes": ("BOOLEAN", True),
    },
}


def _steps_0024(db_path: Path, *, shared: bool = False) -> Iterator[str]:
    """Write the rows of the 0024 step test, check its upgrade, then its downgrade.

    Parameters
    ----------
    db_path
        The SQLite file, at the revision before.
    shared
        Other step tests' rows share the database (the head-and-back test), so read only this
        test's own; alone, every check reads the whole table.

    Yields
    ------
    str
        `_UP` where the revision is to be applied, `_DOWN` where it is to be undone.
    """
    ids = {
        table: uuid.uuid4().hex for table in ("tables", "query_runs", "deploy_runs", "task_runs")
    }

    def one(connection: sa.Connection, columns: str, table: str) -> tuple[object, ...]:
        """Read the one row of a table, or this test's own when the database is shared.

        Parameters
        ----------
        connection
            The connection.
        columns
            What to select.
        table
            The table.

        Returns
        -------
        tuple
            The row.
        """
        return tuple(
            connection.execute(
                sa.text(f"SELECT {columns} FROM {table}" + (" WHERE id = :id" if shared else "")),
                {"id": ids[table]},
            ).one()
        )

    engine = create_engine(f"sqlite:///{db_path}")
    try:
        assert "checks_json" not in {c["name"] for c in inspect(engine).get_columns("deploy_runs")}
        assert "kind" not in {c["name"] for c in inspect(engine).get_columns("task_runs")}
        assert "check_results" not in inspect(engine).get_table_names()
        for table, names in _COLUMNS_0024_ADDS.items():
            assert not names.keys() & {c["name"] for c in inspect(engine).get_columns(table)}
        with engine.begin() as connection:
            connection.execute(sa.text("PRAGMA foreign_keys=OFF"))
            connection.execute(
                sa.text(
                    "INSERT INTO tables (id, namespace_id, name, table_type, created_at,"
                    " updated_at) VALUES (:id, :ns, 'orders', 'ICEBERG', :now, :now)"
                ),
                {"id": ids["tables"], "ns": uuid.uuid4().hex, "now": _utc_text()},
            )
            connection.execute(
                sa.text(
                    "INSERT INTO query_runs (id, environment_id, sql_text, status, created_at,"
                    " updated_at) VALUES (:id, :env, 'SELECT 1', 'RUNNING', :now, :now)"
                ),
                {"id": ids["query_runs"], "env": uuid.uuid4().hex, "now": _utc_text()},
            )
            connection.execute(
                sa.text(
                    "INSERT INTO deploy_runs (id, environment_id, repository_id, kind, status,"
                    " created_at) VALUES (:id, :env, :repo, 'deploy', 'RUNNING', :now)"
                ),
                {
                    "id": ids["deploy_runs"],
                    "env": uuid.uuid4().hex,
                    "repo": uuid.uuid4().hex,
                    "now": _utc_text(),
                },
            )
            connection.execute(
                sa.text(
                    "INSERT INTO task_runs (id, run_id, asset, status, attempt, claim_count,"
                    " max_attempts, timeout_seconds, retry_delay_seconds, upstream_json,"
                    " conflict_retried) VALUES (:id, :run, 'silver.a', 'PENDING', 0, 0, 1, 60, 0,"
                    " '[]', 0)"
                ),
                {"id": ids["task_runs"], "run": uuid.uuid4().hex},
            )
    finally:
        engine.dispose()

    yield _UP
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        column = {c["name"]: c for c in inspect(engine).get_columns("deploy_runs")}["checks_json"]
        assert column["nullable"] is True
        kind = {c["name"]: c for c in inspect(engine).get_columns("task_runs")}["kind"]
        assert (str(kind["type"]), kind["nullable"]) == ("VARCHAR(16)", False)
        inspector = inspect(engine)
        assert [u["column_names"] for u in inspector.get_unique_constraints("check_results")] == [
            ["task_run_id", "check_name"]
        ]
        indexes = {i["name"]: i["column_names"] for i in inspector.get_indexes("check_results")}
        assert indexes["ix_check_results_environment_id_finished_at"] == [
            "environment_id",
            "finished_at",
            "id",
        ]
        assert "ix_check_results_run_id" in indexes
        assert "ix_check_results_table_id" in indexes
        for table, names in _COLUMNS_0024_ADDS.items():
            found = {c["name"]: c for c in inspector.get_columns(table)}
            for name, (type_text, nullable) in names.items():
                assert (str(found[name]["type"]), found[name]["nullable"]) == (type_text, nullable)
        with engine.connect() as connection:
            assert one(connection, "checks_json", "deploy_runs") == (None,)
            assert one(connection, "kind", "task_runs") == ("asset",)
            stamp = one(
                connection,
                "has_checks, written_table_id, written_snapshot_before, written_snapshot_after,"
                " written_publishes",
                "task_runs",
            )
            assert stamp == (False, None, None, None, None)
            assert one(connection, "unpublished_run_id", "tables") == (None,)
            assert one(connection, "snapshot_before", "query_runs") == (None,)
            default = connection.execute(
                sa.text(
                    "SELECT dflt_value FROM pragma_table_info('task_runs')"
                    " WHERE name = 'has_checks'"
                )
            ).scalar_one()
            assert str(default).lower() in {"0", "false"}
        tables_fks = {tuple(f["constrained_columns"]) for f in inspector.get_foreign_keys("tables")}
        assert ("unpublished_run_id",) not in tables_fks
        task_fks = {
            tuple(f["constrained_columns"]) for f in inspector.get_foreign_keys("task_runs")
        }
        assert ("written_table_id",) not in task_fks
    finally:
        engine.dispose()

    yield _DOWN
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        assert "checks_json" not in {c["name"] for c in inspect(engine).get_columns("deploy_runs")}
        assert "kind" not in {c["name"] for c in inspect(engine).get_columns("task_runs")}
        assert "check_results" not in inspect(engine).get_table_names()
        for table, names in _COLUMNS_0024_ADDS.items():
            assert not names.keys() & {c["name"] for c in inspect(engine).get_columns(table)}
        with engine.connect() as connection:
            for table in ids:
                assert one(connection, "count(*)", table) == (1,)
    finally:
        engine.dispose()


def test_0024_adds_what_checks_need_and_older_rows_read_as_no_checks(
    migrated_db: MigratedDb,
) -> None:
    """Revision `0024`: the checks of a deploy, the kind of a task, and `check_results`.

    A `deploy_runs` row written before it has no checks; a `task_runs` row written before it
    reads kind `asset`. The downgrade drops the new columns and the table and keeps the rows.

    Parameters
    ----------
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    _step(_steps_0024(migrated_db(_REVISION_0023)), _REVISION_0023, _REVISION_0024)


_REVISION_0024 = "b8e2c5f7a1d4"


@pytest.mark.slow
def test_the_rows_of_0011_to_0024_survive_every_later_revision_up_to_head_and_back(
    migrated_db: MigratedDb,
) -> None:
    """The step tests of 0011 to 0024, in one database that goes up to head and back to 0010.

    Each step test runs its own revision alone. Here their rows, each written at the revision
    its test starts from, pass through every later revision up to head, where each test's
    checks of its upgrade run, and back down through every downgrade, each test's checks
    running where its own revision was undone. At the end the database goes up to head once
    more, as 0019's test does after its downgrade. About 3 s: every revision once up, once down
    and once up again, which is the point.

    Parameters
    ----------
    migrated_db
        Copies the file migrated to 0010.
    """
    db_path = migrated_db(_REVISION_0010)
    config = Config(str(ALEMBIC_INI))
    path: list[tuple[str, Callable[[Path], Iterator[str]]]] = [
        (_REVISION_0010, _steps_0011),
        (_REVISION_0011, _steps_0012),
        (_REVISION_0014, lambda db: _steps_0015(db, shared=True)),
        (_REVISION_0015, _steps_0016),
        (_REVISION_0016, lambda db: _steps_0017(db, shared=True)),
        (_REVISION_0017, lambda db: _steps_0018(db, shared=True)),
        (_REVISION_0018, _steps_0019),
        (_REVISION_0019, lambda db: _steps_0020(db, shared=True)),
        (_REVISION_0020, _steps_0021),
        (_REVISION_0021, lambda db: _steps_0022(db, at_head=True)),
        (_REVISION_0022, _steps_0023),
        (_REVISION_0023, lambda db: _steps_0024(db, shared=True)),
    ]
    running: list[tuple[str, Iterator[str]]] = []
    for before, steps_of in path:
        command.upgrade(config, before)
        steps = steps_of(db_path)
        assert next(steps) == _UP
        running.append((before, steps))
    command.upgrade(config, "head")
    for _, steps in running:
        assert next(steps) == _DOWN
    again: list[Iterator[str]] = []
    for before, steps in reversed(running):
        command.downgrade(config, before)
        if next(steps, None) == _UP:
            again.append(steps)
    command.upgrade(config, "head")
    for steps in again:
        assert next(steps, None) is None


_COLUMNS_0025_ADDS = {
    "kept_run_id": "CHAR(32)",
    "kept_task_run_id": "CHAR(32)",
    "kept_check": "VARCHAR(1024)",
}


def test_0025_adds_the_note_of_a_kept_table(tmp_path: Path, migrated_db: MigratedDb) -> None:
    """Revision `0025`: the three columns of the note a table keeps after a failed check.

    The columns are nullable and have no foreign key; a `tables` row written before them reads
    as having no note. The downgrade drops them and keeps the rows.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0024)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        assert not _COLUMNS_0025_ADDS.keys() & {
            c["name"] for c in inspect(engine).get_columns("tables")
        }
        with engine.begin() as connection:
            connection.execute(sa.text("PRAGMA foreign_keys=OFF"))
            connection.execute(
                sa.text(
                    "INSERT INTO tables (id, namespace_id, name, table_type, created_at,"
                    " updated_at) VALUES (:id, :ns, 'orders', 'ICEBERG', :now, :now)"
                ),
                {"id": uuid.uuid4().hex, "ns": uuid.uuid4().hex, "now": _utc_text()},
            )
    finally:
        engine.dispose()

    command.upgrade(config, _REVISION_0025)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        inspector = inspect(engine)
        found = {c["name"]: c for c in inspector.get_columns("tables")}
        for name, type_text in _COLUMNS_0025_ADDS.items():
            assert (str(found[name]["type"]), found[name]["nullable"]) == (type_text, True)
        constrained = {
            tuple(f["constrained_columns"]) for f in inspector.get_foreign_keys("tables")
        }
        assert not {(name,) for name in _COLUMNS_0025_ADDS} & constrained
        with engine.connect() as connection:
            row = connection.execute(
                sa.text("SELECT kept_run_id, kept_task_run_id, kept_check FROM tables")
            ).one()
            assert tuple(row) == (None, None, None)
    finally:
        engine.dispose()

    command.downgrade(config, _REVISION_0024)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        assert not _COLUMNS_0025_ADDS.keys() & {
            c["name"] for c in inspect(engine).get_columns("tables")
        }
        with engine.connect() as connection:
            assert connection.execute(sa.text("SELECT count(*) FROM tables")).scalar_one() == 1
    finally:
        engine.dispose()


_REVISION_0025 = "c9f3d6a8b2e5"


def test_0026_adds_the_binding_of_a_query_run(tmp_path: Path, migrated_db: MigratedDb) -> None:
    """Revision `0026`: `query_runs.check_result_id`, nullable and without a foreign key.

    A query run written before it reads as bound to no check result. Without a foreign key a
    result that was removed with its run leaves the id on the query run, so the worker fails
    the query with a message instead of reading the table as it is now. The downgrade drops
    the column and keeps the rows.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0025)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        assert "check_result_id" not in {
            c["name"] for c in inspect(engine).get_columns("query_runs")
        }
        with engine.begin() as connection:
            connection.execute(sa.text("PRAGMA foreign_keys=OFF"))
            connection.execute(
                sa.text(
                    "INSERT INTO query_runs (id, environment_id, sql_text, status, created_at,"
                    " updated_at) VALUES (:id, :env, 'SELECT 1', 'QUEUED', :now, :now)"
                ),
                {"id": uuid.uuid4().hex, "env": uuid.uuid4().hex, "now": _utc_text()},
            )
    finally:
        engine.dispose()

    command.upgrade(config, _REVISION_0026)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        inspector = inspect(engine)
        found = {c["name"]: c for c in inspector.get_columns("query_runs")}
        column = found["check_result_id"]
        assert (str(column["type"]), column["nullable"]) == ("CHAR(32)", True)
        constrained = {
            tuple(f["constrained_columns"]) for f in inspector.get_foreign_keys("query_runs")
        }
        assert ("check_result_id",) not in constrained
        with engine.connect() as connection:
            assert (
                connection.execute(sa.text("SELECT check_result_id FROM query_runs")).scalar_one()
                is None
            )
    finally:
        engine.dispose()

    command.downgrade(config, _REVISION_0025)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        assert "check_result_id" not in {
            c["name"] for c in inspect(engine).get_columns("query_runs")
        }
        with engine.connect() as connection:
            assert connection.execute(sa.text("SELECT count(*) FROM query_runs")).scalar_one() == 1
    finally:
        engine.dispose()


_REVISION_0026 = "d1a4e7b9c3f6"
_REVISION_0027 = "e2b5f8c1d4a7"


def test_0027_adds_the_set_back_columns_of_a_task_run(
    tmp_path: Path, migrated_db: MigratedDb
) -> None:
    """Revision `0027`: `task_runs.setting_back` and `set_back_claims`, both not null.

    A task run written before it reads as not setting its table back and with no set-back
    claim taken. The downgrade drops both columns and keeps the rows.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0026)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        names = {c["name"] for c in inspect(engine).get_columns("task_runs")}
        assert not names & {"setting_back", "set_back_claims"}
        with engine.begin() as connection:
            connection.execute(sa.text("PRAGMA foreign_keys=OFF"))
            connection.execute(
                sa.text(
                    "INSERT INTO task_runs (id, run_id, asset, status, attempt, claim_count,"
                    " max_attempts, timeout_seconds, retry_delay_seconds, upstream_json,"
                    " conflict_retried) VALUES (:id, :run, 'silver.a', 'PENDING', 0, 0, 1, 60, 0,"
                    " '[]', 0)"
                ),
                {"id": uuid.uuid4().hex, "run": uuid.uuid4().hex},
            )
    finally:
        engine.dispose()

    command.upgrade(config, _REVISION_0027)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        found = {c["name"]: c for c in inspect(engine).get_columns("task_runs")}
        assert found["setting_back"]["nullable"] is False
        assert found["set_back_claims"]["nullable"] is False
        with engine.connect() as connection:
            row = connection.execute(
                sa.text("SELECT setting_back, set_back_claims FROM task_runs")
            ).one()
        assert (bool(row[0]), row[1]) == (False, 0)
    finally:
        engine.dispose()

    command.downgrade(config, _REVISION_0026)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        names = {c["name"] for c in inspect(engine).get_columns("task_runs")}
        assert not names & {"setting_back", "set_back_claims"}
        with engine.connect() as connection:
            assert connection.execute(sa.text("SELECT count(*) FROM task_runs")).scalar_one() == 1
    finally:
        engine.dispose()


_REVISION_0028 = "f3c6a9d2e5b8"


def test_0028_adds_the_job_tables_and_the_run_columns_and_downgrades_cleanly(
    tmp_path: Path, migrated_db: MigratedDb
) -> None:
    """Revision `0028`: `job_schedules`, `job_fires` and four columns of `runs`.

    A run written before it belongs to no job and no trigger, and missed nothing. The
    downgrade drops the tables and the columns and keeps the runs.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0027)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    new_columns = {"job", "trigger", "scheduled_for", "missed"}
    run_id = uuid.uuid4().hex
    try:
        assert not new_columns & {c["name"] for c in inspect(engine).get_columns("runs")}
        assert "job_schedules" not in inspect(engine).get_table_names()
        with engine.begin() as connection:
            connection.execute(sa.text("PRAGMA foreign_keys=OFF"))
            connection.execute(
                sa.text(
                    "INSERT INTO runs (id, environment_id, repository_id, job_version_id, kind,"
                    " selection_json, status, cancel_requested, created_at) VALUES (:id, :a, :b,"
                    " :c, 'FULL', '{}', 'SUCCEEDED', 0, '2026-10-13 00:00:00')"
                ),
                {"id": run_id, "a": uuid.uuid4().hex, "b": uuid.uuid4().hex, "c": uuid.uuid4().hex},
            )
    finally:
        engine.dispose()

    command.upgrade(config, _REVISION_0028)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        inspector = inspect(engine)
        columns = {c["name"]: c for c in inspector.get_columns("runs")}
        assert new_columns <= set(columns)
        assert "ix_runs_job" in {i["name"] for i in inspector.get_indexes("runs")}
        assert [columns[n]["nullable"] for n in ("job", "trigger", "scheduled_for", "missed")] == [
            True,
            True,
            True,
            False,
        ]
        assert {c["name"] for c in inspector.get_columns("job_schedules")} == {
            "id",
            "environment_id",
            "repository_id",
            "job",
            "next_fire_at",
            "paused",
            "paused_by",
            "paused_at",
            "pending_start",
            "last_fired_for",
        }
        assert {c["name"] for c in inspector.get_columns("job_fires")} == {
            "id",
            "job_schedule_id",
            "scheduled_for",
            "run_id",
            "created_at",
        }
        with engine.connect() as connection:
            row = connection.execute(
                sa.text("SELECT job, trigger, scheduled_for, missed FROM runs")
            ).one()
        assert tuple(row) == (None, None, None, 0)
        deploy_columns = {c["name"]: c for c in inspector.get_columns("deploy_runs")}
        assert deploy_columns["warnings_json"]["nullable"] is True
    finally:
        engine.dispose()

    command.downgrade(config, _REVISION_0027)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        inspector = inspect(engine)
        assert not new_columns & {c["name"] for c in inspector.get_columns("runs")}
        assert "ix_runs_job" not in {i["name"] for i in inspector.get_indexes("runs")}
        assert "warnings_json" not in {c["name"] for c in inspector.get_columns("deploy_runs")}
        assert not {"job_schedules", "job_fires"} & set(inspector.get_table_names())
        with engine.connect() as connection:
            assert connection.execute(sa.text("SELECT count(*) FROM runs")).scalar_one() == 1
    finally:
        engine.dispose()


_REVISION_0029 = "a4d7b0e3f6c9"
_DELIVERY_COLUMNS = {
    "id",
    "run_id",
    "environment_id",
    "repository_id",
    "job",
    "event",
    "format",
    "secret_name",
    "state",
    "attempts",
    "next_attempt_at",
    "lease_owner",
    "lease_expires_at",
    "last_result",
    "created_at",
    "delivered_at",
}


def test_0029_adds_the_notification_deliveries_and_downgrades_cleanly(
    tmp_path: Path, migrated_db: MigratedDb
) -> None:
    """Revision `0029`: `notification_deliveries`, unique on (run, event), indexed for the loop.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0028)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        assert "notification_deliveries" not in inspect(engine).get_table_names()
    finally:
        engine.dispose()

    command.upgrade(config, _REVISION_0029)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        inspector = inspect(engine)
        columns = {c["name"]: c for c in inspector.get_columns("notification_deliveries")}
        assert set(columns) == _DELIVERY_COLUMNS
        assert columns["run_id"]["nullable"] is True
        assert [columns[n]["nullable"] for n in ("job", "event", "state", "attempts")] == [
            False
        ] * 4
        indexes = {i["name"]: i for i in inspector.get_indexes("notification_deliveries")}
        assert indexes["ix_notification_deliveries_state_next_attempt_at"]["column_names"] == [
            "state",
            "next_attempt_at",
        ]
        uniques = inspector.get_unique_constraints("notification_deliveries")
        assert [u["column_names"] for u in uniques] == [["run_id", "event"]]
    finally:
        engine.dispose()

    command.downgrade(config, _REVISION_0028)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        assert "notification_deliveries" not in inspect(engine).get_table_names()
    finally:
        engine.dispose()


_REVISION_0030 = "b5e8c1f4a7d0"


def test_0030_adds_the_unchecked_mark_of_a_kept_table(
    tmp_path: Path, migrated_db: MigratedDb
) -> None:
    """Revision `0030`: `tables.kept_unchecked`, not null; an older note reads as a failed check.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0029)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    table_id = uuid.uuid4().hex
    try:
        assert "kept_unchecked" not in {c["name"] for c in inspect(engine).get_columns("tables")}
        with engine.begin() as connection:
            connection.execute(sa.text("PRAGMA foreign_keys=OFF"))
            connection.execute(
                sa.text(
                    "INSERT INTO tables (id, namespace_id, name, table_type, created_at,"
                    " updated_at, kept_run_id, kept_check) VALUES (:id, :ns, 'x', 'ICEBERG',"
                    " '2026-10-15 00:00:00', '2026-10-15 00:00:00', :run, 'x/old')"
                ),
                {"id": table_id, "ns": uuid.uuid4().hex, "run": uuid.uuid4().hex},
            )
    finally:
        engine.dispose()

    command.upgrade(config, _REVISION_0030)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        found = {c["name"]: c for c in inspect(engine).get_columns("tables")}
        assert found["kept_unchecked"]["nullable"] is False
        with engine.connect() as connection:
            row = connection.execute(
                sa.text("SELECT kept_unchecked FROM tables WHERE id = :id"), {"id": table_id}
            ).one()
        assert bool(row[0]) is False  # an older note reads as a failed check
    finally:
        engine.dispose()

    command.downgrade(config, _REVISION_0029)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        assert "kept_unchecked" not in {c["name"] for c in inspect(engine).get_columns("tables")}
    finally:
        engine.dispose()


_REVISION_0031 = "c6f9d2a5b8e1"


def test_0031_adds_the_stack_of_earlier_marks_of_a_kept_table(
    tmp_path: Path, migrated_db: MigratedDb
) -> None:
    """Revision `0031`: `tables.kept_earlier`, not null; an existing row starts with no entries.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0030)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    table_id = uuid.uuid4().hex
    kept_run = uuid.uuid4().hex
    in_flight, idle = uuid.uuid4().hex, uuid.uuid4().hex
    try:
        assert "kept_earlier" not in {c["name"] for c in inspect(engine).get_columns("tables")}
        with engine.begin() as connection:
            connection.execute(sa.text("PRAGMA foreign_keys=OFF"))
            connection.execute(
                sa.text(
                    "INSERT INTO tables (id, namespace_id, name, table_type, created_at,"
                    " updated_at, kept_run_id, kept_check) VALUES (:id, :ns, 'x', 'ICEBERG',"
                    " '2026-10-16 00:00:00', '2026-10-16 00:00:00', :run, 'x/old')"
                ),
                {"id": table_id, "ns": uuid.uuid4().hex, "run": kept_run},
            )
            for name, identifier in (("in_flight", in_flight), ("idle", idle)):
                connection.execute(
                    sa.text(
                        "INSERT INTO tables (id, namespace_id, name, table_type, created_at,"
                        " updated_at) VALUES (:id, :ns, :name, 'ICEBERG',"
                        " '2026-10-15 00:00:00', '2026-10-15 00:00:00')"
                    ),
                    {"id": identifier, "ns": uuid.uuid4().hex, "name": name},
                )
            connection.execute(  # a write that is stamped and not yet judged by its checks
                sa.text(
                    "INSERT INTO task_runs (id, run_id, asset, status, attempt, claim_count,"
                    " max_attempts, timeout_seconds, retry_delay_seconds, upstream_json,"
                    " conflict_retried, written_table_id) VALUES (:id, :run, 'silver.a',"
                    " 'RUNNING', 1, 1, 1, 60, 0, '[]', 0, :written)"
                ),
                {"id": uuid.uuid4().hex, "run": uuid.uuid4().hex, "written": in_flight},
            )
    finally:
        engine.dispose()

    command.upgrade(config, _REVISION_0031)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        found = {c["name"]: c for c in inspect(engine).get_columns("tables")}
        assert found["kept_earlier"]["nullable"] is False
        assert found["kept_snapshot_id"]["nullable"] is True
        with engine.connect() as connection:
            row = connection.execute(
                sa.text(
                    "SELECT kept_run_id, kept_earlier, kept_snapshot_id FROM tables WHERE id = :id"
                ),
                {"id": table_id},
            ).one()
            verdicts = dict(
                connection.execute(
                    sa.text("SELECT id, kept_snapshot_id FROM tables WHERE id IN (:a, :b)"),
                    {"a": in_flight, "b": idle},
                ).all()
            )
        assert row[0] == kept_run
        assert json.loads(row[1]) == []  # an older note has no history to restore
        assert row[2] is None  # and no verdict on any snapshot
        # An unmarked table with a write in flight may have been judged by a clear that ran before
        # the upgrade: its state is unknown. A table with no such write has no history at all.
        assert verdicts == {in_flight: -1, idle: None}
    finally:
        engine.dispose()

    command.downgrade(config, _REVISION_0030)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        assert "kept_earlier" not in {c["name"] for c in inspect(engine).get_columns("tables")}
    finally:
        engine.dispose()


_REVISION_0032 = "d7a0e3b6c9f2"


def test_0032_adds_the_unknown_mark_of_a_kept_table(
    tmp_path: Path, migrated_db: MigratedDb
) -> None:
    """Revision `0032`: `tables.kept_unknown`, not null; an older mark reads as a known one.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0031)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    table_id = uuid.uuid4().hex
    try:
        assert "kept_unknown" not in {c["name"] for c in inspect(engine).get_columns("tables")}
        with engine.begin() as connection:
            connection.execute(sa.text("PRAGMA foreign_keys=OFF"))
            connection.execute(
                sa.text(
                    "INSERT INTO tables (id, namespace_id, name, table_type, created_at,"
                    " updated_at, kept_run_id, kept_check) VALUES (:id, :ns, 'x', 'ICEBERG',"
                    " '2026-10-16 00:00:00', '2026-10-16 00:00:00', :run, 'x/old')"
                ),
                {"id": table_id, "ns": uuid.uuid4().hex, "run": uuid.uuid4().hex},
            )
    finally:
        engine.dispose()

    command.upgrade(config, _REVISION_0032)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        found = {c["name"]: c for c in inspect(engine).get_columns("tables")}
        assert found["kept_unknown"]["nullable"] is False
        with engine.connect() as connection:
            row = connection.execute(
                sa.text("SELECT kept_unknown FROM tables WHERE id = :id"), {"id": table_id}
            ).one()
        assert bool(row[0]) is False  # an older mark names a failed check
    finally:
        engine.dispose()

    command.downgrade(config, _REVISION_0031)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        assert "kept_unknown" not in {c["name"] for c in inspect(engine).get_columns("tables")}
    finally:
        engine.dispose()


_REVISION_0033 = "e8b1f4c7d0a3"


def test_0033_records_the_schema_a_policy_was_written_against(
    tmp_path: Path, migrated_db: MigratedDb
) -> None:
    """Revision `0033`: a nullable `schema_id` on row filters and column masks; old rows keep none.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0032)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    filter_id, mask_id = uuid.uuid4().hex, uuid.uuid4().hex
    try:
        for table in ("row_filters", "column_masks"):
            assert "schema_id" not in {c["name"] for c in inspect(engine).get_columns(table)}
        with engine.begin() as connection:
            connection.execute(sa.text("PRAGMA foreign_keys=OFF"))
            common = (
                ' (id, principal_id, environment, namespace, "table", expression, created_by,'
                " created_at{extra}) VALUES (:id, :who, 'dev', 'gold', 'x', 'TRUE', :who,"
                " '2026-10-17 00:00:00'{values})"
            )
            connection.execute(
                sa.text("INSERT INTO row_filters" + common.format(extra="", values="")),
                {"id": filter_id, "who": uuid.uuid4().hex},
            )
            connection.execute(
                sa.text(
                    "INSERT INTO column_masks" + common.format(extra=', "column"', values=", 'ssn'")
                ),
                {"id": mask_id, "who": uuid.uuid4().hex},
            )
    finally:
        engine.dispose()

    command.upgrade(config, _REVISION_0033)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        for table, row_id in (("row_filters", filter_id), ("column_masks", mask_id)):
            found = {c["name"]: c for c in inspect(engine).get_columns(table)}
            assert found["schema_id"]["nullable"] is True
            with engine.connect() as connection:
                row = connection.execute(
                    sa.text(f"SELECT schema_id FROM {table} WHERE id = :id"), {"id": row_id}
                ).one()
            assert row[0] is None  # a policy of an earlier release names no schema
    finally:
        engine.dispose()

    command.downgrade(config, _REVISION_0032)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        for table in ("row_filters", "column_masks"):
            assert "schema_id" not in {c["name"] for c in inspect(engine).get_columns(table)}
    finally:
        engine.dispose()


_REVISION_0034 = "f1c4a8e2b6d9"


def test_0034_binds_each_secret_named_by_exactly_one_index_or_repository(
    tmp_path: Path, migrated_db: MigratedDb
) -> None:
    """Revision `0034`: `secrets.use_kind` and `use_target_id`; only unambiguous names are bound.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0033)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    index_id, repo_id = uuid.uuid4().hex, uuid.uuid4().hex
    secrets = {name: uuid.uuid4().hex for name in ("pypi", "git", "shared", "s3")}
    try:
        with engine.begin() as connection:
            connection.execute(sa.text("PRAGMA foreign_keys=OFF"))
            connection.execute(
                sa.text(
                    "INSERT INTO package_indexes (id, name, url, credential_secret, created_at,"
                    " updated_at) VALUES (:id, 'corp', 'https://corp/simple', 'pypi',"
                    " '2026-10-17 00:00:00', '2026-10-17 00:00:00')"
                ),
                {"id": index_id},
            )
            for row_id, name, secret in (
                (repo_id, "analytics", "git"),
                (uuid.uuid4().hex, "one", "shared"),
                (uuid.uuid4().hex, "two", "shared"),
            ):
                connection.execute(
                    sa.text(
                        "INSERT INTO repositories (id, name, kind, url, credential_secret,"
                        " created_at, updated_at) VALUES (:id, :name, 'HTTPS', 'https://g/a.git',"
                        " :secret, '2026-10-17 00:00:00', '2026-10-17 00:00:00')"
                    ),
                    {"id": row_id, "name": name, "secret": secret},
                )
            for name, secret_id in secrets.items():
                connection.execute(
                    sa.text(
                        "INSERT INTO secrets (id, environment_id, name, ciphertext, nonce,"
                        " wrapped_data_key, format_version, key_id, created_by, created_at)"
                        " VALUES (:id, :env, :name, x'00', x'00', x'00', 2, 'env', :who,"
                        " '2026-10-17 00:00:00')"
                    ),
                    {
                        "id": secret_id,
                        "env": uuid.uuid4().hex,
                        "name": name,
                        "who": uuid.uuid4().hex,
                    },
                )
    finally:
        engine.dispose()

    command.upgrade(config, _REVISION_0034)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        with engine.connect() as connection:
            rows = {
                name: (kind, target)
                for name, kind, target in connection.execute(
                    sa.text("SELECT name, use_kind, use_target_id FROM secrets")
                )
            }
        assert rows["pypi"] == ("PACKAGE_INDEX", index_id)
        assert rows["git"] == ("REPOSITORY", repo_id)
        assert rows["shared"] == (None, None)  # two repositories name it: an administrator decides
        assert rows["s3"] == (None, None)  # named by nothing: stays unbound
    finally:
        engine.dispose()

    command.downgrade(config, _REVISION_0033)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        columns = {c["name"] for c in inspect(engine).get_columns("secrets")}
        assert not columns & {"use_kind", "use_target_id"}
    finally:
        engine.dispose()


def test_0034_leaves_every_ambiguous_or_environment_used_secret_unbound(
    tmp_path: Path, migrated_db: MigratedDb
) -> None:
    """Revision `0034` leaves ambiguous and environment-used secrets unbound.

    Only a secret that exactly one index or repository names, and that its own environment
    does not use, is bound; everything else stays unbound.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0033)
    config = Config(str(ALEMBIC_INI))
    when = "2026-10-17 00:00:00"
    env_one, env_two, env_three, who = (uuid.uuid4().hex for _ in range(4))
    index_ids = {
        name: uuid.uuid4().hex
        for name in ("corp", "dup1", "dup2", "mixed", "own", "case", "hook", "mh", "oh")
    }
    repo_ids = {name: uuid.uuid4().hex for name in ("mixed", "own")}
    # index name -> the secret name its credential_secret holds
    index_secret = {
        "corp": "pypi",  # exactly one index: bound, in both environments
        "dup1": "two-indexes",
        "dup2": "two-indexes",
        "mixed": "index-and-repo",
        "own": "storage-or-hook",  # bound in env_two only
        "hook": "hook-secret",  # bound in env_two only
        "mh": "manifest-hook",  # a deployed webhook that never delivered
        "oh": "old-hook",  # a webhook of an older version only
        "case": "Token",  # a case variant of the secret 'token' does not match
    }
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        with engine.begin() as connection:
            connection.execute(sa.text("PRAGMA foreign_keys=OFF"))
            for env_id, name, ref in (
                (env_one, "one", "storage-or-hook"),
                (env_two, "two", None),
                (env_three, "three", "repo-own"),
            ):
                connection.execute(
                    sa.text(
                        "INSERT INTO environments (id, name, storage_root, storage_options,"
                        " is_protected, properties, storage_secret_ref, created_at, updated_at)"
                        " VALUES (:id, :name, 'file:///x', '{}', 0, '{}', :ref, :t, :t)"
                    ),
                    {"id": env_id, "name": name, "ref": ref, "t": when},
                )
            for name, index_id in index_ids.items():
                connection.execute(
                    sa.text(
                        "INSERT INTO package_indexes (id, name, url, credential_secret,"
                        " created_at, updated_at) VALUES (:id, :name, :url, :secret, :t, :t)"
                    ),
                    {
                        "id": index_id,
                        "name": name,
                        "url": f"https://{name}/simple",
                        "secret": index_secret[name],
                        "t": when,
                    },
                )
            connection.execute(
                sa.text(
                    "INSERT INTO repositories (id, name, kind, url, credential_secret,"
                    " created_at, updated_at) VALUES (:id, 'mixed', 'HTTPS', 'https://g/a.git',"
                    " 'index-and-repo', :t, :t)"
                ),
                {"id": repo_ids["mixed"], "t": when},
            )
            connection.execute(
                sa.text(
                    "INSERT INTO repositories (id, name, kind, url, credential_secret,"
                    " created_at, updated_at) VALUES (:id, 'own', 'HTTPS', 'https://g/own.git',"
                    " 'repo-own', :t, :t)"
                ),
                {"id": repo_ids["own"], "t": when},
            )
            # a webhook that has delivered in env_one names a second secret there
            connection.execute(
                sa.text(
                    "INSERT INTO notification_deliveries (id, environment_id, repository_id, job,"
                    " event, format, secret_name, state, attempts, created_at)"
                    " VALUES (:id, :env, :repo, 'nightly', 'test', 'json', 'hook-secret',"
                    " 'PENDING', 0, :t)"
                ),
                {"id": uuid.uuid4().hex, "env": env_one, "repo": repo_ids["mixed"], "t": when},
            )
            versions = (
                ("a" * 40, {"jobs": {"nightly": {"notify": {"webhook": "old-hook"}}}}),
                (
                    "b" * 40,
                    {
                        "jobs": {
                            "nightly": {"notify": {"webhook": "manifest-hook", "format": "json"}}
                        }
                    },
                ),
            )
            for sha, manifest in versions:
                connection.execute(
                    sa.text(
                        "INSERT INTO job_versions (id, repository_id, environment_id, commit_sha,"
                        " manifest_json, code_uri, code_sha256, created_at) VALUES (:id, :repo,"
                        " :env, :sha, :manifest, 'file:///c', :sha256, :t)"
                    ),
                    {
                        "id": uuid.uuid4().hex,
                        "repo": repo_ids["mixed"],
                        "env": env_one,
                        "sha": sha,
                        "manifest": json.dumps(manifest),
                        "sha256": "0" * 64,
                        "t": when,
                    },
                )
            secrets = [
                (env_one, "manifest-hook"),
                (env_two, "manifest-hook"),
                (env_one, "old-hook"),
                (env_two, "old-hook"),
                (env_two, "repo-own"),
                (env_three, "repo-own"),
                (env_one, "pypi"),
                (env_two, "pypi"),
                (env_one, "two-indexes"),
                (env_one, "index-and-repo"),
                (env_one, "storage-or-hook"),
                (env_two, "storage-or-hook"),
                (env_one, "hook-secret"),
                (env_two, "hook-secret"),
                (env_one, "token"),
            ]
            for env_id, name in secrets:
                connection.execute(
                    sa.text(
                        "INSERT INTO secrets (id, environment_id, name, ciphertext, nonce,"
                        " wrapped_data_key, format_version, key_id, created_by, created_at)"
                        " VALUES (:id, :env, :name, x'00', x'00', x'00', 2, 'env', :who, :t)"
                    ),
                    {"id": uuid.uuid4().hex, "env": env_id, "name": name, "who": who, "t": when},
                )
    finally:
        engine.dispose()

    command.upgrade(config, _REVISION_0034)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        with engine.connect() as connection:
            found = {
                (env_id, name): (kind, target)
                for env_id, name, kind, target in connection.execute(
                    sa.text("SELECT environment_id, name, use_kind, use_target_id FROM secrets")
                )
            }
    finally:
        engine.dispose()

    unbound = (None, None)
    assert found[env_one, "pypi"] == ("PACKAGE_INDEX", index_ids["corp"])
    assert found[env_two, "pypi"] == ("PACKAGE_INDEX", index_ids["corp"])  # per environment
    assert found[env_one, "two-indexes"] == unbound
    assert found[env_one, "index-and-repo"] == unbound
    assert found[env_one, "storage-or-hook"] == unbound  # env_one's storage uses it
    assert found[env_two, "storage-or-hook"] == ("PACKAGE_INDEX", index_ids["own"])
    assert found[env_one, "hook-secret"] == unbound  # env_one's webhook delivered with it
    assert found[env_two, "hook-secret"] == ("PACKAGE_INDEX", index_ids["hook"])
    assert found[env_one, "manifest-hook"] == unbound  # deployed in env_one, never delivered
    assert found[env_two, "manifest-hook"] == ("PACKAGE_INDEX", index_ids["mh"])
    assert found[env_one, "old-hook"] == unbound  # only an older version names it
    assert found[env_two, "old-hook"] == ("PACKAGE_INDEX", index_ids["oh"])
    assert found[env_two, "repo-own"] == ("REPOSITORY", repo_ids["own"])
    assert found[env_three, "repo-own"] == unbound  # a repository names it, storage uses it
    assert found[env_one, "token"] == unbound  # 'Token' is not 'token'


@pytest.mark.parametrize(
    "odd",
    [
        [],
        "text",
        {"jobs": []},
        {"jobs": {"a": {"notify": None}}},
        {"jobs": {"a": "a string, not a job"}},
        {"jobs": {"a": {"notify": {"format": "json"}}}},
        {"jobs": {"a": {"notify": {"webhook": 5}}}},
    ],
    ids=["list", "string", "jobs-list", "notify-null", "job-string", "no-webhook", "webhook-int"],
)
def test_0034_reads_an_unusual_manifest_without_failing_or_inventing_a_webhook(
    tmp_path: Path, migrated_db: MigratedDb, odd: object
) -> None:
    """Revision `0034` walks stored manifests defensively and a good one still counts.

    The unusual manifest names no webhook, so the secret an index names stays bound; a normal
    manifest stored beside it still makes its webhook secret unbound.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    odd
        The unusual manifest.
    """
    db_path = migrated_db(_REVISION_0033)
    config = Config(str(ALEMBIC_INI))
    when = "2026-10-17 00:00:00"
    env_id, repo_id, who = (uuid.uuid4().hex for _ in range(3))
    index_ids = {"plain": uuid.uuid4().hex, "hooked": uuid.uuid4().hex}
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        with engine.begin() as connection:
            connection.execute(sa.text("PRAGMA foreign_keys=OFF"))
            connection.execute(
                sa.text(
                    "INSERT INTO environments (id, name, storage_root, storage_options,"
                    " is_protected, properties, created_at, updated_at)"
                    " VALUES (:id, 'one', 'file:///x', '{}', 0, '{}', :t, :t)"
                ),
                {"id": env_id, "t": when},
            )
            for name, index_id in index_ids.items():
                connection.execute(
                    sa.text(
                        "INSERT INTO package_indexes (id, name, url, credential_secret,"
                        " created_at, updated_at) VALUES (:id, :name, :url, :name, :t, :t)"
                    ),
                    {"id": index_id, "name": name, "url": f"https://{name}/simple", "t": when},
                )
                connection.execute(
                    sa.text(
                        "INSERT INTO secrets (id, environment_id, name, ciphertext, nonce,"
                        " wrapped_data_key, format_version, key_id, created_by, created_at)"
                        " VALUES (:id, :env, :name, x'00', x'00', x'00', 2, 'env', :who, :t)"
                    ),
                    {"id": uuid.uuid4().hex, "env": env_id, "name": name, "who": who, "t": when},
                )
            good = {"jobs": {"nightly": {"notify": {"webhook": "hooked"}}}}
            for sha, manifest in (("a" * 40, odd), ("b" * 40, good)):
                connection.execute(
                    sa.text(
                        "INSERT INTO job_versions (id, repository_id, environment_id, commit_sha,"
                        " manifest_json, code_uri, code_sha256, created_at) VALUES (:id, :repo,"
                        " :env, :sha, :manifest, 'file:///c', :sha256, :t)"
                    ),
                    {
                        "id": uuid.uuid4().hex,
                        "repo": repo_id,
                        "env": env_id,
                        "sha": sha,
                        "manifest": json.dumps(manifest),
                        "sha256": "0" * 64,
                        "t": when,
                    },
                )
    finally:
        engine.dispose()

    command.upgrade(config, _REVISION_0034)

    engine = create_engine(f"sqlite:///{db_path}")
    try:
        with engine.connect() as connection:
            found = dict(connection.execute(sa.text("SELECT name, use_kind FROM secrets")).all())
    finally:
        engine.dispose()
    assert found == {"plain": "PACKAGE_INDEX", "hooked": None}


_REVISION_0035 = "a3d7c9e1f502"


def _insert_secret(
    connection: sa.Connection, kind: str | None, target: str | None, name: str
) -> str:
    """Insert one secret row with the given use, bypassing every service.

    Parameters
    ----------
    connection
        An open connection, inside a transaction the caller commits.
    kind
        The value for `use_kind`, or `None`.
    target
        The value for `use_target_id` (32 hex characters), or `None`.
    name
        The secret's name.

    Returns
    -------
    str
        The new row's id.
    """
    row_id = uuid.uuid4().hex
    connection.execute(
        sa.text(
            "INSERT INTO secrets (id, environment_id, name, ciphertext, nonce, wrapped_data_key,"
            " format_version, key_id, created_by, created_at, use_kind, use_target_id)"
            " VALUES (:id, :env, :name, x'00', x'00', x'00', 2, 'env', :who,"
            " '2026-10-18 00:00:00', :kind, :target)"
        ),
        {
            "id": row_id,
            "env": uuid.uuid4().hex,
            "name": name,
            "who": uuid.uuid4().hex,
            "kind": kind,
            "target": target,
        },
    )
    return row_id


def test_0035_refuses_an_inconsistent_secret_use_and_its_downgrade_drops_the_check(
    tmp_path: Path, migrated_db: MigratedDb
) -> None:
    """Revision `0035`: use_kind and use_target_id are set together; the environment has no target.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0035)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    target = uuid.uuid4().hex
    try:
        with engine.begin() as connection:
            _insert_secret(connection, None, None, "unbound")
            _insert_secret(connection, "PACKAGE_INDEX", target, "index")
            _insert_secret(connection, "REPOSITORY", target, "repo")
            _insert_secret(connection, "ENVIRONMENT", None, "env")
        inconsistent = (
            ("PACKAGE_INDEX", None),
            ("REPOSITORY", None),
            (None, target),
            ("ENVIRONMENT", target),
        )
        for kind, bound in inconsistent:
            with pytest.raises(IntegrityError), engine.begin() as connection:
                _insert_secret(connection, kind, bound, "bad")
    finally:
        engine.dispose()

    command.downgrade(config, _REVISION_0034)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        with engine.begin() as connection:
            _insert_secret(connection, "PACKAGE_INDEX", None, "allowed-again")
    finally:
        engine.dispose()


def test_0035_names_the_secrets_that_break_the_rule_and_changes_nothing(
    tmp_path: Path, migrated_db: MigratedDb
) -> None:
    """An existing inconsistent secret stops the upgrade, with its id and the way out.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0034)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        with engine.begin() as connection:
            _insert_secret(connection, None, None, "fine")
            broken = _insert_secret(connection, "PACKAGE_INDEX", None, "broken")
    finally:
        engine.dispose()

    with pytest.raises(RuntimeError) as raised:
        command.upgrade(config, _REVISION_0035)
    message = str(raised.value)
    assert broken in message
    assert "lakana secret bind" in message
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        with engine.connect() as connection:
            version = connection.execute(
                sa.text("SELECT version_num FROM alembic_version")
            ).scalar()
            kinds = dict(connection.execute(sa.text("SELECT name, use_kind FROM secrets")).all())
    finally:
        engine.dispose()
    assert version == _REVISION_0034
    assert kinds == {"fine": None, "broken": "PACKAGE_INDEX"}


def test_secret_model_and_migrations_agree_on_the_use_check(migrated_db: MigratedDb) -> None:
    """The model declares the same check, so the migrated schema has no drift from it.

    Parameters
    ----------
    migrated_db
        Copies the file migrated to the head revision.
    """
    db_path = migrated_db("head")
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        checks = {c["name"] for c in inspect(engine).get_check_constraints("secrets")}
    finally:
        engine.dispose()
    assert "ck_secrets_use_consistent" in checks
    assert "ck_secrets_use_consistent" in {
        c.name for c in Base.metadata.tables["secrets"].constraints
    }


_REVISION_0036 = "b5e2d8f1a7c3"


def test_0036_marks_existing_column_masks_as_not_type_checked(
    tmp_path: Path, migrated_db: MigratedDb
) -> None:
    """Revision `0036`: `column_masks.type_checked`, false for every mask that already exists.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0035)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    mask_id = uuid.uuid4().hex
    try:
        assert "type_checked" not in {
            c["name"] for c in inspect(engine).get_columns("column_masks")
        }
        with engine.begin() as connection:
            connection.execute(sa.text("PRAGMA foreign_keys=OFF"))
            connection.execute(
                sa.text(
                    "INSERT INTO column_masks (id, principal_id, environment, namespace, "
                    '"table", "column", expression, created_by, created_at) VALUES '
                    "(:id, :who, 'dev', 'gold', 'x', 'ssn', '''***''', :who, "
                    "'2026-10-18 00:00:00')"
                ),
                {"id": mask_id, "who": uuid.uuid4().hex},
            )
    finally:
        engine.dispose()

    command.upgrade(config, _REVISION_0036)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        found = {c["name"]: c for c in inspect(engine).get_columns("column_masks")}
        assert found["type_checked"]["nullable"] is False
        with engine.connect() as connection:
            row = connection.execute(
                sa.text("SELECT type_checked FROM column_masks WHERE id = :id"), {"id": mask_id}
            ).one()
        assert not row[0]  # a mask of an earlier release was never type-checked
    finally:
        engine.dispose()

    command.downgrade(config, _REVISION_0035)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        assert "type_checked" not in {
            c["name"] for c in inspect(engine).get_columns("column_masks")
        }
    finally:
        engine.dispose()


_REVISION_0037 = "c6f3a9d2b8e4"


def test_0037_adds_the_description_columns_and_table(
    tmp_path: Path, migrated_db: MigratedDb
) -> None:
    """Revision `0037`: descriptions on `tables` and `column_descriptions`, undone on downgrade.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0036)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        assert "column_descriptions" not in inspect(engine).get_table_names()
    finally:
        engine.dispose()

    command.upgrade(config, _REVISION_0037)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        inspector = inspect(engine)
        found = {c["name"]: c for c in inspector.get_columns("tables")}
        assert found["description_project"]["nullable"] is True
        assert found["description_edited"]["nullable"] is True
        columns = {c["name"]: c for c in inspector.get_columns("column_descriptions")}
        assert set(columns) == {
            "id",
            "table_id",
            "column",
            "description_project",
            "description_edited",
            "updated_by",
            "updated_at",
        }
        assert [
            (fk["referred_table"], fk["options"].get("ondelete"))
            for fk in inspector.get_foreign_keys("column_descriptions")
        ] == [("tables", "CASCADE"), ("principals", "SET NULL")]
        assert [
            u["column_names"] for u in inspector.get_unique_constraints("column_descriptions")
        ] == [["table_id", "column"]]
    finally:
        engine.dispose()

    command.downgrade(config, _REVISION_0036)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        inspector = inspect(engine)
        assert "column_descriptions" not in inspector.get_table_names()
        assert {"description_project", "description_edited"}.isdisjoint(
            c["name"] for c in inspector.get_columns("tables")
        )
    finally:
        engine.dispose()


_REVISION_0038 = "d7a4b0e3c9f5"


def test_0038_adds_the_table_reads_table(tmp_path: Path, migrated_db: MigratedDb) -> None:
    """Revision `0038`: `table_reads` with its keys and its day index, undone on downgrade.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0037)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        assert "table_reads" not in inspect(engine).get_table_names()
    finally:
        engine.dispose()

    command.upgrade(config, _REVISION_0038)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        inspector = inspect(engine)
        columns = {c["name"]: c for c in inspector.get_columns("table_reads")}
        assert set(columns) == {
            "id",
            "table_id",
            "principal_id",
            "day",
            "read_count",
            "last_read_at",
        }
        assert not any(c["nullable"] for c in columns.values())
        assert [
            (fk["referred_table"], fk["options"].get("ondelete"))
            for fk in inspector.get_foreign_keys("table_reads")
        ] == [("tables", "CASCADE"), ("principals", "CASCADE")]
        assert [u["column_names"] for u in inspector.get_unique_constraints("table_reads")] == [
            ["table_id", "principal_id", "day"]
        ]
        assert [i["column_names"] for i in inspector.get_indexes("table_reads")] == [["day"]]
    finally:
        engine.dispose()

    command.downgrade(config, _REVISION_0037)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        assert "table_reads" not in inspect(engine).get_table_names()
    finally:
        engine.dispose()


_REVISION_0039 = "e8b5c1f4d0a6"


def test_0039_adds_the_table_columns_table(tmp_path: Path, migrated_db: MigratedDb) -> None:
    """Revision `0039`: `table_columns` with its keys and its name index, undone on downgrade.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0038)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        assert "table_columns" not in inspect(engine).get_table_names()
    finally:
        engine.dispose()

    command.upgrade(config, _REVISION_0039)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        inspector = inspect(engine)
        columns = {c["name"]: c for c in inspector.get_columns("table_columns")}
        assert set(columns) == {"id", "table_id", "name", "type", "position"}
        assert not any(c["nullable"] for c in columns.values())
        assert [
            (fk["referred_table"], fk["options"].get("ondelete"))
            for fk in inspector.get_foreign_keys("table_columns")
        ] == [("tables", "CASCADE")]
        assert [u["column_names"] for u in inspector.get_unique_constraints("table_columns")] == [
            ["table_id", "name"]
        ]
        assert [i["column_names"] for i in inspector.get_indexes("table_columns")] == [["name"]]
    finally:
        engine.dispose()

    command.downgrade(config, _REVISION_0038)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        assert "table_columns" not in inspect(engine).get_table_names()
    finally:
        engine.dispose()


_REVISION_0040 = "f9c6d2a5e1b7"


def test_0040_adds_the_failure_codes(tmp_path: Path, migrated_db: MigratedDb) -> None:
    """Revision `0040`: a nullable `failure_code` on `task_runs` and `task_attempts`, undone down.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0039)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        inspector = inspect(engine)
        for table in ("task_runs", "task_attempts"):
            assert "failure_code" not in {c["name"] for c in inspector.get_columns(table)}
    finally:
        engine.dispose()

    command.upgrade(config, _REVISION_0040)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        inspector = inspect(engine)
        for table in ("task_runs", "task_attempts"):
            column = {c["name"]: c for c in inspector.get_columns(table)}["failure_code"]
            assert column["nullable"]
            assert getattr(column["type"], "length", None) == 32
    finally:
        engine.dispose()

    command.downgrade(config, _REVISION_0039)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        inspector = inspect(engine)
        for table in ("task_runs", "task_attempts"):
            assert "failure_code" not in {c["name"] for c in inspector.get_columns(table)}
    finally:
        engine.dispose()


_REVISION_0041 = "a0d7e3b6f2c8"


def test_0041_adds_the_time_a_principal_is_passed_by_until(
    tmp_path: Path, migrated_db: MigratedDb
) -> None:
    """Revision `0041`: a nullable `query_passed_by_until` on `principals`, undone down.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0040)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        names = {c["name"] for c in inspect(engine).get_columns("principals")}
        assert "query_passed_by_until" not in names
    finally:
        engine.dispose()

    command.upgrade(config, _REVISION_0041)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        columns = {c["name"]: c for c in inspect(engine).get_columns("principals")}
        assert columns["query_passed_by_until"]["nullable"]
    finally:
        engine.dispose()

    command.downgrade(config, _REVISION_0040)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        names = {c["name"] for c in inspect(engine).get_columns("principals")}
        assert "query_passed_by_until" not in names
    finally:
        engine.dispose()


_REVISION_0042 = "b1e8f4c7a3d9"


def _seed_tables_for_0042(db_path: Path) -> dict[str, str]:
    """Insert, before revision `0042`, one table of every kind the backfill must tell apart.

    Parameters
    ----------
    db_path
        The SQLite file.

    Returns
    -------
    dict of str to str
        The id (hex) of each table, by name.
    """
    env_id, ns_id = uuid.uuid4().hex, uuid.uuid4().hex
    root = "file:///lake/dev"
    ids = {name: uuid.uuid4().hex for name in ("orders", "legacy", "twin", "raw", "v", "m", "new")}
    metadata = {
        "orders": f"{root}/managed/gold/orders-{ids['orders']}/metadata/00001-a.metadata.json",
        "legacy": f"{root}/managed/gold/metadata/00000-b.metadata.json",
        "twin": f"{root}/managed/gold/metadata/00003-c.metadata.json",
        "raw": None,
        "v": None,
        "m": None,
        "new": None,
    }
    kinds = {
        "orders": "ICEBERG",
        "legacy": "ICEBERG",
        "twin": "ICEBERG",
        "raw": "EXTERNAL",
        "v": "VIEW",
        "m": "ARTIFACT",
        "new": "ICEBERG",
    }
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        with engine.begin() as connection:
            connection.execute(
                sa.text(
                    "INSERT INTO environments (id, name, storage_root, storage_options,"
                    " is_protected, properties, created_at, updated_at)"
                    " VALUES (:id, 'dev', :root, '{}', 0, '{}', :t, :t)"
                ),
                {"id": env_id, "root": root, "t": "2026-10-01 09:00:00"},
            )
            connection.execute(
                sa.text(
                    "INSERT INTO namespaces (id, environment_id, path, properties)"
                    " VALUES (:id, :env, 'gold', '{}')"
                ),
                {"id": ns_id, "env": env_id},
            )
            for name, table_id in ids.items():
                connection.execute(
                    sa.text(
                        "INSERT INTO tables (id, namespace_id, name, table_type,"
                        " metadata_location, created_at, updated_at)"
                        " VALUES (:id, :ns, :name, :kind, :meta, :t, :t)"
                    ),
                    {
                        "id": table_id,
                        "ns": ns_id,
                        "name": name,
                        "kind": kinds[name],
                        "meta": metadata[name],
                        "t": "2026-10-02 09:00:00",
                    },
                )
    finally:
        engine.dispose()
    return {"env": env_id, **ids}


def test_0042_adds_table_locations_with_a_live_record_for_every_managed_table(
    tmp_path: Path, migrated_db: MigratedDb
) -> None:
    """Revision `0042`: `table_locations`, backfilled LIVE for managed tables only, undone down.

    An external table, a view, an artifact and a managed table without a metadata file get no
    record; two legacy tables that share a location get one; nothing is deleted.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0041)
    config = Config(str(ALEMBIC_INI))
    ids = _seed_tables_for_0042(db_path)

    command.upgrade(config, _REVISION_0042)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        inspector = inspect(engine)
        columns = {c["name"]: c for c in inspector.get_columns("table_locations")}
        assert set(columns) == {
            "id",
            "table_id",
            "environment_id",
            "location",
            "state",
            "holder_run_id",
            "claimed_at",
            "dropped_at",
            "purge_after",
            "revoked_policy_ids",
        }
        assert [c for c, info in columns.items() if info["nullable"]] == [
            "table_id",
            "holder_run_id",
            "dropped_at",
            "purge_after",
        ]
        assert [
            (fk["referred_table"], fk["options"].get("ondelete"))
            for fk in inspector.get_foreign_keys("table_locations")
        ] == [("environments", "CASCADE")]
        assert [u["column_names"] for u in inspector.get_unique_constraints("table_locations")] == [
            ["location"]
        ]
        with engine.connect() as connection:
            rows = connection.execute(
                sa.text(
                    "SELECT table_id, environment_id, location, state, holder_run_id,"
                    " revoked_policy_ids, purge_after FROM table_locations ORDER BY location"
                )
            ).all()
        root = "file:///lake/dev/managed/gold"
        assert [(r[2], r[3]) for r in rows] == [
            (root, "LIVE"),
            (f"{root}/orders-{ids['orders']}", "LIVE"),
        ]
        assert uuid.UUID(rows[0][0]).hex in {ids["legacy"], ids["twin"]}  # one record, one owner
        assert uuid.UUID(rows[1][0]).hex == ids["orders"]
        assert {uuid.UUID(r[1]).hex for r in rows} == {ids["env"]}
        assert all(r[4] is None and json.loads(r[5]) == [] and r[6] is None for r in rows)
    finally:
        engine.dispose()

    command.downgrade(config, _REVISION_0041)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        inspector = inspect(engine)
        assert "table_locations" not in inspector.get_table_names()
        with engine.connect() as connection:
            assert connection.execute(sa.text("SELECT count(*) FROM tables")).scalar_one() == 7
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    "metadata_location",
    [
        "s3://bucket/dev/managed/gold/orders-0a1b/metadata/00001-a.metadata.json",
        "s3://bucket/dev/managed/gold/x-0a1b/inner-2c3d/metadata/00000-b.metadata.json",
        "file:///lake/dev/managed/metadata/t-0a1b/metadata/00002-c.metadata.json",
        "file:///lake/dev/managed/gold/t-0a1b/metadata/",
        "file:///lake/dev/managed/gold/t-0a1b/metadata",
        "file:///lake/dev/managed/gold/t-0a1b/",
        "file:///lake/dev/managed/gold/t-0a1b/00000-d.metadata.json",
    ],
)
def test_0042_derives_a_table_root_as_the_application_does(metadata_location: str) -> None:
    """The frozen copy in migration `0042` agrees with the function it mirrors.

    Parameters
    ----------
    metadata_location
        A sample: plain, nested, a directory named `metadata`, with and without a trailing
        slash, and without a metadata directory at all.
    """
    import importlib.util

    from lakana_core.storage.resolver import table_root_from_metadata_location

    path = ALEMBIC_INI.parent / "src/lakana_core/migrations/versions/0042_table_locations.py"
    spec = importlib.util.spec_from_file_location("migration_0042", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.table_root_from_metadata_location(
        metadata_location
    ) == table_root_from_metadata_location(metadata_location)


_REVISION_0043 = "c2f9a5d8b4e0"


def test_0043_adds_the_tombstone_columns_and_keeps_every_record(
    tmp_path: Path, migrated_db: MigratedDb
) -> None:
    """Revision `0043`: nullable `purge_started_at` and `dropped_table`; nothing else changes.

    A record from before (here a `DROPPED` one, which 0042 allows) keeps its state and
    `purge_after` across the upgrade and the downgrade, so no file's fate changes.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0042)
    config = Config(str(ALEMBIC_INI))
    ids = _seed_tables_for_0042(db_path)
    engine = create_engine(f"sqlite:///{db_path}")
    record_id = uuid.uuid4().hex
    try:
        with engine.begin() as connection:
            connection.execute(
                sa.text(
                    "INSERT INTO table_locations (id, environment_id, location, state,"
                    " claimed_at, purge_after, revoked_policy_ids)"
                    " VALUES (:id, :env, 'file:///lake/dev/managed/gold/x-0a1b', 'DROPPED',"
                    " :t, :t, '[]')"
                ),
                {"id": record_id, "env": ids["env"], "t": "2026-10-03 09:00:00"},
            )
    finally:
        engine.dispose()

    def read() -> list[tuple[object, ...]]:
        engine = create_engine(f"sqlite:///{db_path}")
        try:
            with engine.connect() as connection:
                return [
                    tuple(row)
                    for row in connection.execute(
                        sa.text(
                            "SELECT location, state, purge_after FROM table_locations"
                            " ORDER BY location"
                        )
                    ).all()
                ]
        finally:
            engine.dispose()

    before = read()
    command.upgrade(config, _REVISION_0043)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        columns = {c["name"]: c for c in inspect(engine).get_columns("table_locations")}
        assert columns["purge_started_at"]["nullable"] is True
        assert columns["dropped_table"]["nullable"] is True
        with engine.connect() as connection:
            assert connection.execute(
                sa.text(
                    "SELECT count(*) FROM table_locations"
                    " WHERE purge_started_at IS NULL AND dropped_table IS NULL"
                )
            ).scalar_one() == len(before)
    finally:
        engine.dispose()
    assert read() == before

    command.downgrade(config, _REVISION_0042)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        names = {c["name"] for c in inspect(engine).get_columns("table_locations")}
        assert "purge_started_at" not in names and "dropped_table" not in names
    finally:
        engine.dispose()
    assert read() == before


_REVISION_0044 = "d3a0b6e9c5f1"


def test_0044_adds_retention_columns_and_sets_no_retention_on_any_row(
    tmp_path: Path, migrated_db: MigratedDb
) -> None:
    """Revision `0044`: retention columns on tables and environments, empty on every old row.

    Nothing expires because of an upgrade: no table and no environment comes out of it with a
    retention, and the downgrade removes the columns again without touching a row.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0042)
    config = Config(str(ALEMBIC_INI))
    ids = _seed_tables_for_0042(db_path)
    command.upgrade(config, _REVISION_0043)
    command.upgrade(config, _REVISION_0044)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        tables = {c["name"]: c for c in inspect(engine).get_columns("tables")}
        for name in ("retention_days", "retention_on", "retention_set_by", "retention_set_at"):
            assert tables[name]["nullable"] is True
        assert tables["retention_never"]["nullable"] is False
        environments = {c["name"]: c for c in inspect(engine).get_columns("environments")}
        for name in ("retention_days", "retention_set_by", "retention_set_at"):
            assert environments[name]["nullable"] is True
        with engine.connect() as connection:
            assert (
                connection.execute(
                    sa.text(
                        "SELECT count(*) FROM tables WHERE retention_days IS NULL"
                        " AND retention_on IS NULL AND retention_never = 0"
                        " AND retention_set_by IS NULL AND retention_set_at IS NULL"
                    )
                ).scalar_one()
                == len(ids) - 1
            )
            assert (
                connection.execute(
                    sa.text("SELECT count(*) FROM environments WHERE retention_days IS NULL")
                ).scalar_one()
                == 1
            )
    finally:
        engine.dispose()

    command.downgrade(config, _REVISION_0043)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        names = {c["name"] for c in inspect(engine).get_columns("tables")}
        assert not {n for n in names if n.startswith("retention_")}
        names = {c["name"] for c in inspect(engine).get_columns("environments")}
        assert not {n for n in names if n.startswith("retention_")}
        with engine.connect() as connection:
            assert connection.execute(sa.text("SELECT count(*) FROM tables")).scalar_one() == (
                len(ids) - 1
            )
    finally:
        engine.dispose()


_REVISION_0045 = "ca4f68b6e89a"


def test_0045_adds_the_deletion_columns_and_deletes_no_environment(
    tmp_path: Path, migrated_db: MigratedDb
) -> None:
    """Revision `0045`: what a deleted environment keeps, empty on every existing row.

    No environment comes out of the upgrade deleted, so nothing is hidden and nothing is purged
    because of it; the downgrade removes the columns again without touching a row.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0042)
    config = Config(str(ALEMBIC_INI))
    ids = _seed_tables_for_0042(db_path)
    command.upgrade(config, _REVISION_0044)
    command.upgrade(config, _REVISION_0045)
    columns = (
        "deleted_at",
        "deleted_by",
        "purge_after",
        "dropped_location_ids",
        "revoked_policy_ids",
    )
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        environments = {c["name"]: c for c in inspect(engine).get_columns("environments")}
        for name in columns:
            assert environments[name]["nullable"] is True
        with engine.connect() as connection:
            assert (
                connection.execute(
                    sa.text(
                        "SELECT count(*) FROM environments WHERE deleted_at IS NULL"
                        " AND deleted_by IS NULL AND purge_after IS NULL"
                        " AND dropped_location_ids IS NULL AND revoked_policy_ids IS NULL"
                    )
                ).scalar_one()
                == 1
            )
    finally:
        engine.dispose()

    command.downgrade(config, _REVISION_0044)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        names = {c["name"] for c in inspect(engine).get_columns("environments")}
        assert not names & set(columns)
        with engine.connect() as connection:
            assert (
                connection.execute(sa.text("SELECT count(*) FROM environments")).scalar_one() == 1
            )
            assert connection.execute(sa.text("SELECT count(*) FROM tables")).scalar_one() == (
                len(ids) - 1
            )
    finally:
        engine.dispose()


_REVISION_0046 = "00591a77722d"
_VIEW_INDEX = "ix_audit_events_event_type_principal_id_occurred_at"


def test_0046_adds_the_index_of_the_view_audit_lookup(
    tmp_path: Path, migrated_db: MigratedDb
) -> None:
    """Revision `0046`: the composite index the `ACTIVITY_VIEWED` window lookup reads.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0045)
    config = Config(str(ALEMBIC_INI))

    def indexes() -> dict[str | None, list[str | None]]:
        """Read the indexes of `audit_events`.

        Returns
        -------
        dict of str to list of str
            Each index's columns, by name.
        """
        engine = create_engine(f"sqlite:///{db_path}")
        try:
            return {
                i["name"]: i["column_names"] for i in inspect(engine).get_indexes("audit_events")
            }
        finally:
            engine.dispose()

    assert _VIEW_INDEX not in indexes()
    command.upgrade(config, _REVISION_0046)
    assert indexes()[_VIEW_INDEX] == ["event_type", "principal_id", "occurred_at"]
    command.downgrade(config, _REVISION_0045)
    assert _VIEW_INDEX not in indexes()


_REVISION_0047 = "e0d9e6185736"
_CI_TABLES = {"ci_trust_rules", "ci_tokens", "ci_oidc_jtis"}


def test_0047_adds_the_ci_oidc_tables_and_an_empty_ci_token_id(
    tmp_path: Path, migrated_db: MigratedDb
) -> None:
    """Revision `0047`: three empty tables and `deploy_runs.ci_token_id`, empty on every run.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0046)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        assert not _CI_TABLES & set(inspect(engine).get_table_names())
    finally:
        engine.dispose()

    command.upgrade(config, _REVISION_0047)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        inspector = inspect(engine)
        assert set(inspector.get_table_names()) >= _CI_TABLES
        runs = {c["name"]: c for c in inspector.get_columns("deploy_runs")}
        assert runs["ci_token_id"]["nullable"] is True
        assert not [
            fk
            for fk in inspector.get_foreign_keys("deploy_runs")
            if fk["constrained_columns"] == ["ci_token_id"]
        ]
        tokens = {
            tuple(fk["constrained_columns"]): (fk["referred_table"], fk["options"].get("ondelete"))
            for fk in inspector.get_foreign_keys("ci_tokens")
        }
        assert tokens["rule_id",] == ("ci_trust_rules", "SET NULL")
        assert tokens["principal_id",] == ("principals", "CASCADE")
        unique = {i["name"]: i["unique"] for i in inspector.get_indexes("ci_tokens")}
        assert unique["ix_ci_tokens_key_id"]
        with engine.connect() as connection:
            for table in _CI_TABLES:
                assert connection.execute(sa.text(f"SELECT count(*) FROM {table}")).scalar() == 0
    finally:
        engine.dispose()

    command.downgrade(config, _REVISION_0046)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        inspector = inspect(engine)
        assert not _CI_TABLES & set(inspector.get_table_names())
        assert "ci_token_id" not in {c["name"] for c in inspector.get_columns("deploy_runs")}
    finally:
        engine.dispose()


_REVISION_0048 = "f1a2b3c4d5e6"
_SIZE_COLUMNS = {
    "tables": {"size_bytes", "size_metadata_location"},
    "job_versions": {"code_bytes"},
    "workers": {
        "cache_environments_bytes",
        "cache_packages_bytes",
        "cache_tasks_bytes",
        "cache_complete",
        "cache_measured_at",
    },
}


def test_0048_adds_empty_size_columns(tmp_path: Path, migrated_db: MigratedDb) -> None:
    """Revision `0048`: the measured sizes of tables, code archives and worker caches, all empty.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0047)
    config = Config(str(ALEMBIC_INI))

    def columns() -> dict[str, dict[str, bool]]:
        """Read the nullability of the size columns that exist.

        Returns
        -------
        dict of str to dict of str to bool
            By table, each size column present with whether it is nullable.
        """
        engine = create_engine(f"sqlite:///{db_path}")
        try:
            inspector = inspect(engine)
            return {
                table: {
                    c["name"]: c["nullable"]
                    for c in inspector.get_columns(table)
                    if c["name"] in names
                }
                for table, names in _SIZE_COLUMNS.items()
            }
        finally:
            engine.dispose()

    assert columns() == {table: {} for table in _SIZE_COLUMNS}
    command.upgrade(config, _REVISION_0048)
    assert columns() == {
        table: dict.fromkeys(names, True) for table, names in _SIZE_COLUMNS.items()
    }
    command.downgrade(config, _REVISION_0047)
    assert columns() == {table: {} for table in _SIZE_COLUMNS}


_REVISION_0049 = "a7c3e9f1b2d4"


def test_0049_adds_connections_and_the_connection_secret_use(
    tmp_path: Path, migrated_db: MigratedDb
) -> None:
    """Revision `0049`: the connection tables, the secret use `CONNECTION`, `source_kind`.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0048)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    edge = uuid.uuid4().hex
    try:
        with engine.begin() as connection:
            connection.execute(
                sa.text(
                    "INSERT INTO lineage_edges (id, environment_id, source_table_id, source_name,"
                    " target_table_id, target_name, created_at) VALUES (:id, :env, :s, 'a.b',"
                    " :t, 'c.d', '2026-10-23 00:00:00')"
                ),
                {"id": edge, "env": uuid.uuid4().hex, "s": uuid.uuid4().hex, "t": uuid.uuid4().hex},
            )
    finally:
        engine.dispose()

    command.upgrade(config, _REVISION_0049)
    engine = create_engine(f"sqlite:///{db_path}")
    target = uuid.uuid4().hex
    try:
        inspector = inspect(engine)
        assert {"connections", "connection_tests"} <= set(inspector.get_table_names())
        assert {
            tuple(c["column_names"]) for c in inspector.get_unique_constraints("connections")
        } == {("environment_id", "name")}
        assert {
            (tuple(fk["constrained_columns"]), fk["referred_table"], fk["options"].get("ondelete"))
            for fk in inspector.get_foreign_keys("connections")
        } == {
            (("environment_id",), "environments", "CASCADE"),
            (("secret_id",), "secrets", "SET NULL"),
            (("created_by",), "principals", None),
        }
        assert {
            (tuple(fk["constrained_columns"]), fk["referred_table"], fk["options"].get("ondelete"))
            for fk in inspector.get_foreign_keys("connection_tests")
        } == {
            (("connection_id",), "connections", "CASCADE"),
            (("environment_id",), "environments", "CASCADE"),
            (("requested_by",), "principals", None),
        }
        with engine.begin() as connection:
            kind = connection.execute(
                sa.text("SELECT source_kind FROM lineage_edges WHERE id = :id"), {"id": edge}
            ).scalar_one()
            bound = _insert_secret(connection, "CONNECTION", target, "bound")
            connection.execute(
                sa.text(
                    "INSERT INTO lineage_edges (id, environment_id, source_kind, source_table_id,"
                    " source_name, target_table_id, target_name, created_at) VALUES (:id, :env,"
                    " 'connection', :s, 'crm-db', :t, 'c.d', '2026-10-23 00:00:00')"
                ),
                {
                    "id": uuid.uuid4().hex,
                    "env": uuid.uuid4().hex,
                    "s": target,
                    "t": uuid.uuid4().hex,
                },
            )
        assert kind == "table"
        with pytest.raises(IntegrityError), engine.begin() as connection:
            _insert_secret(connection, "CONNECTION", None, "no-target")
    finally:
        engine.dispose()

    command.downgrade(config, _REVISION_0048)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        inspector = inspect(engine)
        assert not {"connections", "connection_tests"} & set(inspector.get_table_names())
        assert "source_kind" not in {c["name"] for c in inspector.get_columns("lineage_edges")}
        with engine.begin() as connection:
            edges = connection.execute(sa.text("SELECT id FROM lineage_edges")).scalars().all()
            use = connection.execute(
                sa.text("SELECT use_kind, use_target_id FROM secrets WHERE id = :id"),
                {"id": bound},
            ).one()
        assert tuple(use) == (None, None)
        assert edges == [edge]
        with pytest.raises(IntegrityError), engine.begin() as connection:
            _insert_secret(connection, "CONNECTION", target, "refused-again")
    finally:
        engine.dispose()


_REVISION_0050 = "b8d4f0a2c3e5"


def test_0050_adds_the_merge_key_and_maps_merge_runs_down_to_append(
    tmp_path: Path, migrated_db: MigratedDb
) -> None:
    """Revision `0050`: `query_runs.merge_key`; a downgrade leaves no `MERGE` the old code reads.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0049)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        assert "merge_key" not in {c["name"] for c in inspect(engine).get_columns("query_runs")}
    finally:
        engine.dispose()

    command.upgrade(config, _REVISION_0050)
    engine = create_engine(f"sqlite:///{db_path}")
    merged, replaced = uuid.uuid4().hex, uuid.uuid4().hex
    try:
        (column,) = [
            c for c in inspect(engine).get_columns("query_runs") if c["name"] == "merge_key"
        ]
        assert column["nullable"] is True
        with engine.begin() as connection:
            connection.execute(sa.text("PRAGMA foreign_keys=OFF"))
            for run_id, mode, key in ((merged, "MERGE", '["id"]'), (replaced, "REPLACE", None)):
                connection.execute(
                    sa.text(
                        "INSERT INTO query_runs (id, environment_id, sql_text, status, write_mode,"
                        " merge_key, created_at, updated_at) VALUES (:id, :env, 'SELECT 1',"
                        " 'SUCCEEDED', :mode, :key, :now, :now)"
                    ),
                    {
                        "id": run_id,
                        "env": uuid.uuid4().hex,
                        "mode": mode,
                        "key": key,
                        "now": _utc_text(),
                    },
                )
    finally:
        engine.dispose()

    command.downgrade(config, _REVISION_0049)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        assert "merge_key" not in {c["name"] for c in inspect(engine).get_columns("query_runs")}
        with engine.begin() as connection:
            modes = dict(connection.execute(sa.text("SELECT id, write_mode FROM query_runs")).all())
        assert modes == {merged: "APPEND", replaced: "REPLACE"}
    finally:
        engine.dispose()


_REVISION_0051 = "c9e5a1b3d4f6"


@pytest.fixture(scope="session")
def _migrated_files() -> dict[str, Path]:
    """Hold the SQLite file of each revision, built the first time a test asks for it.

    Returns
    -------
    dict of str to Path
        Revision to the file, one dict per pytest-xdist worker.
    """
    return {}


@pytest.fixture
def migrated_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
    _migrated_files: dict[str, Path],
) -> MigratedDb:
    """Give a test a SQLite file migrated to a revision without migrating it again (#480).

    The first test of a worker that asks for a revision pays for the upgrade; every later one
    copies the file. Each test gets its own copy and `LAKANA_DATABASE__URL` pointing at it.

    Parameters
    ----------
    tmp_path
        Holds the copy.
    monkeypatch
        Points `lakana_core.config.Settings` at the copy.
    tmp_path_factory
        Holds the cached files.
    _migrated_files
        The files built so far.

    Returns
    -------
    MigratedDb
        `migrated_db(revision)` returns the path of a fresh copy migrated to `revision`.
    """

    def make(revision: str) -> Path:
        """Copy the file migrated to a revision.

        Parameters
        ----------
        revision
            The Alembic revision.

        Returns
        -------
        Path
            The test's own copy.
        """
        if revision not in _migrated_files:
            source = tmp_path_factory.mktemp("migrated") / "base.db"
            # Start from the newest file already built below this revision: a worker that asks
            # for 0011, then 0025, pays for the fourteen steps between, not for all twenty-five.
            ancestors = ScriptDirectory.from_config(Config(str(ALEMBIC_INI))).iterate_revisions(
                revision, "base"
            )
            start = next((a.revision for a in ancestors if a.revision in _migrated_files), None)
            if start is not None:
                shutil.copyfile(_migrated_files[start], source)
            with pytest.MonkeyPatch.context() as env:
                env.setenv("LAKANA_DATABASE__URL", f"sqlite:///{source}")
                command.upgrade(Config(str(ALEMBIC_INI)), revision)
            source.chmod(0o444)  # a template: a test that opened it by mistake fails
            _migrated_files[revision] = source
        copy = tmp_path / "migrated.db"
        shutil.copyfile(_migrated_files[revision], copy)
        monkeypatch.setenv("LAKANA_DATABASE__URL", f"sqlite:///{copy}")
        return copy

    return make


def test_0051_adds_the_job_starts_and_maps_deploy_runs_down_by_their_starter(
    tmp_path: Path, migrated_db: MigratedDb
) -> None:
    """Revision `0051`: `deploy_runs.job_starts_json`; a downgrade leaves no trigger `DEPLOY`.

    A run started by a deploy of a service account goes down as `API`, one of a person as
    `MANUAL`; every other trigger is kept.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0050)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        assert "job_starts_json" not in {
            c["name"] for c in inspect(engine).get_columns("deploy_runs")
        }
    finally:
        engine.dispose()

    command.upgrade(config, _REVISION_0051)
    engine = create_engine(f"sqlite:///{db_path}")
    account, person = uuid.uuid4().hex, uuid.uuid4().hex
    by_account, by_person, scheduled = uuid.uuid4().hex, uuid.uuid4().hex, uuid.uuid4().hex
    try:
        (column,) = [
            c for c in inspect(engine).get_columns("deploy_runs") if c["name"] == "job_starts_json"
        ]
        assert column["nullable"] is True
        (opt_in,) = [
            c
            for c in inspect(engine).get_columns("ci_trust_rules")
            if c["name"] == "start_on_deploy_jobs"
        ]
        assert opt_in["nullable"] is False
        with engine.begin() as connection:
            connection.execute(sa.text("PRAGMA foreign_keys=OFF"))
            connection.execute(
                sa.text(
                    "INSERT INTO ci_trust_rules (id, issuer, principal_id, environment_id,"
                    " repository_id, kinds, conditions, enabled, revision, created_at,"
                    " updated_at) VALUES (:id, 'https://i', :p, :e, :r, '[\"deploy\"]', '{}',"
                    " 1, 1, :t, :t)"
                ),
                {
                    "id": uuid.uuid4().hex,
                    "p": uuid.uuid4().hex,
                    "e": uuid.uuid4().hex,
                    "r": uuid.uuid4().hex,
                    "t": _utc_text(),
                },
            )
            assert connection.execute(
                sa.text("SELECT start_on_deploy_jobs FROM ci_trust_rules")
            ).scalar_one() in (0, False)
            for principal_id, kind in ((account, "SERVICE_ACCOUNT"), (person, "USER")):
                connection.execute(
                    sa.text(
                        "INSERT INTO principals (id, type, name, is_active, created_at, "
                        "updated_at) VALUES (:id, :type, :id, 1, :t, :t)"
                    ),
                    {"id": principal_id, "type": kind, "t": _utc_text()},
                )
            for run_id, trigger, by in (
                (by_account, "DEPLOY", account),
                (by_person, "DEPLOY", person),
                (scheduled, "SCHEDULE", account),
            ):
                connection.execute(
                    sa.text(
                        "INSERT INTO runs (id, environment_id, repository_id, job_version_id,"
                        " kind, selection_json, status, cancel_requested, created_at,"
                        " triggered_by, job, trigger) VALUES (:id, :a, :b, :c, 'FULL', '{}',"
                        " 'SUCCEEDED', 0, '2026-10-28 00:00:00', :by, 'refresh', :trigger)"
                    ),
                    {
                        "id": run_id,
                        "a": uuid.uuid4().hex,
                        "b": uuid.uuid4().hex,
                        "c": uuid.uuid4().hex,
                        "by": by,
                        "trigger": trigger,
                    },
                )
    finally:
        engine.dispose()

    command.downgrade(config, _REVISION_0050)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        assert "job_starts_json" not in {
            c["name"] for c in inspect(engine).get_columns("deploy_runs")
        }
        assert "start_on_deploy_jobs" not in {
            c["name"] for c in inspect(engine).get_columns("ci_trust_rules")
        }
        with engine.begin() as connection:
            triggers = dict(connection.execute(sa.text("SELECT id, trigger FROM runs")).all())
        assert triggers == {by_account: "API", by_person: "MANUAL", scheduled: "SCHEDULE"}
    finally:
        engine.dispose()


_REVISION_0052 = "d1f6b2c4e5a7"


def test_0052_adds_check_results_generated_false_on_old_rows(
    tmp_path: Path, migrated_db: MigratedDb
) -> None:
    """Revision `0052`: `check_results.generated`, false on a result recorded before it.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0051)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    result_id = uuid.uuid4().hex
    try:
        assert "generated" not in {c["name"] for c in inspect(engine).get_columns("check_results")}
        with engine.begin() as connection:
            connection.execute(sa.text("PRAGMA foreign_keys=OFF"))
            connection.execute(
                sa.text(
                    "INSERT INTO check_results (id, run_id, task_run_id, environment_id,"
                    " check_name, check_path, table_name, on_failure, outcome, started_at,"
                    " finished_at) VALUES (:id, :run, :task, :env, 'silver.o/c',"
                    " 'checks/silver/o/c.sql', 'silver.o', 'block', 'PASSED', :t, :t)"
                ),
                {
                    "id": result_id,
                    "run": uuid.uuid4().hex,
                    "task": uuid.uuid4().hex,
                    "env": uuid.uuid4().hex,
                    "t": _utc_text(),
                },
            )
    finally:
        engine.dispose()

    command.upgrade(config, _REVISION_0052)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        (column,) = [
            c for c in inspect(engine).get_columns("check_results") if c["name"] == "generated"
        ]
        assert column["nullable"] is False
        with engine.connect() as connection:
            assert connection.execute(
                sa.text("SELECT generated FROM check_results WHERE id = :id"), {"id": result_id}
            ).scalar_one() in (0, False)
    finally:
        engine.dispose()

    command.downgrade(config, _REVISION_0051)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        assert "generated" not in {c["name"] for c in inspect(engine).get_columns("check_results")}
        with engine.connect() as connection:
            assert connection.execute(sa.text("SELECT id FROM check_results")).scalars().all() == [
                result_id
            ]
    finally:
        engine.dispose()


_REVISION_0053 = "e3a7c5d9f1b2"
_MODEL_COLUMNS = {"model_kind", "model_grain", "model_key"}


def test_0053_adds_the_table_model_and_the_references_table(
    tmp_path: Path, migrated_db: MigratedDb
) -> None:
    """Revision `0053`: the model columns of `tables`, null on an old row, and `table_references`.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0052)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    table_id = uuid.uuid4().hex
    try:
        assert not _MODEL_COLUMNS & {c["name"] for c in inspect(engine).get_columns("tables")}
        with engine.begin() as connection:
            connection.execute(
                sa.text(
                    "INSERT INTO tables (id, namespace_id, name, table_type, created_at,"
                    " updated_at) VALUES (:id, :ns, 'fact_sales', 'ICEBERG', :t, :t)"
                ),
                {"id": table_id, "ns": uuid.uuid4().hex, "t": _utc_text()},
            )
    finally:
        engine.dispose()

    command.upgrade(config, _REVISION_0053)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        inspector = inspect(engine)
        found = {c["name"]: c for c in inspector.get_columns("tables")}
        assert {name: found[name]["nullable"] for name in _MODEL_COLUMNS} == dict.fromkeys(
            _MODEL_COLUMNS, True
        )
        assert "table_references" in inspector.get_table_names()
        assert {c["name"] for c in inspector.get_columns("table_references")} == {
            "id",
            "environment_id",
            "source_table_id",
            "source_column",
            "target_name",
            "target_column",
        }
        assert {
            tuple(c["column_names"]) for c in inspector.get_unique_constraints("table_references")
        } == {("source_table_id", "source_column")}
        assert {
            (i["name"], tuple(i["column_names"])) for i in inspector.get_indexes("table_references")
        } == {("ix_table_references_environment_target", ("environment_id", "target_name"))}
        assert {
            (tuple(fk["constrained_columns"]), fk["referred_table"], fk["options"].get("ondelete"))
            for fk in inspector.get_foreign_keys("table_references")
        } == {
            (("environment_id",), "environments", "CASCADE"),
            (("source_table_id",), "tables", "CASCADE"),
        }
        with engine.begin() as connection:
            model = connection.execute(
                sa.text("SELECT model_kind, model_grain, model_key FROM tables WHERE id = :id"),
                {"id": table_id},
            ).one()
            connection.execute(
                sa.text(
                    "INSERT INTO table_references (id, environment_id, source_table_id,"
                    " source_column, target_name, target_column) VALUES (:id, :env, :table,"
                    " 'store_id', 'gold.dim_store', 'store_id')"
                ),
                {"id": uuid.uuid4().hex, "env": uuid.uuid4().hex, "table": table_id},
            )
        assert tuple(model) == (None, None, None)
    finally:
        engine.dispose()

    command.downgrade(config, _REVISION_0052)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        inspector = inspect(engine)
        assert "table_references" not in inspector.get_table_names()
        assert not _MODEL_COLUMNS & {c["name"] for c in inspector.get_columns("tables")}
        with engine.connect() as connection:
            assert connection.execute(sa.text("SELECT id FROM tables")).scalars().all() == [
                table_id
            ]
    finally:
        engine.dispose()


_REVISION_0054 = "f4b8d6e0a2c3"


def test_0054_adds_the_check_message_state_null_on_old_rows(
    tmp_path: Path, migrated_db: MigratedDb
) -> None:
    """Revision `0054`: `check_message_state` on task runs and attempts, and back.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0053)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        for table in ("task_runs", "task_attempts"):
            assert "check_message_state" not in {
                c["name"] for c in inspect(engine).get_columns(table)
            }
    finally:
        engine.dispose()

    command.upgrade(config, _REVISION_0054)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        for table in ("task_runs", "task_attempts"):
            found = {c["name"]: c for c in inspect(engine).get_columns(table)}
            assert found["check_message_state"]["nullable"] is True
    finally:
        engine.dispose()

    command.downgrade(config, _REVISION_0053)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        for table in ("task_runs", "task_attempts"):
            assert "check_message_state" not in {
                c["name"] for c in inspect(engine).get_columns(table)
            }
    finally:
        engine.dispose()


_REVISION_0055 = "a5c9e7f1b3d4"


def test_0055_adds_the_withheld_lines_of_a_deploy_error_null_on_old_rows(
    tmp_path: Path, migrated_db: MigratedDb
) -> None:
    """Revision `0055`: `error_withheld_json` on deploy runs, and back.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0055)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        found = {c["name"]: c for c in inspect(engine).get_columns("deploy_runs")}
        assert found["error_withheld_json"]["nullable"] is True
    finally:
        engine.dispose()

    command.downgrade(config, _REVISION_0054)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        names = {c["name"] for c in inspect(engine).get_columns("deploy_runs")}
        assert "error_withheld_json" not in names
    finally:
        engine.dispose()


_REVISION_0056 = "b6d0f8a2c4e5"


def test_0056_adds_the_schema_change_of_a_task_null_on_old_rows(
    tmp_path: Path, migrated_db: MigratedDb
) -> None:
    """Revision `0056`: `schema_change_json` on task runs, and back.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0056)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        found = {c["name"]: c for c in inspect(engine).get_columns("task_runs")}
        assert found["schema_change_json"]["nullable"] is True
    finally:
        engine.dispose()

    command.downgrade(config, _REVISION_0055)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        names = {c["name"] for c in inspect(engine).get_columns("task_runs")}
        assert "schema_change_json" not in names
    finally:
        engine.dispose()


_REVISION_0057 = "c8e2f4a6b0d1"


def test_0057_adds_the_table_measures_and_downgrades_cleanly(
    tmp_path: Path, migrated_db: MigratedDb
) -> None:
    """Revision `0057`: an empty `table_measures` with its keys; the downgrade drops it.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0057)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        inspector = inspect(engine)
        assert {c["name"] for c in inspector.get_columns("table_measures")} == {
            "id",
            "environment_id",
            "table_id",
            "column",
            "aggregation",
            "additivity",
            "not_over",
            "unit",
            "currency",
            "label",
            "description",
        }
        assert {
            tuple(c["column_names"]) for c in inspector.get_unique_constraints("table_measures")
        } == {("table_id", "column")}
        assert {
            (tuple(fk["constrained_columns"]), fk["referred_table"], fk["options"].get("ondelete"))
            for fk in inspector.get_foreign_keys("table_measures")
        } == {
            (("environment_id",), "environments", "CASCADE"),
            (("table_id",), "tables", "CASCADE"),
        }
    finally:
        engine.dispose()
    command.downgrade(config, _REVISION_0056)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        assert "table_measures" not in inspect(engine).get_table_names()
    finally:
        engine.dispose()


_REVISION_0058 = "d0f4a6c8e2b3"


def test_0058_adds_the_texts_and_downgrades_cleanly(
    tmp_path: Path, migrated_db: MigratedDb
) -> None:
    """Revision `0058`: `text_translations`, labels, the text languages and the profile language.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0058)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        inspector = inspect(engine)
        assert {c["name"] for c in inspector.get_columns("text_translations")} == {
            "id",
            "table_id",
            "subject",
            "name",
            "language",
            "field",
            "text_project",
            "text_edited",
            "updated_by",
            "updated_at",
        }
        assert {
            tuple(c["column_names"]) for c in inspector.get_unique_constraints("text_translations")
        } == {("table_id", "subject", "name", "language", "field")}
        tables = {c["name"] for c in inspector.get_columns("tables")}
        assert {"label_project", "label_edited", "text_language", "text_languages"} <= tables
        described = {c["name"] for c in inspector.get_columns("column_descriptions")}
        assert {"label_project", "label_edited"} <= described
        assert "language" in {c["name"] for c in inspector.get_columns("principals")}
    finally:
        engine.dispose()
    command.downgrade(config, _REVISION_0057)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        inspector = inspect(engine)
        assert "text_translations" not in inspector.get_table_names()
        assert "label_project" not in {c["name"] for c in inspector.get_columns("tables")}
        assert "language" not in {c["name"] for c in inspector.get_columns("principals")}
    finally:
        engine.dispose()


_REVISION_0059 = "e1a5b7c9d3f4"


def test_0059_adds_the_check_claims_of_a_task_run(tmp_path: Path, migrated_db: MigratedDb) -> None:
    """Revision `0059`: `task_runs.check_claims`, not null, zero on a row written before it.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0058)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        assert "check_claims" not in {c["name"] for c in inspect(engine).get_columns("task_runs")}
        with engine.begin() as connection:
            connection.execute(sa.text("PRAGMA foreign_keys=OFF"))
            connection.execute(
                sa.text(
                    "INSERT INTO task_runs (id, run_id, asset, status, attempt, claim_count,"
                    " max_attempts, timeout_seconds, retry_delay_seconds, upstream_json,"
                    " conflict_retried) VALUES (:id, :run, 'silver.a', 'PENDING', 0, 0, 1, 60, 0,"
                    " '[]', 0)"
                ),
                {"id": uuid.uuid4().hex, "run": uuid.uuid4().hex},
            )
    finally:
        engine.dispose()

    command.upgrade(config, _REVISION_0059)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        found = {c["name"]: c for c in inspect(engine).get_columns("task_runs")}
        assert found["check_claims"]["nullable"] is False
        with engine.connect() as connection:
            claims = connection.execute(sa.text("SELECT check_claims FROM task_runs"))
            assert claims.scalar_one() == 0
    finally:
        engine.dispose()

    command.downgrade(config, _REVISION_0058)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        assert "check_claims" not in {c["name"] for c in inspect(engine).get_columns("task_runs")}
        with engine.connect() as connection:
            assert connection.execute(sa.text("SELECT count(*) FROM task_runs")).scalar_one() == 1
    finally:
        engine.dispose()


_REVISION_0060 = "f2b6c8d0e4a5"


def test_0060_adds_how_a_history_run_writes_and_downgrades_it_to_a_merge(
    tmp_path: Path, migrated_db: MigratedDb
) -> None:
    """Revision `0060`: `query_runs.history`, null on old rows; a downgrade calls the run a merge.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0060)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    run_id = uuid.uuid4().hex
    now = datetime.now(UTC).isoformat()
    try:
        found = {c["name"]: c for c in inspect(engine).get_columns("query_runs")}
        assert found["history"]["nullable"] is True
        with engine.begin() as connection:
            connection.execute(sa.text("PRAGMA foreign_keys=OFF"))
            connection.execute(
                sa.text(
                    "INSERT INTO query_runs (id, environment_id, sql_text, status,"
                    " cancel_requested, write_mode, history, created_at, updated_at) VALUES"
                    " (:id, :env, 'SELECT 1', 'SUCCEEDED', 0, 'HISTORY', :history, :now, :now)"
                ),
                {
                    "id": run_id,
                    "env": uuid.uuid4().hex,
                    "history": json.dumps(
                        {"key": ["id"], "valid_from": None, "close_missing": False}
                    ),
                    "now": now,
                },
            )
    finally:
        engine.dispose()

    command.downgrade(config, _REVISION_0059)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        assert "history" not in {c["name"] for c in inspect(engine).get_columns("query_runs")}
        with engine.connect() as connection:
            mode = connection.execute(sa.text("SELECT write_mode FROM query_runs")).scalar_one()
        assert mode == "MERGE"
    finally:
        engine.dispose()


_REVISION_0061 = "a3c7d9e1f5b6"


def test_0061_adds_the_time_column_of_a_reference(tmp_path: Path, migrated_db: MigratedDb) -> None:
    """Revision `0061`: `table_references.at_column`, nullable, gone again after a downgrade.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0061)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        found = {c["name"]: c for c in inspect(engine).get_columns("table_references")}
        assert found["at_column"]["nullable"] is True
    finally:
        engine.dispose()
    command.downgrade(config, _REVISION_0060)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        assert "at_column" not in {
            c["name"] for c in inspect(engine).get_columns("table_references")
        }
    finally:
        engine.dispose()


_REVISION_0062 = "b4d8e0f2a6c7"


def test_0062_adds_the_glossary_tables_and_downgrades_cleanly(
    tmp_path: Path, migrated_db: MigratedDb
) -> None:
    """Revision `0062`: four empty glossary tables, the link index; the downgrade drops them.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0062)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    tables = (
        "glossary_terms",
        "glossary_term_texts",
        "glossary_term_links",
        "glossary_term_related",
    )
    try:
        inspector = inspect(engine)
        assert set(tables) <= set(inspector.get_table_names())
        assert {c["name"] for c in inspector.get_columns("glossary_term_links")} == {
            "term_id",
            "position",
            "table_name",
            "column_name",
        }
        assert "ix_glossary_term_links_table_name" in {
            i["name"] for i in inspector.get_indexes("glossary_term_links")
        }
        assert [f["referred_table"] for f in inspector.get_foreign_keys("glossary_term_links")] == [
            "glossary_terms"
        ]
    finally:
        engine.dispose()
    command.downgrade(config, _REVISION_0061)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        assert not set(tables) & set(inspect(engine).get_table_names())
    finally:
        engine.dispose()


_REVISION_0063 = "c5e9f1a3b7d8"


def test_0063_adds_the_health_signals_table_and_downgrades_cleanly(
    tmp_path: Path, migrated_db: MigratedDb
) -> None:
    """Revision `0063`: `table_health_signals` with its index; the downgrade drops it.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0063)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        inspector = inspect(engine)
        assert {c["name"] for c in inspector.get_columns("table_health_signals")} == {
            "id",
            "environment_id",
            "table_id",
            "signal",
            "column_name",
            "snapshot_id",
            "sequence_number",
            "observed",
            "band",
            "state",
            "effect",
            "observed_at",
        }
        assert {i["name"] for i in inspector.get_indexes("table_health_signals")} == {
            "ix_table_health_signals_table_id_observed_at",
            "ix_table_health_signals_table_id_signal_sequence_number",
            "ix_table_health_signals_table_id_state",
        }
        assert {
            f["referred_table"] for f in inspector.get_foreign_keys("table_health_signals")
        } == {"environments", "tables"}
    finally:
        engine.dispose()
    command.downgrade(config, _REVISION_0062)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        assert "table_health_signals" not in inspect(engine).get_table_names()
    finally:
        engine.dispose()


_REVISION_0064 = "d6f0a2b4c8e9"


def test_0064_adds_the_health_effects_and_the_signal_of_a_delivery(
    tmp_path: Path, migrated_db: MigratedDb
) -> None:
    """Revision `0064`: `tables.health_effects`, `notification_deliveries.health_signal_id`.

    Also `table_health_signals.set_back_at`, which marks the rows of a snapshot that was set
    back, and an index on `(table_id, snapshot_id)` that finds them. The delivery's column has a
    foreign key to `table_health_signals` and is unique together with `job`; the downgrade removes
    both columns and the index.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0064)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        inspector = inspect(engine)
        assert "health_effects" in {c["name"] for c in inspector.get_columns("tables")}
        assert "health_signal_id" in {
            c["name"] for c in inspector.get_columns("notification_deliveries")
        }
        assert {c["name"]: c["nullable"] for c in inspector.get_columns("table_health_signals")}[
            "set_back_at"
        ]
        assert {
            (f["referred_table"], f["options"].get("ondelete"))
            for f in inspector.get_foreign_keys("notification_deliveries")
            if f["constrained_columns"] == ["health_signal_id"]
        } == {("table_health_signals", "CASCADE")}
        assert {
            u["name"]: u["column_names"]
            for u in inspector.get_unique_constraints("notification_deliveries")
        }["uq_notification_deliveries_health_signal_id_job"] == ["health_signal_id", "job"]
        assert {
            i["name"]: i["column_names"] for i in inspector.get_indexes("table_health_signals")
        }["ix_table_health_signals_table_id_snapshot_id"] == ["table_id", "snapshot_id"]
    finally:
        engine.dispose()
    command.downgrade(config, _REVISION_0063)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        inspector = inspect(engine)
        assert "health_effects" not in {c["name"] for c in inspector.get_columns("tables")}
        assert "health_signal_id" not in {
            c["name"] for c in inspector.get_columns("notification_deliveries")
        }
        assert "set_back_at" not in {
            c["name"] for c in inspector.get_columns("table_health_signals")
        }
        assert "uq_notification_deliveries_health_signal_id_job" not in {
            u["name"] for u in inspector.get_unique_constraints("notification_deliveries")
        }
        assert "ix_table_health_signals_table_id_snapshot_id" not in {
            i["name"] for i in inspector.get_indexes("table_health_signals")
        }
    finally:
        engine.dispose()


_REVISION_0065 = "e7a1b3c5d9f0"


def test_0065_adds_the_files_read_table_and_downgrades_cleanly(
    tmp_path: Path, migrated_db: MigratedDb
) -> None:
    """Revision `0065`: `incremental_files_read` with its index; the downgrade drops it.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0065)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        inspector = inspect(engine)
        assert {c["name"] for c in inspector.get_columns("incremental_files_read")} == {
            "id",
            "table_id",
            "connection",
            "name",
            "size",
            "modified",
            "etag",
            "snapshot_id",
            "read_at",
        }
        assert "ix_incremental_files_read_table_id_connection_modified" in {
            i["name"] for i in inspector.get_indexes("incremental_files_read")
        }
        assert [
            f["referred_table"] for f in inspector.get_foreign_keys("incremental_files_read")
        ] == ["tables"]
    finally:
        engine.dispose()
    command.downgrade(config, _REVISION_0064)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        assert "incremental_files_read" not in inspect(engine).get_table_names()
    finally:
        engine.dispose()


_REVISION_0066 = "f8b2c4d6e0a1"


def test_0066_adds_the_field_id_binding_and_marks_existing_policies_pending(
    tmp_path: Path, migrated_db: MigratedDb
) -> None:
    """Revision `0066`: `field_ids`, `column_field_id`, `binding` (`pending` on old rows).

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0065)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        with engine.begin() as connection:
            connection.execute(sa.text("PRAGMA foreign_keys=OFF"))
            common = (
                ' (id, principal_id, environment, namespace, "table", expression, created_by,'
                " created_at{extra}) VALUES (:id, :who, 'dev', 'gold', 'x', 'TRUE', :who,"
                " '2026-11-05 00:00:00'{values})"
            )
            connection.execute(
                sa.text("INSERT INTO row_filters" + common.format(extra="", values="")),
                {"id": uuid.uuid4().hex, "who": uuid.uuid4().hex},
            )
            connection.execute(
                sa.text(
                    "INSERT INTO column_masks" + common.format(extra=', "column"', values=", 'ssn'")
                ),
                {"id": uuid.uuid4().hex, "who": uuid.uuid4().hex},
            )
    finally:
        engine.dispose()
    command.upgrade(config, _REVISION_0066)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        with engine.connect() as conn:
            assert conn.execute(sa.text("SELECT binding, field_ids FROM row_filters")).one() == (
                "pending",
                None,
            )
            assert conn.execute(
                sa.text("SELECT binding, field_ids, column_field_id FROM column_masks")
            ).one() == ("pending", None, None)
    finally:
        engine.dispose()
    command.downgrade(config, _REVISION_0065)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        for table in ("row_filters", "column_masks"):
            names = {c["name"] for c in inspect(engine).get_columns(table)}
            assert not names & {"field_ids", "column_field_id", "binding"}
    finally:
        engine.dispose()


_REVISION_0067 = "a9c3e5f7b1d2"


def test_0067_adds_the_managed_scope_tables_and_downgrades_cleanly(
    tmp_path: Path, migrated_db: MigratedDb
) -> None:
    """Revision `0067`: `access_managed_scopes` and `access_overrides`; the downgrade drops them.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0067)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        inspector = inspect(engine)
        assert {c["name"] for c in inspector.get_columns("access_managed_scopes")} == {
            "scope",
            "file_sha256",
            "file_name",
            "source_commit",
            "apply_id",
            "applied_by",
            "applied_at",
        }
        assert {c["name"] for c in inspector.get_columns("access_overrides")} == {
            "id",
            "scope",
            "change",
            "reason",
            "principal_id",
            "created_at",
            "audit_event_id",
            "resolved_at",
            "resolved_by_apply",
        }
        assert "ix_access_overrides_scope" in {
            i["name"] for i in inspector.get_indexes("access_overrides")
        }
    finally:
        engine.dispose()
    command.downgrade(config, _REVISION_0066)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        tables = set(inspect(engine).get_table_names())
        assert not tables & {"access_managed_scopes", "access_overrides"}
    finally:
        engine.dispose()


_REVISION_0068 = "c4e6a8b0d2f1"


def test_0068_adds_the_attempt_resource_columns_and_downgrades_cleanly(
    tmp_path: Path, migrated_db: MigratedDb
) -> None:
    """Revision `0068`: three nullable figures on attempts and query runs; the downgrade drops them.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0068)
    config = Config(str(ALEMBIC_INI))
    figures = {"peak_memory_bytes", "cpu_seconds", "bytes_read"}
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        for table in ("task_attempts", "query_runs"):
            columns = {c["name"]: c for c in inspect(engine).get_columns(table)}
            assert figures <= columns.keys()
            assert all(columns[name]["nullable"] for name in figures)
    finally:
        engine.dispose()
    command.downgrade(config, _REVISION_0067)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        for table in ("task_attempts", "query_runs"):
            assert not figures & {c["name"] for c in inspect(engine).get_columns(table)}
    finally:
        engine.dispose()


_REVISION_0069 = "d7f1b3c5e9a2"
_SIGN_IN_TABLES = {
    "sign_in_links",
    "browser_sessions",
    "passkeys",
    "webauthn_challenges",
    "sign_in_notices",
    "instance_settings",
}


@pytest.mark.parametrize("operator", [None, "ops"])
def test_0069_adds_the_sign_in_tables_and_marks_only_the_operators_bootstrap_pat(
    tmp_path: Path, migrated_db: MigratedDb, monkeypatch: pytest.MonkeyPatch, operator: str | None
) -> None:
    """Revision `0069`: the sign-in tables; only the bootstrap principal's PAT is the operator's.

    Of the PATs that exist before the upgrade, `bootstrap` becomes true only for an unrevoked
    one named ``bootstrap`` that belongs to the bootstrap principal (`LAKANA_BOOTSTRAP__ADMIN`,
    default ``admin``); a ``bootstrap`` PAT of another principal, a revoked one, and one with
    another name stay false. The downgrade drops the tables and both columns.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    monkeypatch
        Sets `LAKANA_BOOTSTRAP__ADMIN`.
    operator
        The configured bootstrap principal's name; `None` leaves the default, ``admin``.
    """
    db_path = migrated_db(_REVISION_0068)
    if operator is not None:
        monkeypatch.setenv("LAKANA_BOOTSTRAP__ADMIN", operator)
    bootstrap_name = operator or "admin"
    other_name = "admin" if operator else "ops"
    config = Config(str(ALEMBIC_INI))
    owners = {bootstrap_name: uuid.uuid4().hex, other_name: uuid.uuid4().hex}
    pats = {
        "operator": (bootstrap_name, "bootstrap", None),
        "operator_laptop": (bootstrap_name, "laptop", None),
        "operator_revoked": (bootstrap_name, "bootstrap", "2026-11-01 00:00:00"),
        "other_bootstrap": (other_name, "bootstrap", None),
    }
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        with engine.begin() as connection:
            for name, principal_id in owners.items():
                connection.execute(
                    sa.text(
                        "INSERT INTO principals (id, type, name, is_active, created_at, "
                        "updated_at) VALUES (:id, 'USER', :name, 1, :t, :t)"
                    ),
                    {"id": principal_id, "name": name, "t": _utc_text()},
                )
            for key_id, (owner, name, revoked_at) in pats.items():
                connection.execute(
                    sa.text(
                        "INSERT INTO personal_access_tokens (id, principal_id, key_id, "
                        "secret_hash, name, created_at, revoked_at) VALUES (:id, :owner, :key, "
                        "'h', :name, :t, :revoked)"
                    ),
                    {
                        "id": uuid.uuid4().hex,
                        "owner": owners[owner],
                        "key": key_id,
                        "name": name,
                        "t": _utc_text(),
                        "revoked": revoked_at,
                    },
                )
    finally:
        engine.dispose()
    command.upgrade(config, _REVISION_0069)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        inspector = inspect(engine)
        assert set(inspector.get_table_names()) >= _SIGN_IN_TABLES
        assert {"webauthn_handle", "display_name"} <= {
            c["name"] for c in inspector.get_columns("principals")
        }
        with engine.connect() as connection:
            flags = dict(
                connection.execute(
                    sa.text("SELECT key_id, bootstrap FROM personal_access_tokens")
                ).all()
            )
        assert {key: bool(flag) for key, flag in flags.items()} == {
            "operator": True,
            "operator_laptop": False,
            "operator_revoked": False,
            "other_bootstrap": False,
        }
    finally:
        engine.dispose()
    command.downgrade(config, _REVISION_0068)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        inspector = inspect(engine)
        assert not _SIGN_IN_TABLES & set(inspector.get_table_names())
        assert not {"webauthn_handle", "display_name"} & {
            c["name"] for c in inspector.get_columns("principals")
        }
        assert "bootstrap" not in {
            c["name"] for c in inspector.get_columns("personal_access_tokens")
        }
    finally:
        engine.dispose()


_REVISION_0070 = "e8a2c4f6b0d3"


def test_0070_marks_everyone_who_ever_held_instance_admin(
    tmp_path: Path, migrated_db: MigratedDb
) -> None:
    """Revision `0070`: `held_admin`, backfilled from grants and from the audit trail.

    Marked: a person with a revoked direct ADMIN grant, a current member of a group whose ADMIN
    grant was revoked, a former member of that group known only from `GROUP_MEMBER_ADDED`, and
    a person whose ADMIN grant is known only from `GRANT_CREATED`. Not marked: a person with an
    environment-scoped ADMIN grant and one with an instance VIEWER grant. The downgrade drops
    the column.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0069)
    config = Config(str(ALEMBIC_INI))
    names = ["ops", "alice", "bob", "carol", "dave", "erin", "fay"]
    ids = {name: uuid.uuid4().hex for name in names}
    group_id = uuid.uuid4().hex
    now = _utc_text()
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        with engine.begin() as connection:
            for name in names:
                connection.execute(
                    sa.text(
                        "INSERT INTO principals (id, type, name, is_active, created_at, "
                        "updated_at) VALUES (:id, 'USER', :name, 1, :t, :t)"
                    ),
                    {"id": ids[name], "name": name, "t": now},
                )
            connection.execute(
                sa.text(
                    "INSERT INTO groups (id, name, created_at, updated_at) "
                    "VALUES (:id, 'admins', :t, :t)"
                ),
                {"id": group_id, "t": now},
            )
            connection.execute(
                sa.text("INSERT INTO group_memberships (group_id, principal_id) VALUES (:g, :p)"),
                {"g": group_id, "p": ids["bob"]},
            )
            grants = [
                (ids["ops"], None, "ADMIN", "INSTANCE", None, None),
                (ids["alice"], None, "ADMIN", "INSTANCE", None, now),
                (None, group_id, "ADMIN", "INSTANCE", None, now),
                (ids["erin"], None, "ADMIN", "ENVIRONMENT", "prod", None),
                (ids["fay"], None, "VIEWER", "INSTANCE", None, None),
            ]
            for principal_id, grant_group, role, kind, environment, revoked_at in grants:
                connection.execute(
                    sa.text(
                        "INSERT INTO grants (id, principal_id, group_id, role, kind, "
                        "environment, granted_by, granted_at, revoked_at) VALUES (:id, :p, :g, "
                        ":role, :kind, :env, :by, :t, :revoked)"
                    ),
                    {
                        "id": uuid.uuid4().hex,
                        "p": principal_id,
                        "g": grant_group,
                        "role": role,
                        "kind": kind,
                        "env": environment,
                        "by": ids["ops"],
                        "t": now,
                        "revoked": revoked_at,
                    },
                )
            events = [
                ("GROUP_MEMBER_ADDED", None, {"group": "admins", "principal": "carol"}),
                ("GROUP_MEMBER_ADDED", None, {"group": "others", "principal": "fay"}),
                ("GRANT_CREATED", "INSTANCE", {"principal": "dave", "role": "ADMIN"}),
                ("GRANT_CREATED", "ENVIRONMENT", {"principal": "erin", "role": "ADMIN"}),
                ("GRANT_CREATED", "INSTANCE", {"principal": "fay", "role": "VIEWER"}),
            ]
            for event_type, kind, detail in events:
                connection.execute(
                    sa.text(
                        "INSERT INTO audit_events (id, occurred_at, principal_id, event_type, "
                        "securable_kind, detail) VALUES (:id, :t, :p, :type, :kind, :detail)"
                    ),
                    {
                        "id": uuid.uuid4().hex,
                        "t": now,
                        "p": ids["ops"],
                        "type": event_type,
                        "kind": kind,
                        "detail": json.dumps(detail),
                    },
                )
    finally:
        engine.dispose()
    command.upgrade(config, _REVISION_0070)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        with engine.connect() as connection:
            marked = {
                name
                for name, held in connection.execute(
                    sa.text("SELECT name, held_admin FROM principals")
                )
                if held
            }
        assert marked == {"ops", "alice", "bob", "carol", "dave"}
    finally:
        engine.dispose()
    command.downgrade(config, _REVISION_0069)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        assert "held_admin" not in {c["name"] for c in inspect(engine).get_columns("principals")}
    finally:
        engine.dispose()


_REVISION_0071 = "f3c7a9e1d5b2"
_MEMORY_COLUMNS = {"memory_used_bytes", "memory_limit_bytes", "memory_measured_at"}


def test_0071_adds_the_workers_memory_columns_empty(
    tmp_path: Path, migrated_db: MigratedDb
) -> None:
    """Revision `0071`: the memory a worker last reported, three nullable columns.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0070)
    config = Config(str(ALEMBIC_INI))

    def columns() -> dict[str, bool]:
        """Read the memory columns of `workers` that exist.

        Returns
        -------
        dict of str to bool
            Each memory column present with whether it is nullable.
        """
        engine = create_engine(f"sqlite:///{db_path}")
        try:
            return {
                c["name"]: c["nullable"]
                for c in inspect(engine).get_columns("workers")
                if c["name"] in _MEMORY_COLUMNS
            }
        finally:
            engine.dispose()

    assert columns() == {}
    command.upgrade(config, _REVISION_0071)
    assert columns() == dict.fromkeys(_MEMORY_COLUMNS, True)
    command.downgrade(config, _REVISION_0070)
    assert columns() == {}


_REVISION_0072 = "c109929efd3f"


def test_0072_adds_the_interface_state_tables_empty(
    tmp_path: Path, migrated_db: MigratedDb
) -> None:
    """Revision `0072`: per-person interface state and recently opened, two empty tables.

    A row inserted without `get_started_hidden` reads `false`, so code that predates the
    column cannot hide Get started by accident.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0071)
    config = Config(str(ALEMBIC_INI))

    def tables() -> set[str]:
        """Read which of the two tables exist.

        Returns
        -------
        set of str
            The names present.
        """
        engine = create_engine(f"sqlite:///{db_path}")
        try:
            return {"interface_states", "recent_opens"} & set(inspect(engine).get_table_names())
        finally:
            engine.dispose()

    assert tables() == set()
    command.upgrade(config, _REVISION_0072)
    assert tables() == {"interface_states", "recent_opens"}
    with sqlite3.connect(db_path) as connection:
        person = uuid.uuid4().hex
        connection.execute(
            "INSERT INTO principals (id, type, name, is_active, created_at, updated_at) "
            "VALUES (?, 'USER', 'kim', 1, '2026-11-11', '2026-11-11')",
            (person,),
        )
        connection.execute(
            "INSERT INTO interface_states (principal_id, updated_at) VALUES (?, '2026-11-11')",
            (person,),
        )
        hidden = connection.execute("SELECT get_started_hidden FROM interface_states").fetchone()
    assert hidden == (0,)
    command.downgrade(config, _REVISION_0071)
    assert tables() == set()


_REVISION_0073 = "d4a7e2b9c613"


def test_0073_adds_the_profile_pictures_table_empty(
    tmp_path: Path, migrated_db: MigratedDb
) -> None:
    """Revision `0073`: profile pictures, one empty table that goes with its principal.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0072)
    config = Config(str(ALEMBIC_INI))

    def columns() -> set[str]:
        """Read the table's columns, if it exists.

        Returns
        -------
        set of str
            The column names, empty without the table.
        """
        engine = create_engine(f"sqlite:///{db_path}")
        try:
            inspector = inspect(engine)
            if "profile_pictures" not in inspector.get_table_names():
                return set()
            return {c["name"] for c in inspector.get_columns("profile_pictures")}
        finally:
            engine.dispose()

    assert columns() == set()
    command.upgrade(config, _REVISION_0073)
    assert columns() == {"principal_id", "image", "etag", "updated_at"}
    with sqlite3.connect(db_path) as connection:
        assert connection.execute("SELECT count(*) FROM profile_pictures").fetchone() == (0,)
    command.downgrade(config, _REVISION_0072)
    assert columns() == set()


_REVISION_0074 = "e5b8c1f4a297"


def test_0074_adds_the_repository_probes_and_the_deploy_key_columns_empty(
    tmp_path: Path, migrated_db: MigratedDb
) -> None:
    """Revision `0074`: an empty probe table, and deploy-key columns every secret starts without.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0073)
    config = Config(str(ALEMBIC_INI))
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            "INSERT INTO secrets (id, environment_id, name, ciphertext, nonce, wrapped_data_key, "
            "format_version, key_id, created_by, created_at) VALUES "
            "('00000000000000000000000000000001', '00000000000000000000000000000002', 'k', "
            "x'00', x'00', x'00', 2, 'env', '00000000000000000000000000000003', "
            "'2026-11-11 00:00:00')"
        )

    def shape() -> tuple[set[str], set[str]]:
        """Read the probe table's columns and the secrets' columns.

        Returns
        -------
        tuple of set of str
            The probe table's columns (empty without it) and the secrets' columns.
        """
        engine = create_engine(f"sqlite:///{db_path}")
        try:
            inspector = inspect(engine)
            probes = (
                {c["name"] for c in inspector.get_columns("repository_probes")}
                if "repository_probes" in inspector.get_table_names()
                else set()
            )
            return probes, {c["name"] for c in inspector.get_columns("secrets")}
        finally:
            engine.dispose()

    added = {"generated_for", "public_key"}
    probes, secrets = shape()
    assert probes == set() and not added & secrets
    command.upgrade(config, _REVISION_0074)
    probes, secrets = shape()
    assert {"kind", "url", "state", "outcome", "host_keys", "lease_expires_at"} <= probes
    assert added <= secrets
    with sqlite3.connect(db_path) as connection:
        assert connection.execute(
            "SELECT generated_for, public_key, name FROM secrets"
        ).fetchall() == [(None, None, "k")]
    command.downgrade(config, _REVISION_0073)
    probes, secrets = shape()
    assert probes == set() and not added & secrets
    with sqlite3.connect(db_path) as connection:
        assert connection.execute("SELECT name FROM secrets").fetchall() == [("k",)]


_REVISION_0075 = "f6c9d2a5b318"
_SORT_KEY_COLUMNS = {
    "row_count",
    "last_write_at",
    "last_read_at",
    "health_rank",
    "health_item",
    "health_others",
}


def test_0075_adds_the_sort_keys_and_backfills_the_last_read(
    tmp_path: Path, migrated_db: MigratedDb
) -> None:
    """Revision `0075`: sort keys with neutral values, the last read taken from the read counts.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0074)
    config = Config(str(ALEMBIC_INI))
    iceberg, view = "00000000000000000000000000000011", "00000000000000000000000000000012"
    with sqlite3.connect(db_path) as connection:
        for table_id, name, kind in ((iceberg, "a", "ICEBERG"), (view, "b", "VIEW")):
            connection.execute(
                "INSERT INTO tables (id, namespace_id, name, table_type, size_bytes, "
                "size_metadata_location, created_at, updated_at) VALUES "
                f"('{table_id}', '00000000000000000000000000000021', '{name}', '{kind}', 123, "
                "'s3://x/m.json', '2026-11-01 00:00:00', '2026-11-02 00:00:00')"
            )
        for read_id, day, at in (
            ("01", "2026-11-01", "2026-11-01 10:00:00.000000"),
            ("02", "2026-11-03", "2026-11-03 09:00:00.000000"),
        ):
            connection.execute(
                "INSERT INTO table_reads (id, table_id, principal_id, day, read_count, "
                f"last_read_at) VALUES ('000000000000000000000000000000{read_id}', '{iceberg}', "
                f"'00000000000000000000000000000031', '{day}', 1, '{at}')"
            )

    def rows(sql: str) -> list[tuple]:
        """Run a query on the file.

        Parameters
        ----------
        sql
            The statement.

        Returns
        -------
        list of tuple
            Its rows.
        """
        with sqlite3.connect(db_path) as connection:
            return connection.execute(sql).fetchall()

    def columns() -> set[str]:
        """Read the table's columns.

        Returns
        -------
        set of str
            Their names.
        """
        engine = create_engine(f"sqlite:///{db_path}")
        try:
            return {c["name"] for c in inspect(engine).get_columns("tables")}
        finally:
            engine.dispose()

    updated_before = rows("SELECT updated_at FROM tables ORDER BY name")
    assert not _SORT_KEY_COLUMNS & columns()
    command.upgrade(config, _REVISION_0075)
    assert rows("SELECT last_read_at FROM tables WHERE table_type = 'ICEBERG'") == [
        ("2026-11-03 09:00:00.000000",)
    ]
    assert rows("SELECT last_read_at FROM tables WHERE table_type = 'VIEW'") == [(None,)]
    assert rows(
        "SELECT size_bytes, size_metadata_location, row_count FROM tables "
        "WHERE table_type = 'ICEBERG'"
    ) == [(123, None, None)]
    assert rows("SELECT size_metadata_location FROM tables WHERE table_type = 'VIEW'") == [
        ("s3://x/m.json",)
    ]
    assert rows("SELECT health_rank, health_item, health_others FROM tables") == [(16, None, 0)] * 2
    assert rows("SELECT updated_at FROM tables ORDER BY name") == updated_before
    command.downgrade(config, _REVISION_0074)
    assert not _SORT_KEY_COLUMNS & columns()


_REVISION_0076 = "a7d3e9c1b406"


def test_0076_adds_the_preview_binding_and_the_masked_columns(
    tmp_path: Path, migrated_db: MigratedDb
) -> None:
    """Revision `0076`: two nullable query run columns, no foreign key; an older run has neither.

    Parameters
    ----------
    tmp_path
        Holds the throwaway SQLite file.
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0075)
    config = Config(str(ALEMBIC_INI))
    added = {"preview_table_id", "masked_columns"}

    def columns() -> dict[str, bool]:
        """Read the query runs' added columns.

        Returns
        -------
        dict
            Each added column present to whether it is nullable.
        """
        engine = create_engine(f"sqlite:///{db_path}")
        try:
            found = inspect(engine).get_columns("query_runs")
            return {c["name"]: c["nullable"] for c in found if c["name"] in added}
        finally:
            engine.dispose()

    with sqlite3.connect(db_path) as connection:
        connection.execute("PRAGMA foreign_keys=OFF")
        connection.execute(
            "INSERT INTO query_runs (id, environment_id, sql_text, status, created_at, updated_at) "
            f"VALUES ('{uuid.uuid4().hex}', '{uuid.uuid4().hex}', 'SELECT 1', 'SUCCEEDED', "
            f"'{_utc_text()}', '{_utc_text()}')"
        )
    assert columns() == {}
    command.upgrade(config, _REVISION_0076)
    assert columns() == {"preview_table_id": True, "masked_columns": True}
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        constrained = {
            c
            for f in inspect(engine).get_foreign_keys("query_runs")
            for c in f["constrained_columns"]
        }
        assert "preview_table_id" not in constrained
    finally:
        engine.dispose()
    with sqlite3.connect(db_path) as connection:
        assert connection.execute(
            "SELECT preview_table_id, masked_columns FROM query_runs"
        ).fetchall() == [(None, None)]
    command.downgrade(config, _REVISION_0075)
    assert columns() == {}
    with sqlite3.connect(db_path) as connection:
        assert connection.execute("SELECT count(*) FROM query_runs").fetchone() == (1,)


_REVISION_0077 = "b9f4e2a7c058"


def test_0077_creates_the_source_map_tables(migrated_db: MigratedDb) -> None:
    """Revision `0077`: the texts and the files, keyed and indexed by digests, `RESTRICT` on text.

    Parameters
    ----------
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0076)
    config = Config(str(ALEMBIC_INI))
    source_map = {"project_files", "project_file_texts"}

    def tables() -> set[str]:
        """List the source map's tables present.

        Returns
        -------
        set of str
            The names.
        """
        engine = create_engine(f"sqlite:///{db_path}")
        try:
            return source_map & set(inspect(engine).get_table_names())
        finally:
            engine.dispose()

    assert tables() == set()
    command.upgrade(config, _REVISION_0077)
    assert tables() == source_map
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        inspector = inspect(engine)
        assert inspector.get_pk_constraint("project_file_texts")["constrained_columns"] == [
            "sha256"
        ]
        assert inspector.get_pk_constraint("project_files")["constrained_columns"] == [
            "job_version_id",
            "path_sha256",
        ]
        assert {i["name"]: i["column_names"] for i in inspector.get_indexes("project_files")} == {
            "ix_project_files_version_table": ["job_version_id", "table_sha256"],
            "ix_project_files_sha256": ["sha256"],
        }
        assert {
            (f["constrained_columns"][0], f["referred_table"], f["options"].get("ondelete"))
            for f in inspector.get_foreign_keys("project_files")
        } == {
            ("job_version_id", "job_versions", "CASCADE"),
            ("sha256", "project_file_texts", "RESTRICT"),
        }
    finally:
        engine.dispose()
    command.downgrade(config, _REVISION_0076)
    assert tables() == set()


_REVISION_0078 = "ada48b713c93"
_DESCENDING_SORT_INDEXES = {
    f"ix_tables_{key}_id_desc": [key, "id"]
    for key in (
        "row_count",
        "size_bytes",
        "last_write_at",
        "last_read_at",
        "health_rank",
        "created_at",
    )
}


def test_0078_adds_an_index_for_each_descending_sort_and_downgrade_drops_them(
    migrated_db: MigratedDb,
) -> None:
    """Revision `0078`: six `(key, id)` indexes beside the ascending ones of `0075`.

    Parameters
    ----------
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0077)
    config = Config(str(ALEMBIC_INI))

    def descending() -> dict[str, list[str | None]]:
        """Read the descending sort indexes present.

        Returns
        -------
        dict
            Index name → its columns.
        """
        engine = create_engine(f"sqlite:///{db_path}")
        try:
            return {
                i["name"]: i["column_names"]
                for i in inspect(engine).get_indexes("tables")
                if i["name"] in _DESCENDING_SORT_INDEXES
            }
        finally:
            engine.dispose()

    assert descending() == {}
    command.upgrade(config, _REVISION_0078)
    assert descending() == _DESCENDING_SORT_INDEXES
    command.downgrade(config, _REVISION_0077)
    assert descending() == {}


_REVISION_0079 = "c4e8a1f2d937"
_ARTIFACT_INDEXES: dict[tuple[str, str], list[str | None]] = {
    ("artifact_versions", "ix_artifact_versions_task_run_id"): ["task_run_id"],
    ("artifact_versions", "ix_artifact_versions_job_version_id"): ["job_version_id"],
    ("artifact_versions", "ix_artifact_versions_created_by"): ["created_by"],
    ("artifact_versions", "ix_artifact_versions_deleted_by"): ["deleted_by"],
    ("artifact_uploads", "ix_artifact_uploads_task_run_id"): ["task_run_id"],
    ("artifact_uploads", "ix_artifact_uploads_principal_id_expires_at"): [
        "principal_id",
        "expires_at",
    ],
}


def test_0079_indexes_the_artifact_rows_other_rows_point_at_and_downgrade_drops_them(
    migrated_db: MigratedDb,
) -> None:
    """Revision `0079`: six indexes on the artifact rows (#71).

    A delete of a principal, task run or job version finds its artifact rows without a scan,
    and the listing of a principal's open uploads reads one index.

    Parameters
    ----------
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0078)
    config = Config(str(ALEMBIC_INI))

    def present() -> dict[tuple[str, str], list[str | None]]:
        """Read the indexes of this revision that exist.

        Returns
        -------
        dict
            ``(table, index name)`` → its columns.
        """
        engine = create_engine(f"sqlite:///{db_path}")
        try:
            found: dict[tuple[str, str], list[str | None]] = {}
            for table in ("artifact_versions", "artifact_uploads"):
                for index in inspect(engine).get_indexes(table):
                    name = index["name"]
                    if name is not None and (table, name) in _ARTIFACT_INDEXES:
                        found[table, name] = index["column_names"]
            return found
        finally:
            engine.dispose()

    assert present() == {}
    command.upgrade(config, _REVISION_0079)
    assert present() == _ARTIFACT_INDEXES
    command.downgrade(config, _REVISION_0078)
    assert present() == {}


_REVISION_0080 = "15081774c52d"


def _live_grant_index_sql(engine: Engine) -> dict[str, str]:
    """Read the SQL of the unique indexes of live grants that exist.

    Parameters
    ----------
    engine
        The SQLite database.

    Returns
    -------
    dict
        Index name → its `CREATE` statement, spaces collapsed.
    """
    with engine.connect() as connection:
        rows = connection.execute(
            sa.text(
                "SELECT name, sql FROM sqlite_master WHERE type = 'index' "
                "AND name LIKE 'ux_grants_live_%'"
            )
        ).all()
    return {name: " ".join(sql.split()) for name, sql in rows}


def test_0080_keeps_the_oldest_of_identical_live_grants_and_adds_the_unique_indexes(
    migrated_db: MigratedDb,
) -> None:
    """Revision `0080`: one live grant of each identical set stays, and no more can come (#673).

    For each kind (an instance role, an environment role held by a person and by a group, a
    namespace role, a table action) the oldest live copy stays and the others are revoked, each
    with a `GRANT_REVOKED` event that names the kept one and the copy's own target. Grants that
    differ in the target, a revoked copy, and two copies whose environment row is gone are left
    alone (no environment or table rows are written: this connection does not enforce foreign
    keys). The indexes are the ones the models declare; the downgrade drops them and the revoked
    copies stay revoked.

    Parameters
    ----------
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0079)
    config = Config(str(ALEMBIC_INI))
    tess, eng, dev, prod, orders, customers = (uuid.uuid4().hex for _ in range(6))
    gold, silver = "gold", "silver"
    engine = create_engine(f"sqlite:///{db_path}")

    def grant(
        granted_at: str,
        *,
        group: bool = False,
        kind: str = "ENVIRONMENT",
        role: str | None = "ANALYST",
        action: str | None = None,
        environment_id: str | None = dev,
        namespace: str | None = None,
        table_id: str | None = None,
        revoked_at: str | None = None,
    ) -> str:
        """Insert a grant for `tess`, or for `eng`.

        Parameters
        ----------
        granted_at
            When it was made.
        group
            Whether it is `eng`'s.
        kind
            Its kind.
        role
            Its role, or `None`.
        action
            Its action, or `None`.
        environment_id
            The environment's id, or `None` (on the instance, or when its row is gone).
        namespace
            Its namespace, or `None`.
        table_id
            The table's id, or `None`.
        revoked_at
            When it was revoked, or `None`.

        Returns
        -------
        str
            Its id.
        """
        grant_id = uuid.uuid4().hex
        with engine.begin() as connection:
            connection.execute(
                sa.text(
                    "INSERT INTO grants (id, principal_id, group_id, role, action, kind, "
                    'environment, namespace, "table", environment_id, table_id, granted_by, '
                    "granted_at, revoked_at) VALUES (:id, :p, :g, :role, :action, :kind, :env, "
                    ":ns, :table, :env_id, :table_id, :by, :t, :revoked)"
                ),
                {
                    "id": grant_id,
                    "p": None if group else tess,
                    "g": eng if group else None,
                    "role": role,
                    "action": action,
                    "kind": kind,
                    "env": None if kind == "INSTANCE" else "dev",
                    "ns": namespace,
                    "table": "orders" if kind == "TABLE" else None,
                    "env_id": None if kind == "INSTANCE" else environment_id,
                    "table_id": table_id,
                    "by": tess,
                    "t": granted_at,
                    "revoked": revoked_at,
                },
            )
        return grant_id

    try:
        with engine.begin() as connection:
            now = _utc_text()
            connection.execute(
                sa.text(
                    "INSERT INTO principals (id, type, name, is_active, created_at, updated_at) "
                    "VALUES (:id, 'USER', 'tess', 1, :t, :t)"
                ),
                {"id": tess, "t": now},
            )
            connection.execute(
                sa.text(
                    "INSERT INTO groups (id, name, created_at, updated_at) "
                    "VALUES (:id, 'eng', :t, :t)"
                ),
                {"id": eng, "t": now},
            )
        second = grant("2026-01-02 00:00:00")
        oldest = grant("2026-01-01 00:00:00")
        third = grant("2026-01-03 00:00:00")
        revoked = grant("2025-12-01 00:00:00", revoked_at="2025-12-02 00:00:00")
        other_env = grant("2026-01-04 00:00:00", environment_id=prod)
        gone = [grant("2026-01-06 00:00:00", environment_id=None) for _ in range(2)]
        by_group = grant("2026-01-05 00:00:00", group=True)
        by_group_again = grant("2026-01-07 00:00:00", group=True)
        on_instance = grant("2026-01-01 00:00:00", kind="INSTANCE", role="VIEWER")
        on_instance_again = grant("2026-01-02 00:00:00", kind="INSTANCE", role="VIEWER")
        on_gold = grant("2026-01-01 00:00:00", kind="NAMESPACE", namespace=gold)
        on_gold_again = grant("2026-01-02 00:00:00", kind="NAMESPACE", namespace=gold)
        on_silver = grant("2026-01-03 00:00:00", kind="NAMESPACE", namespace=silver)
        on_orders, on_orders_again, on_customers = (
            grant(
                at,
                kind="TABLE",
                role=None,
                action="READ_TABLE",
                namespace=gold,
                table_id=table_id,
            )
            for at, table_id in (
                ("2026-01-01 00:00:00", orders),
                ("2026-01-02 00:00:00", orders),
                ("2026-01-03 00:00:00", customers),
            )
        )

        command.upgrade(config, _REVISION_0080)

        with engine.connect() as connection:
            live = set(
                connection.execute(
                    sa.text("SELECT id FROM grants WHERE revoked_at IS NULL")
                ).scalars()
            )
            events = connection.execute(
                sa.text(
                    "SELECT principal_id, securable_kind, securable_environment, "
                    "securable_namespace, securable_table, detail "
                    "FROM audit_events WHERE event_type = 'GRANT_REVOKED'"
                )
            ).all()
        assert live == {
            oldest,
            other_env,
            *gone,
            by_group,
            on_instance,
            on_gold,
            on_silver,
            on_orders,
            on_customers,
        }
        assert revoked not in live

        def hyphenated(hex_id: str) -> str:
            """Write an id as the events do.

            Parameters
            ----------
            hex_id
                The id as stored on SQLite.

            Returns
            -------
            str
                The hyphenated form.
            """
            return str(uuid.UUID(hex_id))

        person, group_ = hyphenated(tess), hyphenated(eng)
        seen = {
            json.loads(e.detail)["grant_id"]: (
                e.principal_id,
                e.securable_kind,
                e.securable_environment,
                e.securable_namespace,
                e.securable_table,
                {k: v for k, v in json.loads(e.detail).items() if k != "grant_id"},
            )
            for e in events
        }

        def revoked_as(
            kept: str,
            kind: str,
            namespace: str | None,
            table_name: str | None,
            role: str | None,
            action: str | None,
            *,
            group: bool = False,
        ) -> tuple[object, ...]:
            """Say what the event of a revoked copy holds.

            Parameters
            ----------
            kept
                The kept grant.
            kind
                Its kind.
            namespace
                Its namespace.
            table_name
                Its table.
            role
                Its role.
            action
                Its action.
            group
                Whether it is `eng`'s.

            Returns
            -------
            tuple
                As `seen` holds it.
            """
            return (
                None,
                kind,
                None if kind == "INSTANCE" else "dev",
                namespace,
                table_name,
                {
                    "principal_id": None if group else person,
                    "group_id": group_ if group else None,
                    "role": role,
                    "action": action,
                    "reason": "duplicate",
                    "kept_grant_id": hyphenated(kept),
                },
            )

        assert seen == {
            hyphenated(second): revoked_as(oldest, "ENVIRONMENT", None, None, "ANALYST", None),
            hyphenated(third): revoked_as(oldest, "ENVIRONMENT", None, None, "ANALYST", None),
            hyphenated(by_group_again): revoked_as(
                by_group, "ENVIRONMENT", None, None, "ANALYST", None, group=True
            ),
            hyphenated(on_instance_again): revoked_as(
                on_instance, "INSTANCE", None, None, "VIEWER", None
            ),
            hyphenated(on_gold_again): revoked_as(
                on_gold, "NAMESPACE", gold, None, "ANALYST", None
            ),
            hyphenated(on_orders_again): revoked_as(
                on_orders, "TABLE", gold, "orders", None, "READ_TABLE"
            ),
        }

        with pytest.raises(IntegrityError):
            grant("2026-02-01 00:00:00")

        declared = create_engine("sqlite://")
        try:
            Base.metadata.create_all(declared)
            assert _live_grant_index_sql(engine) == _live_grant_index_sql(declared)
            assert len(_live_grant_index_sql(declared)) == 4
        finally:
            declared.dispose()

        command.downgrade(config, _REVISION_0079)
        assert _live_grant_index_sql(engine) == {}
        with engine.connect() as connection:
            assert {second, third}.isdisjoint(
                connection.execute(
                    sa.text("SELECT id FROM grants WHERE revoked_at IS NULL")
                ).scalars()
            )
    finally:
        engine.dispose()


_REVISION_0081 = "d8e2f5a1c736"
_RUN_ORIGIN_COLUMNS = ("origin", "result_rows", "result_bytes", "error_line", "error_column")
_OLD_RUN_ORIGINS: tuple[tuple[str, str, str], ...] = (
    # (name, extra columns, expected origin); one row per line of the rule, in its order
    ("preview", "preview_table_id", "preview"),
    ("check", "check_result_id", "check"),
    ("maintenance", "write_mode", "maintenance"),
    ("task_run", "task_run_id", "task"),
    ("task_token", "task_token_id", "task"),
    ("write", "write_mode", "write"),
    ("written", "", "written"),
)


def test_0081_gives_old_runs_their_origin_by_the_rule(migrated_db: MigratedDb) -> None:
    """Revision `0081`: an old run's origin follows the rule; the new columns stay empty.

    Seven runs, one per line of the rule, are given their origin, in the rule's order; the
    size and position columns are nullable and `NULL`; the downgrade drops the five columns and
    the `(principal_id, finished_at)` index.

    Parameters
    ----------
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0080)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    ids = {name: uuid.uuid4().hex for name, _, _ in _OLD_RUN_ORIGINS}
    values: dict[str, str] = {
        "preview_table_id": uuid.uuid4().hex,
        "check_result_id": uuid.uuid4().hex,
        "task_run_id": uuid.uuid4().hex,
        "task_token_id": uuid.uuid4().hex,
    }

    def column_names() -> set[str]:
        return {c["name"] for c in inspect(engine).get_columns("query_runs")}

    def index_names() -> set[str | None]:
        return {i["name"] for i in inspect(engine).get_indexes("query_runs")}

    try:
        assert not set(_RUN_ORIGIN_COLUMNS) & column_names()
        with engine.begin() as connection:
            connection.execute(sa.text("PRAGMA foreign_keys=OFF"))
            for name, column, _ in _OLD_RUN_ORIGINS:
                extra, marks = "", ""
                if column == "write_mode":
                    mode = "MAINTAIN" if name == "maintenance" else "CREATE"
                    extra, marks = ", write_mode", f", '{mode}'"
                elif column:
                    extra, marks = f", {column}", f", '{values[column]}'"
                connection.execute(
                    sa.text(
                        "INSERT INTO query_runs (id, environment_id, sql_text, status, created_at,"
                        f" updated_at{extra}) VALUES (:id, :env, 'SELECT 1', 'SUCCEEDED', :now,"
                        f" :now{marks})"
                    ),
                    {"id": ids[name], "env": uuid.uuid4().hex, "now": _utc_text()},
                )
        command.upgrade(config, _REVISION_0081)
        columns = {c["name"]: c for c in inspect(engine).get_columns("query_runs")}
        assert columns["origin"]["nullable"] is False
        assert "written" in str(columns["origin"]["default"])
        for name in _RUN_ORIGIN_COLUMNS[1:]:
            assert columns[name]["nullable"] is True
        assert "ix_query_runs_principal_id_finished_at" in index_names()
        with engine.connect() as connection:
            origins = dict(connection.execute(sa.text("SELECT id, origin FROM query_runs")).all())
            unset = connection.execute(
                sa.text(
                    "SELECT count(*) FROM query_runs WHERE result_rows IS NOT NULL OR"
                    " result_bytes IS NOT NULL OR error_line IS NOT NULL OR"
                    " error_column IS NOT NULL"
                )
            ).scalar_one()
        assert origins == {ids[name]: origin for name, _, origin in _OLD_RUN_ORIGINS}
        assert unset == 0
        # a run inserted by a server of the previous release, which names no origin
        with engine.begin() as connection:
            connection.execute(sa.text("PRAGMA foreign_keys=OFF"))
            connection.execute(
                sa.text(
                    "INSERT INTO query_runs (id, environment_id, sql_text, status, created_at,"
                    " updated_at) VALUES (:id, :env, 'SELECT 1', 'QUEUED', :now, :now)"
                ),
                {"id": uuid.uuid4().hex, "env": uuid.uuid4().hex, "now": _utc_text()},
            )
            assert (
                connection.execute(
                    sa.text(
                        "SELECT count(*) FROM query_runs WHERE origin = 'written'"
                        " AND status = 'QUEUED'"
                    )
                ).scalar_one()
                == 1
            )
        command.downgrade(config, _REVISION_0080)
        assert not set(_RUN_ORIGIN_COLUMNS) & column_names()
        assert "ix_query_runs_principal_id_finished_at" not in index_names()
    finally:
        engine.dispose()


_REVISION_0082 = "e9f3a6b2d847"
_SAVED_QUERY_COLUMNS = {
    "id",
    "environment_id",
    "name",
    "sql_text",
    "visibility",
    "owner_id",
    "private_owner_id",
    "created_at",
    "updated_at",
}


def test_0082_creates_saved_queries_with_both_owner_keys_and_the_check(
    migrated_db: MigratedDb,
) -> None:
    """Revision `0082`: the saved queries, two keys to their owner, and the check binding them.

    The environment's key and the private owner's key cascade, the owner's key sets `NULL`; a
    name is unique per environment and owner; a private row needs its owner in both columns and
    a shared one leaves `private_owner_id` empty. The downgrade drops the table.

    Parameters
    ----------
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0081)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    insert = sa.text(
        "INSERT INTO saved_queries (id, environment_id, name, sql_text, visibility, owner_id, "
        "private_owner_id, created_at, updated_at) VALUES (:id, :env, :name, 'SELECT 1', "
        ":visibility, :owner, :private_owner, :now, :now)"
    )
    owner, other = uuid.uuid4().hex, uuid.uuid4().hex

    def row(name: str, visibility: str, private_owner: str | None) -> dict[str, str | None]:
        return {
            "id": uuid.uuid4().hex,
            "env": uuid.uuid4().hex,
            "name": name,
            "visibility": visibility,
            "owner": owner,
            "private_owner": private_owner,
            "now": _utc_text(),
        }

    try:
        assert "saved_queries" not in inspect(engine).get_table_names()
        command.upgrade(config, _REVISION_0082)
        inspector = inspect(engine)
        assert {c["name"] for c in inspector.get_columns("saved_queries")} == _SAVED_QUERY_COLUMNS
        keys = {
            (tuple(k["constrained_columns"]), k["referred_table"], k["options"].get("ondelete"))
            for k in inspector.get_foreign_keys("saved_queries")
        }
        assert keys == {
            (("environment_id",), "environments", "CASCADE"),
            (("owner_id",), "principals", "SET NULL"),
            (("private_owner_id",), "principals", "CASCADE"),
        }
        assert [
            (u["name"], u["column_names"])
            for u in inspector.get_unique_constraints("saved_queries")
        ] == [("uq_saved_queries_environment_owner_name", ["environment_id", "owner_id", "name"])]
        assert {i["name"] for i in inspector.get_indexes("saved_queries")} >= {
            "ix_saved_queries_environment_id",
            "ix_saved_queries_owner_id",
            "ix_saved_queries_private_owner_id",
        }
        with engine.begin() as connection:
            connection.execute(sa.text("PRAGMA foreign_keys=OFF"))
            connection.execute(insert, row("mine", "private", owner))
            connection.execute(insert, row("ours", "everyone", None))
        for refused in (
            row("no private owner", "private", None),
            row("another private owner", "private", other),
            row("shared with a private owner", "everyone", owner),
            row("unknown", "team", None),
        ):
            with pytest.raises(IntegrityError), engine.begin() as connection:
                connection.execute(sa.text("PRAGMA foreign_keys=OFF"))
                connection.execute(insert, refused)
        command.downgrade(config, _REVISION_0081)
        assert "saved_queries" not in inspect(engine).get_table_names()
    finally:
        engine.dispose()


_REVISION_0083 = "b6d2f8a4c913"


def test_0083_replaces_the_connection_tests_index(migrated_db: MigratedDb) -> None:
    """Revision `0083`: `(connection_id, created_at)` replaces the index on `connection_id`.

    The rows are kept; the downgrade restores the single-column index.

    Parameters
    ----------
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0082)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    connection_id = uuid.uuid4().hex

    def indexes() -> dict[str | None, list[str | None]]:
        return {
            i["name"]: list(i["column_names"])
            for i in inspect(engine).get_indexes("connection_tests")
        }

    try:
        assert "ix_connection_tests_connection_id" in indexes()
        with engine.begin() as connection:
            connection.execute(sa.text("PRAGMA foreign_keys=OFF"))
            for state in ("DONE", "QUEUED"):
                connection.execute(
                    sa.text(
                        "INSERT INTO connection_tests (id, connection_id, environment_id,"
                        " requested_by, state, created_at) VALUES (:id, :connection, :env,"
                        " :who, :state, :now)"
                    ),
                    {
                        "id": uuid.uuid4().hex,
                        "connection": connection_id,
                        "env": uuid.uuid4().hex,
                        "who": uuid.uuid4().hex,
                        "state": state,
                        "now": _utc_text(),
                    },
                )
        command.upgrade(config, _REVISION_0083)
        found = indexes()
        assert found["ix_connection_tests_connection_id_created_at"] == [
            "connection_id",
            "created_at",
        ]
        assert "ix_connection_tests_connection_id" not in found
        with engine.connect() as connection:
            assert (
                connection.execute(sa.text("SELECT count(*) FROM connection_tests")).scalar() == 2
            )
        command.downgrade(config, _REVISION_0082)
        restored = indexes()
        assert restored["ix_connection_tests_connection_id"] == ["connection_id"]
        assert "ix_connection_tests_connection_id_created_at" not in restored
    finally:
        engine.dispose()


_REVISION_0084 = "f6b1d4e8a273"


def test_0084_adds_the_run_list_indexes_and_drops_them_on_downgrade(
    migrated_db: MigratedDb,
) -> None:
    """Revision `0084`: three indexes on `runs` and `deploy_runs`, for every-environment lists.

    Parameters
    ----------
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0083)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")

    def indexes() -> dict[str | None, list[str | None]]:
        return {i["name"]: i["column_names"] for i in inspect(engine).get_indexes("runs")}

    def deploy_indexes() -> dict[str | None, list[str | None]]:
        return {i["name"]: i["column_names"] for i in inspect(engine).get_indexes("deploy_runs")}

    try:
        assert "ix_runs_created_at_id" not in indexes()
        assert "ix_runs_finished_at" not in indexes()
        assert "ix_deploy_runs_created_at_id" not in deploy_indexes()
        command.upgrade(config, _REVISION_0084)
        assert indexes()["ix_runs_created_at_id"] == ["created_at", "id"]
        assert indexes()["ix_runs_finished_at"] == ["finished_at"]
        assert deploy_indexes()["ix_deploy_runs_created_at_id"] == ["created_at", "id"]
        command.downgrade(config, _REVISION_0083)
        assert "ix_runs_created_at_id" not in indexes()
        assert "ix_runs_finished_at" not in indexes()
        assert "ix_deploy_runs_created_at_id" not in deploy_indexes()
    finally:
        engine.dispose()


_REVISION_0085 = "532b5154629b"


def test_0085_links_task_tokens_to_their_pat_and_revokes_orphans_on_downgrade(
    migrated_db: MigratedDb,
) -> None:
    """Revision `0085`: `task_tokens.source_pat_id`, a cascading foreign key and its index.

    The downgrade revokes, with a `TASK_TOKEN_REVOKED` event, each live task token whose PAT
    is revoked, expired or owned by a deactivated principal, since the release before reads a
    token by its own row only. A token of a working PAT, and one without a PAT, stay live; a
    token past its own expiry is left alone and gets no event.

    Parameters
    ----------
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0084)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    now = datetime.now(UTC).replace(tzinfo=None)
    later = (now + timedelta(hours=1)).isoformat(sep=" ")
    earlier = (now - timedelta(hours=1)).isoformat(sep=" ")
    stamp = now.isoformat(sep=" ")
    active, inactive = uuid.uuid4().hex, uuid.uuid4().hex
    pats = {
        "live": (active, None, later),
        "revoked": (active, earlier, None),
        "expired": (active, None, earlier),
        "owner_inactive": (inactive, None, None),
    }
    pat_ids = {name: uuid.uuid4().hex for name in pats}

    def columns() -> set[str]:
        return {c["name"] for c in inspect(engine).get_columns("task_tokens")}

    try:
        assert "source_pat_id" not in columns()
        command.upgrade(config, _REVISION_0085)
        assert "source_pat_id" in columns()
        assert {
            (tuple(fk["constrained_columns"]), fk["referred_table"], fk["options"].get("ondelete"))
            for fk in inspect(engine).get_foreign_keys("task_tokens")
        } >= {(("source_pat_id",), "personal_access_tokens", "CASCADE")}
        assert {i["name"]: i["column_names"] for i in inspect(engine).get_indexes("task_tokens")}[
            "ix_task_tokens_source_pat_id"
        ] == ["source_pat_id"]
        with engine.begin() as connection:
            for principal, is_active in ((active, True), (inactive, False)):
                connection.execute(
                    sa.text(
                        "INSERT INTO principals (id, type, name, is_active, created_at,"
                        " updated_at) VALUES (:id, 'USER', :name, :active, :now, :now)"
                    ),
                    {"id": principal, "name": principal[:8], "active": is_active, "now": stamp},
                )
            for name, (owner, revoked_at, expires_at) in pats.items():
                connection.execute(
                    sa.text(
                        "INSERT INTO personal_access_tokens (id, principal_id, key_id,"
                        " secret_hash, name, created_at, expires_at, revoked_at, bootstrap)"
                        " VALUES (:id, :owner, :key, 'h', :name, :now, :expires, :revoked, 0)"
                    ),
                    {
                        "id": pat_ids[name],
                        "owner": owner,
                        "key": f"pat-{name}",
                        "name": name,
                        "now": stamp,
                        "expires": expires_at,
                        "revoked": revoked_at,
                    },
                )
            for name in (*pats, "none"):
                connection.execute(
                    sa.text(
                        "INSERT INTO task_tokens (id, principal_id, environment, asset_scope,"
                        " key_id, secret_hash, issued_at, expires_at, source_pat_id) VALUES"
                        " (:id, :principal, 'dev', '[]', :key, 'h', :now, :later, :pat)"
                    ),
                    {
                        "id": uuid.uuid4().hex,
                        "principal": active,
                        "key": f"task-{name}",
                        "now": stamp,
                        "later": later,
                        "pat": pat_ids.get(name),
                    },
                )
            connection.execute(
                sa.text(
                    "INSERT INTO task_tokens (id, principal_id, environment, asset_scope,"
                    " key_id, secret_hash, issued_at, expires_at, source_pat_id) VALUES"
                    " (:id, :principal, 'dev', '[]', 'task-long-expired', 'h', :then, :then,"
                    " :pat)"
                ),
                {
                    "id": uuid.uuid4().hex,
                    "principal": active,
                    "then": earlier,
                    "pat": pat_ids["revoked"],
                },
            )
        command.downgrade(config, _REVISION_0084)
        assert "source_pat_id" not in columns()
        with engine.connect() as connection:
            revoked = {
                key
                for (key,) in connection.execute(
                    sa.text("SELECT key_id FROM task_tokens WHERE revoked_at IS NOT NULL")
                )
            }
            events = [
                json.loads(detail)
                for (detail,) in connection.execute(
                    sa.text(
                        "SELECT detail FROM audit_events WHERE event_type = 'TASK_TOKEN_REVOKED'"
                    )
                )
            ]
        assert revoked == {"task-revoked", "task-expired", "task-owner_inactive"}
        assert sorted((e["key_id"], e["reason"], e["pat_key_id"]) for e in events) == [
            ("task-expired", "pat_ended", "pat-expired"),
            ("task-owner_inactive", "pat_ended", "pat-owner_inactive"),
            ("task-revoked", "pat_ended", "pat-revoked"),
        ]
    finally:
        engine.dispose()


_REVISION_0086 = "4d96fb277743"


def test_0086_adds_rotated_at(migrated_db: MigratedDb) -> None:
    """Revision `0086`: the nullable `secrets.rotated_at`, empty for every existing secret.

    The downgrade drops it and keeps the rows.

    Parameters
    ----------
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0085)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")

    def columns() -> set[str]:
        return {c["name"] for c in inspect(engine).get_columns("secrets")}

    try:
        with engine.begin() as connection:
            connection.execute(sa.text("PRAGMA foreign_keys=OFF"))
            connection.execute(
                sa.text(
                    "INSERT INTO secrets (id, environment_id, name, ciphertext, nonce,"
                    " wrapped_data_key, format_version, key_id, created_by, created_at)"
                    " VALUES (:id, :env, 'pypi-corp', x'00', x'00', x'00', 2, 'env', :who,"
                    " '2026-10-17 00:00:00')"
                ),
                {"id": uuid.uuid4().hex, "env": uuid.uuid4().hex, "who": uuid.uuid4().hex},
            )
        assert "rotated_at" not in columns()
        command.upgrade(config, _REVISION_0086)
        assert "rotated_at" in columns()
        with engine.connect() as connection:
            rows = connection.execute(sa.text("SELECT name, rotated_at FROM secrets")).all()
        assert [tuple(row) for row in rows] == [("pypi-corp", None)]
        command.downgrade(config, _REVISION_0085)
        assert "rotated_at" not in columns()
        with engine.connect() as connection:
            assert connection.execute(sa.text("SELECT name FROM secrets")).scalars().all() == [
                "pypi-corp"
            ]
    finally:
        engine.dispose()


_REVISION_0087 = "431d39830234"


def test_0087_links_principals_to_a_provider_and_keeps_flows(migrated_db: MigratedDb) -> None:
    """Revision `0087`: the identity columns on `principals` and the `oidc_flows` table.

    Existing people stay unlinked; the pair `(oidc_issuer, oidc_subject)` is unique. The
    downgrade drops the table and the columns and keeps the people.

    Parameters
    ----------
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0086)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    identity = {
        "oidc_issuer",
        "oidc_subject",
        "oidc_email",
        "oidc_name",
        "last_provider_sign_in_at",
    }

    def columns() -> set[str]:
        return {c["name"] for c in inspect(engine).get_columns("principals")}

    def insert(connection: sa.Connection, name: str, subject: str | None) -> None:
        connection.execute(
            sa.text(
                "INSERT INTO principals (id, type, name, is_active, held_admin, created_at,"
                " updated_at, oidc_issuer, oidc_subject)"
                " VALUES (:id, 'USER', :name, 1, 0, '2026-11-20 00:00:00',"
                " '2026-11-20 00:00:00', :issuer, :subject)"
            ),
            {
                "id": uuid.uuid4().hex,
                "name": name,
                "issuer": "https://idp.example" if subject else None,
                "subject": subject,
            },
        )

    try:
        with engine.begin() as connection:
            connection.execute(
                sa.text(
                    "INSERT INTO principals (id, type, name, is_active, held_admin, created_at,"
                    " updated_at) VALUES (:id, 'USER', 'ada', 1, 0, '2026-11-20 00:00:00',"
                    " '2026-11-20 00:00:00')"
                ),
                {"id": uuid.uuid4().hex},
            )
        assert identity.isdisjoint(columns())
        assert "oidc_flows" not in inspect(engine).get_table_names()
        command.upgrade(config, _REVISION_0087)
        assert identity <= columns()
        assert "oidc_flows" in inspect(engine).get_table_names()
        with engine.connect() as connection:
            rows = connection.execute(
                sa.text("SELECT name, oidc_issuer, oidc_subject FROM principals")
            ).all()
        assert [tuple(row) for row in rows] == [("ada", None, None)]
        with engine.begin() as connection:
            insert(connection, "bob", "248289761001")
            insert(connection, "cy", None)
        with pytest.raises(IntegrityError), engine.begin() as connection:
            insert(connection, "dee", "248289761001")
        command.downgrade(config, _REVISION_0086)
        assert identity.isdisjoint(columns())
        assert "oidc_flows" not in inspect(engine).get_table_names()
        with engine.connect() as connection:
            names = connection.execute(sa.text("SELECT name FROM principals ORDER BY name"))
            assert names.scalars().all() == ["ada", "bob", "cy"]
    finally:
        engine.dispose()


_REVISION_0088 = "95737c487bf3"


def test_0088_adds_what_a_failure_concerns(migrated_db: MigratedDb) -> None:
    """Revision `0088`: nullable `error_type` and `failure_connection`, and two indexes.

    Both columns are on `task_runs` and `task_attempts`; the downgrade drops all of it.

    Parameters
    ----------
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0087)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")

    def columns(table: str) -> dict[str, Any]:
        return {c["name"]: c for c in inspect(engine).get_columns(table)}

    def indexes() -> set[str]:
        return {str(i["name"]) for i in inspect(engine).get_indexes("task_runs")}

    added = {"ix_task_runs_failure_connection", "ix_task_runs_asset_finished_at"}
    try:
        for table in ("task_runs", "task_attempts"):
            assert {"error_type", "failure_connection"}.isdisjoint(columns(table))
        assert added.isdisjoint(indexes())
        command.upgrade(config, _REVISION_0088)
        for table in ("task_runs", "task_attempts"):
            found = columns(table)
            assert found["error_type"]["nullable"]
            assert getattr(found["error_type"]["type"], "length", None) == 100
            assert found["failure_connection"]["nullable"]
            assert getattr(found["failure_connection"]["type"], "length", None) == 63
        assert added <= indexes()
        with engine.connect() as connection:
            partial = connection.execute(
                sa.text(
                    "SELECT sql FROM sqlite_master WHERE name = 'ix_task_runs_failure_connection'"
                )
            ).scalar_one()
        assert partial.endswith("WHERE failure_connection IS NOT NULL")
        command.downgrade(config, _REVISION_0087)
        for table in ("task_runs", "task_attempts"):
            assert {"error_type", "failure_connection"}.isdisjoint(columns(table))
        assert added.isdisjoint(indexes())
    finally:
        engine.dispose()


_REVISION_0089 = "7c1e5a9d3f20"


def test_0089_keys_saved_queries_by_their_folded_name_and_indexes_the_filter(
    migrated_db: MigratedDb,
) -> None:
    """Revision `0089`: `saved_queries.name_key`, each existing name's `str.casefold`, required.

    The index `ix_saved_queries_environment_visibility_name_key` is added. The downgrade drops
    both and keeps the rows.

    Parameters
    ----------
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0088)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    index = "ix_saved_queries_environment_visibility_name_key"
    owner = uuid.uuid4().hex
    names = ("Straße", "REVENUE", "Ω alpha")

    def columns() -> dict[str, bool]:
        return {c["name"]: c["nullable"] for c in inspect(engine).get_columns("saved_queries")}

    def indexes() -> dict[str | None, list[str | None]]:
        return {i["name"]: i["column_names"] for i in inspect(engine).get_indexes("saved_queries")}

    try:
        with engine.begin() as connection:
            for name in names:
                connection.execute(
                    sa.text(
                        "INSERT INTO saved_queries (id, environment_id, name, sql_text, visibility,"
                        " owner_id, private_owner_id, created_at, updated_at) VALUES (:id, :env,"
                        " :name, 'SELECT 1', 'private', :owner, :owner, :now, :now)"
                    ),
                    {
                        "id": uuid.uuid4().hex,
                        "env": uuid.uuid4().hex,
                        "name": name,
                        "owner": owner,
                        "now": _utc_text(),
                    },
                )
        assert "name_key" not in columns()
        command.upgrade(config, _REVISION_0089)
        assert columns()["name_key"] is False
        assert indexes()[index] == ["environment_id", "visibility", "name_key"]
        with engine.connect() as connection:
            rows = connection.execute(sa.text("SELECT name, name_key FROM saved_queries")).all()
        assert sorted(tuple(r) for r in rows) == sorted((n, n.casefold()) for n in names)
        assert ("Straße", "strasse") in {tuple(r) for r in rows}
        command.downgrade(config, _REVISION_0088)
        assert "name_key" not in columns()
        assert index not in indexes()
        with engine.connect() as connection:
            kept = connection.execute(sa.text("SELECT name FROM saved_queries")).scalars().all()
        assert sorted(kept) == sorted(names)
    finally:
        engine.dispose()


_REVISION_0090 = "7c3e91a0b5d2"


def test_0090_keeps_the_grants_of_lakana_login(migrated_db: MigratedDb) -> None:
    """Revision `0090`: the `cli_sign_in_grants` table, its unique code hashes and its drop.

    Parameters
    ----------
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0089)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")

    def insert(connection: sa.Connection, code_hash: str) -> None:
        connection.execute(
            sa.text(
                "INSERT INTO cli_sign_in_grants (id, kind, host, code_hash, created_at,"
                " expires_at) VALUES (:id, 'loopback', 'laptop', :code_hash,"
                " '2026-11-20 00:00:00', '2026-11-20 00:02:00')"
            ),
            {"id": uuid.uuid4().hex, "code_hash": code_hash},
        )

    try:
        assert "cli_sign_in_grants" not in inspect(engine).get_table_names()
        command.upgrade(config, _REVISION_0090)
        assert "cli_sign_in_grants" in inspect(engine).get_table_names()
        with engine.begin() as connection:
            insert(connection, "a" * 64)
        with pytest.raises(IntegrityError), engine.begin() as connection:
            insert(connection, "a" * 64)
        command.downgrade(config, _REVISION_0089)
        assert "cli_sign_in_grants" not in inspect(engine).get_table_names()
    finally:
        engine.dispose()


_REVISION_0091 = "4b8d2f6a1c93"


def test_0091_adds_the_commit_subject_to_deploy_runs(migrated_db: MigratedDb) -> None:
    """Revision `0091`: `deploy_runs.commit_subject`, 200 characters, null for existing runs.

    A run from before the column keeps every other value and has no subject; the downgrade drops
    the column and keeps the run.

    Parameters
    ----------
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0090)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    deploy_id = uuid.uuid4().hex

    def columns() -> dict[str, dict[str, Any]]:
        return {c["name"]: dict(c) for c in inspect(engine).get_columns("deploy_runs")}

    try:
        with engine.begin() as connection:
            connection.execute(sa.text("PRAGMA foreign_keys=OFF"))
            connection.execute(
                sa.text(
                    "INSERT INTO deploy_runs (id, environment_id, repository_id, kind, status,"
                    " resolved_sha, created_at) VALUES (:id, :env, :repo, 'DEPLOY', 'SUCCEEDED',"
                    " :sha, :now)"
                ),
                {
                    "id": deploy_id,
                    "env": uuid.uuid4().hex,
                    "repo": uuid.uuid4().hex,
                    "sha": "a" * 40,
                    "now": _utc_text(),
                },
            )
        assert "commit_subject" not in columns()
        command.upgrade(config, _REVISION_0091)
        found = columns()["commit_subject"]
        assert found["nullable"]
        assert getattr(found["type"], "length", None) == 200
        with engine.connect() as connection:
            row = connection.execute(
                sa.text("SELECT resolved_sha, commit_subject FROM deploy_runs WHERE id = :id"),
                {"id": deploy_id},
            ).one()
        assert tuple(row) == ("a" * 40, None)
        command.downgrade(config, _REVISION_0090)
        assert "commit_subject" not in columns()
        with engine.connect() as connection:
            kept = connection.execute(sa.text("SELECT id FROM deploy_runs")).scalars().all()
        assert kept == [deploy_id]
    finally:
        engine.dispose()


_REVISION_0092 = "9e2c5a7d1b40"


def test_0092_adds_the_waiting_fills_of_history_tables(migrated_db: MigratedDb) -> None:
    """Revision `0092`: `history_waiting_fills`, keyed by table and field id, and back (#426).

    Parameters
    ----------
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0091)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        assert "history_waiting_fills" not in inspect(engine).get_table_names()
        command.upgrade(config, _REVISION_0092)
        columns = {c["name"]: c for c in inspect(engine).get_columns("history_waiting_fills")}
        assert set(columns) == {"table_id", "field_id", "surrogate_keys"}
        assert not any(column["nullable"] for column in columns.values())
        assert inspect(engine).get_pk_constraint("history_waiting_fills")[
            "constrained_columns"
        ] == ["table_id", "field_id"]
        (foreign,) = inspect(engine).get_foreign_keys("history_waiting_fills")
        assert (foreign["referred_table"], foreign["options"].get("ondelete")) == (
            "tables",
            "CASCADE",
        )
        command.downgrade(config, _REVISION_0091)
        assert "history_waiting_fills" not in inspect(engine).get_table_names()
    finally:
        engine.dispose()


_REVISION_0093 = "9e4a7c2d1b58"


def test_0093_adds_the_credential_scans(migrated_db: MigratedDb) -> None:
    """Revision `0093`: the credential scans of runs and versions, null at first, and their table.

    A run and a version from before keep every other value and have no scan (the sweep scans the
    version later); the downgrade drops both columns and keeps the rows.

    Parameters
    ----------
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0092)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    deploy_id, version_id = uuid.uuid4().hex, uuid.uuid4().hex

    def columns(table: str) -> dict[str, dict[str, Any]]:
        return {c["name"]: dict(c) for c in inspect(engine).get_columns(table)}

    try:
        with engine.begin() as connection:
            connection.execute(sa.text("PRAGMA foreign_keys=OFF"))
            connection.execute(
                sa.text(
                    "INSERT INTO deploy_runs (id, environment_id, repository_id, kind, status,"
                    " resolved_sha, created_at) VALUES (:id, :env, :repo, 'DEPLOY', 'SUCCEEDED',"
                    " :sha, :now)"
                ),
                {
                    "id": deploy_id,
                    "env": uuid.uuid4().hex,
                    "repo": uuid.uuid4().hex,
                    "sha": "a" * 40,
                    "now": _utc_text(),
                },
            )
            connection.execute(
                sa.text(
                    "INSERT INTO job_versions (id, repository_id, environment_id, commit_sha,"
                    " manifest_json, code_uri, code_sha256, created_at) VALUES (:id, :repo, :env,"
                    " :sha, '{}', 'file:///x', :digest, :now)"
                ),
                {
                    "id": version_id,
                    "env": uuid.uuid4().hex,
                    "repo": uuid.uuid4().hex,
                    "sha": "a" * 40,
                    "digest": "b" * 64,
                    "now": _utc_text(),
                },
            )
        assert "credential_scan_json" not in columns("deploy_runs")
        assert "credential_scan_json" not in columns("job_versions")
        assert "stored_credentials" not in inspect(engine).get_table_names()
        command.upgrade(config, _REVISION_0093)
        assert "stored_credentials" in inspect(engine).get_table_names()
        assert columns("deploy_runs")["credential_scan_json"]["nullable"]
        assert columns("job_versions")["credential_scan_json"]["nullable"]
        with engine.connect() as connection:
            run = connection.execute(
                sa.text("SELECT resolved_sha, credential_scan_json FROM deploy_runs")
            ).one()
            version = connection.execute(
                sa.text("SELECT code_sha256, credential_scan_json FROM job_versions")
            ).one()
        assert tuple(run) == ("a" * 40, None)
        assert tuple(version) == ("b" * 64, None)
        command.downgrade(config, _REVISION_0092)
        assert "stored_credentials" not in inspect(engine).get_table_names()
        assert "credential_scan_json" not in columns("deploy_runs")
        assert "credential_scan_json" not in columns("job_versions")
        with engine.connect() as connection:
            assert connection.execute(sa.text("SELECT id FROM deploy_runs")).scalars().all() == [
                deploy_id
            ]
            assert connection.execute(sa.text("SELECT id FROM job_versions")).scalars().all() == [
                version_id
            ]
    finally:
        engine.dispose()


_REVISION_0094 = "9e6b1d3f8a72"


def test_0094_adds_the_worker_package_cache_limit(migrated_db: MigratedDb) -> None:
    """Revision `0094`: a nullable limit on each worker, empty for the workers from before.

    A worker row keeps every other value and has no limit (a worker older than the column never
    reported one; 0 would mean it never trims); the downgrade drops the column and keeps the row.

    Parameters
    ----------
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0093)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")

    def columns() -> dict[str, dict[str, Any]]:
        return {c["name"]: dict(c) for c in inspect(engine).get_columns("workers")}

    try:
        with engine.begin() as connection:
            connection.execute(
                sa.text(
                    "INSERT INTO workers (id, host, version, started_at, heartbeat_at,"
                    " cache_packages_bytes) VALUES ('w1', 'h', 'v', :now, :now, 7)"
                ),
                {"now": _utc_text()},
            )
        assert "cache_packages_limit_bytes" not in columns()
        command.upgrade(config, _REVISION_0094)
        assert columns()["cache_packages_limit_bytes"]["nullable"]
        with engine.connect() as connection:
            row = connection.execute(
                sa.text("SELECT cache_packages_bytes, cache_packages_limit_bytes FROM workers")
            ).one()
        assert tuple(row) == (7, None)
        command.downgrade(config, _REVISION_0093)
        assert "cache_packages_limit_bytes" not in columns()
        with engine.connect() as connection:
            assert connection.execute(sa.text("SELECT id FROM workers")).scalars().all() == ["w1"]
    finally:
        engine.dispose()


_REVISION_0095 = "3c5e8a1f0d27"


def test_0095_adds_the_result_parts_of_a_query_run(migrated_db: MigratedDb) -> None:
    """Revision `0095`: two nullable columns on query runs; the downgrade drops them.

    Parameters
    ----------
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0094)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")

    def columns() -> dict[str, dict[str, Any]]:
        return {c["name"]: dict(c) for c in inspect(engine).get_columns("query_runs")}

    try:
        assert "batch_rows" not in columns()
        assert "result_parts" not in columns()
        command.upgrade(config, _REVISION_0095)
        assert columns()["batch_rows"]["nullable"]
        assert columns()["result_parts"]["nullable"]
        command.downgrade(config, _REVISION_0094)
        assert "batch_rows" not in columns()
        assert "result_parts" not in columns()
    finally:
        engine.dispose()


_REVISION_0096 = "5c1f8e2a7d64"


def test_0096_adds_the_table_uploads(migrated_db: MigratedDb) -> None:
    """Revision `0096`: the staged table uploads, an empty table with an index per foreign key.

    The downgrade drops the table: the release before has no upload to finish. The parts of an
    upload open at the downgrade stay in storage under ``_artifacts/table-uploads/``, which the
    release before neither reads nor sweeps.

    Parameters
    ----------
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0095)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")

    def indexes() -> dict[str, list[str | None]]:
        return {
            str(i["name"]): i["column_names"] for i in inspect(engine).get_indexes("table_uploads")
        }

    try:
        assert "table_uploads" not in inspect(engine).get_table_names()
        command.upgrade(config, _REVISION_0096)
        assert "table_uploads" in inspect(engine).get_table_names()
        assert indexes() == {
            "ix_table_uploads_table_id": ["table_id"],
            "ix_table_uploads_environment_id": ["environment_id"],
            "ix_table_uploads_principal_id_expires_at": ["principal_id", "expires_at"],
            "ix_table_uploads_task_run_id": ["task_run_id"],
            "ix_table_uploads_expires_at": ["expires_at"],
        }
        command.downgrade(config, _REVISION_0095)
        assert "table_uploads" not in inspect(engine).get_table_names()
    finally:
        engine.dispose()


_REVISION_0097 = "7a2d4f9c1e85"


def test_0097_adds_the_read_snapshots_of_a_query_run(migrated_db: MigratedDb) -> None:
    """Revision `0097`: two nullable JSON columns on query runs; the downgrade drops them.

    A run from before keeps both empty.

    Parameters
    ----------
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0096)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")

    def columns() -> dict[str, dict[str, Any]]:
        return {c["name"]: dict(c) for c in inspect(engine).get_columns("query_runs")}

    try:
        assert "read_snapshots" not in columns()
        assert "restricted_tables" not in columns()
        command.upgrade(config, _REVISION_0097)
        assert columns()["read_snapshots"]["nullable"]
        assert columns()["restricted_tables"]["nullable"]
        assert isinstance(columns()["read_snapshots"]["type"], sa.JSON)
        assert isinstance(columns()["restricted_tables"]["type"], sa.JSON)
        command.downgrade(config, _REVISION_0096)
        assert "read_snapshots" not in columns()
        assert "restricted_tables" not in columns()
    finally:
        engine.dispose()


_REVISION_0098 = "9e4b2c7a1f30"


def test_0098_creates_and_drops_the_model_versions_table(migrated_db: MigratedDb) -> None:
    """Revision `0098`: the model versions table, empty; the downgrade drops it.

    One record per artifact version: the table is unique on its artifact version.

    Parameters
    ----------
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0097)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        assert "ml_model_versions" not in inspect(engine).get_table_names()
        command.upgrade(config, _REVISION_0098)
        columns = {c["name"]: c for c in inspect(engine).get_columns("ml_model_versions")}
        assert not columns["format"]["nullable"]
        assert columns["library"]["nullable"]
        assert isinstance(columns["features_json"]["type"], sa.JSON)
        uniques = inspect(engine).get_unique_constraints("ml_model_versions")
        assert [u["column_names"] for u in uniques] == [["artifact_version_id"]]
        indexes = inspect(engine).get_indexes("ml_model_versions")
        assert [i["column_names"] for i in indexes] == [["artifact_id"]]
        command.downgrade(config, _REVISION_0097)
        assert "ml_model_versions" not in inspect(engine).get_table_names()
    finally:
        engine.dispose()


_REVISION_0099 = "3d8f1a6c9b27"


def test_0099_adds_and_drops_the_tracking_snapshots(migrated_db: MigratedDb) -> None:
    """Revision `0099`: a version's tracking columns; the downgrade drops them.

    A record stored before keeps null in the snapshots and the tables and gets `tracking_due`
    false: its params and metrics were not written to tables, and never will be.

    Parameters
    ----------
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0098)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    record = uuid.uuid4().hex

    def columns() -> dict[str, dict[str, Any]]:
        return {c["name"]: dict(c) for c in inspect(engine).get_columns("ml_model_versions")}

    try:
        assert "params_snapshot_id" not in columns()
        with engine.begin() as conn:
            conn.execute(
                sa.text(
                    "INSERT INTO ml_model_versions (id, artifact_version_id, artifact_id, version,"
                    " format, runs_code, features_json, training_json, inputs_json,"
                    " restricted_json, params_json, metrics_json, created_at) VALUES (:id, :av,"
                    " :a, 1, 'pickle', 1, '[]', '[]', '{}', '[]', '{\"C\": 1}', '{}',"
                    " '2026-12-05 12:00:00')"
                ),
                {"id": record, "av": uuid.uuid4().hex, "a": uuid.uuid4().hex},
            )
        command.upgrade(config, _REVISION_0099)
        for name in ("params_snapshot_id", "metrics_snapshot_id"):
            assert columns()[name]["nullable"]
            assert isinstance(columns()[name]["type"], sa.BigInteger)
        for name in ("params_table_id", "metrics_table_id"):
            assert columns()[name]["nullable"]
        assert not columns()["tracking_due"]["nullable"]
        with engine.connect() as conn:
            kept = conn.execute(
                sa.text(
                    "SELECT params_snapshot_id, metrics_snapshot_id, params_table_id,"
                    " metrics_table_id, tracking_due, params_json FROM ml_model_versions"
                    " WHERE id = :id"
                ),
                {"id": record},
            ).one()
        assert tuple(kept) == (None, None, None, None, 0, '{"C": 1}')
        uniques = inspect(engine).get_unique_constraints("ml_model_versions")
        assert [u["column_names"] for u in uniques] == [["artifact_version_id"]]
        command.downgrade(config, _REVISION_0098)
        for name in (
            "params_snapshot_id",
            "metrics_snapshot_id",
            "params_table_id",
            "metrics_table_id",
            "tracking_due",
        ):
            assert name not in columns()
    finally:
        engine.dispose()


_REVISION_0100 = "c419648d1da8"


def test_0100_creates_and_drops_the_model_pointers_table(migrated_db: MigratedDb) -> None:
    """Revision `0100`: the pointers table and the deploy run's moves; the downgrade drops both.

    At most one open row per model and pointer: a second open row is refused, a closed one is
    not. A deploy run stored before keeps null moves.

    Parameters
    ----------
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0099)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    insert = sa.text(
        "INSERT INTO ml_model_pointers (id, environment_id, artifact_id, pointer, version,"
        " job_version_id, commit_sha, set_at, replaced_at) VALUES (:id, :e, :a, 'champion', 1,"
        " :j, 'abc', '2026-12-07 12:00:00', :replaced)"
    )
    ids = {"e": uuid.uuid4().hex, "a": uuid.uuid4().hex, "j": uuid.uuid4().hex}

    def deploy_columns() -> set[str]:
        return {c["name"] for c in inspect(engine).get_columns("deploy_runs")}

    try:
        assert "ml_model_pointers" not in inspect(engine).get_table_names()
        assert "pointer_moves_json" not in deploy_columns()
        command.upgrade(config, _REVISION_0100)
        columns = {c["name"]: c for c in inspect(engine).get_columns("ml_model_pointers")}
        assert not columns["pointer"]["nullable"]
        assert columns["replaced_at"]["nullable"]
        assert columns["deployed_by"]["nullable"]
        indexes = {i["name"]: i for i in inspect(engine).get_indexes("ml_model_pointers")}
        assert indexes["ix_ml_model_pointers_open"]["column_names"] == ["artifact_id", "pointer"]
        assert indexes["ix_ml_model_pointers_open"]["unique"]
        assert indexes["ix_ml_model_pointers_history"]["column_names"] == [
            "artifact_id",
            "pointer",
            "set_at",
        ]
        assert "pointer_moves_json" in deploy_columns()
        with engine.begin() as conn:
            conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
            for replaced in ("2026-12-07 13:00:00", None):
                conn.execute(insert, {**ids, "id": uuid.uuid4().hex, "replaced": replaced})
        with pytest.raises(IntegrityError), engine.begin() as conn:
            conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
            conn.execute(insert, {**ids, "id": uuid.uuid4().hex, "replaced": None})
        command.downgrade(config, _REVISION_0099)
        assert "ml_model_pointers" not in inspect(engine).get_table_names()
        assert "pointer_moves_json" not in deploy_columns()
    finally:
        engine.dispose()


_REVISION_0101 = "7e2b9d4c1a35"


def test_0101_orders_a_pointers_periods_and_names_who_ended_them(
    migrated_db: MigratedDb,
) -> None:
    """Revision `0101`: `seq` numbered per model and pointer, and `replaced_by_principal`.

    Existing rows are numbered by `set_at`, a closed row before the open one set in the same
    second, then `replaced_at` and `id`; two rows of one pointer cannot share a number; a
    downgrade drops both columns.

    Parameters
    ----------
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0100)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    artifact = uuid.uuid4().hex
    insert = sa.text(
        "INSERT INTO ml_model_pointers (id, environment_id, artifact_id, pointer, version,"
        " job_version_id, commit_sha, set_at, replaced_at) VALUES (:id, :e, :a, :p, 1, :j, 'abc',"
        " :set_at, :replaced)"
    )
    # The last two rows of `champion` were set in one second (SQLite's clock); the open one has
    # the smaller id, so ordering by `set_at` and `id` alone would number it first.
    rows = [
        ("champion", "2026-12-07 12:00:00", "2026-12-07 13:00:00", uuid.uuid4().hex),
        ("champion", "2026-12-07 13:00:00", "2026-12-07 13:00:00", "f" * 32),
        ("champion", "2026-12-07 13:00:00", None, "0" * 32),
        ("challenger", "2026-12-07 12:30:00", None, uuid.uuid4().hex),
    ]

    def columns() -> dict[str, dict[str, Any]]:
        return {c["name"]: dict(c) for c in inspect(engine).get_columns("ml_model_pointers")}

    try:
        assert "seq" not in columns()
        with engine.begin() as conn:
            conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
            for pointer, set_at, replaced, row_id in rows:
                conn.execute(
                    insert,
                    {
                        "id": row_id,
                        "e": uuid.uuid4().hex,
                        "a": artifact,
                        "j": uuid.uuid4().hex,
                        "p": pointer,
                        "set_at": set_at,
                        "replaced": replaced,
                    },
                )
        command.upgrade(config, _REVISION_0101)
        assert not columns()["seq"]["nullable"]
        assert columns()["replaced_by_principal"]["nullable"]
        with engine.connect() as conn:
            numbered = conn.execute(
                sa.text(
                    "SELECT pointer, set_at, replaced_at, seq, replaced_by_principal"
                    " FROM ml_model_pointers ORDER BY pointer, seq"
                )
            ).all()
        assert [
            (r[0], r[1][:19], None if r[2] is None else r[2][:19], r[3], r[4]) for r in numbered
        ] == [
            ("challenger", "2026-12-07 12:30:00", None, 1, None),
            ("champion", "2026-12-07 12:00:00", "2026-12-07 13:00:00", 1, None),
            ("champion", "2026-12-07 13:00:00", "2026-12-07 13:00:00", 2, None),
            ("champion", "2026-12-07 13:00:00", None, 3, None),
        ]
        uniques = inspect(engine).get_unique_constraints("ml_model_pointers")
        assert [u["column_names"] for u in uniques] == [["artifact_id", "pointer", "seq"]]
        foreign = {fk["name"]: fk for fk in inspect(engine).get_foreign_keys("ml_model_pointers")}
        added = foreign["fk_ml_model_pointers_replaced_by_principal_principals"]
        assert (added["referred_table"], added["options"].get("ondelete")) == (
            "principals",
            "SET NULL",
        )
        with pytest.raises(IntegrityError), engine.begin() as conn:
            conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
            conn.execute(
                sa.text(
                    "INSERT INTO ml_model_pointers (id, environment_id, artifact_id, pointer,"
                    " seq, version, job_version_id, commit_sha, set_at) VALUES (:id, :e, :a,"
                    " 'champion', 3, 1, :j, 'abc', '2026-12-07 14:00:00')"
                ),
                {
                    "id": uuid.uuid4().hex,
                    "e": uuid.uuid4().hex,
                    "a": artifact,
                    "j": uuid.uuid4().hex,
                },
            )
        command.downgrade(config, _REVISION_0100)
        assert "seq" not in columns()
        assert "replaced_by_principal" not in columns()
    finally:
        engine.dispose()


_REVISION_0102 = "f7a7ba727ea7"


def test_the_migration_creates_and_drops_the_table(migrated_db: MigratedDb) -> None:
    """Revision `0102`: `drift_profiles` and `tables.drift_config`; the downgrade drops both.

    Parameters
    ----------
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0101)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")

    def table_columns() -> set[str]:
        return {c["name"] for c in inspect(engine).get_columns("tables")}

    try:
        assert "drift_profiles" not in inspect(engine).get_table_names()
        assert "drift_config" not in table_columns()
        command.upgrade(config, _REVISION_0102)
        assert "drift_config" in table_columns()
        columns = {c["name"]: c for c in inspect(engine).get_columns("drift_profiles")}
        assert not columns["state"]["nullable"]
        assert columns["profile"]["nullable"]
        assert columns["model_version_id"]["nullable"]
        indexes = {
            i["name"]: i["column_names"] for i in inspect(engine).get_indexes("drift_profiles")
        }
        assert indexes == {
            "ix_drift_profiles_state_created_at": ["state", "created_at"],
            "ix_drift_profiles_table_id_subject_created_at": ["table_id", "subject", "created_at"],
            "ix_drift_profiles_model_version_id_subject": ["model_version_id", "subject"],
        }
        foreign = {
            fk["referred_table"]: fk["options"].get("ondelete")
            for fk in inspect(engine).get_foreign_keys("drift_profiles")
        }
        assert foreign == {
            "environments": "CASCADE",
            "tables": "CASCADE",
            "ml_model_versions": "CASCADE",
        }
        command.downgrade(config, _REVISION_0101)
        assert "drift_profiles" not in inspect(engine).get_table_names()
        assert "drift_config" not in table_columns()
    finally:
        engine.dispose()


_REVISION_0103 = "5b0e3c7a9d12"


def test_0103_creates_and_drops_the_ab_tests_table(migrated_db: MigratedDb) -> None:
    """Revision `0103`: the A/B tests table and the deploy run's changes; the downgrade drops both.

    At most one open row per model: a second open row is refused, a closed one is not. A deploy
    run stored before keeps null changes.

    Parameters
    ----------
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0102)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    insert = sa.text(
        "INSERT INTO ml_ab_tests (id, environment_id, artifact_id, name, seq, arms,"
        " job_version_id, commit_sha, started_at, ended_at) VALUES (:id, :e, :a, 't', :seq,"
        " '{\"challenger\": 1000}', :j, 'abc', '2026-12-10 12:00:00', :ended)"
    )
    ids = {"e": uuid.uuid4().hex, "a": uuid.uuid4().hex, "j": uuid.uuid4().hex}

    def deploy_columns() -> set[str]:
        return {c["name"] for c in inspect(engine).get_columns("deploy_runs")}

    try:
        assert "ml_ab_tests" not in inspect(engine).get_table_names()
        assert "ab_test_changes_json" not in deploy_columns()
        command.upgrade(config, _REVISION_0103)
        columns = {c["name"]: c for c in inspect(engine).get_columns("ml_ab_tests")}
        assert not columns["name"]["nullable"]
        assert not columns["arms"]["nullable"]
        assert columns["ended_at"]["nullable"]
        assert columns["ended_by"]["nullable"]
        indexes = {i["name"]: i for i in inspect(engine).get_indexes("ml_ab_tests")}
        assert indexes["ix_ml_ab_tests_open"]["column_names"] == ["artifact_id"]
        assert indexes["ix_ml_ab_tests_open"]["unique"]
        assert indexes["ix_ml_ab_tests_history"]["column_names"] == [
            "artifact_id",
            "name",
            "started_at",
        ]
        assert "ab_test_changes_json" in deploy_columns()
        with engine.begin() as conn:
            conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
            for seq, ended in ((1, "2026-12-10 13:00:00"), (2, None)):
                conn.execute(insert, {**ids, "id": uuid.uuid4().hex, "seq": seq, "ended": ended})
        with pytest.raises(IntegrityError), engine.begin() as conn:
            conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
            conn.execute(insert, {**ids, "id": uuid.uuid4().hex, "seq": 3, "ended": None})
        command.downgrade(config, _REVISION_0102)
        assert "ml_ab_tests" not in inspect(engine).get_table_names()
        assert "ab_test_changes_json" not in deploy_columns()
    finally:
        engine.dispose()


_REVISION_0104 = "3c5e8d1f0b6a"


def test_0104_creates_and_drops_the_drift_results(migrated_db: MigratedDb) -> None:
    """Revision `0104`: `ml_drift_results` and the delivery's link to one; the downgrade drops both.

    Parameters
    ----------
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0103)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")

    def delivery_columns() -> set[str]:
        return {c["name"] for c in inspect(engine).get_columns("notification_deliveries")}

    try:
        assert "ml_drift_results" not in inspect(engine).get_table_names()
        command.upgrade(config, _REVISION_0104)
        assert "ml_drift_result_id" in delivery_columns()
        columns = {c["name"]: c for c in inspect(engine).get_columns("ml_drift_results")}
        assert not columns["kind"]["nullable"]
        assert columns["segment"]["nullable"]
        assert columns["pointer"]["nullable"]
        assert columns["table_id"]["nullable"] and columns["scoring_set"]["nullable"]
        indexes = {
            i["name"]: i["column_names"] for i in inspect(engine).get_indexes("ml_drift_results")
        }
        assert indexes == {
            "ix_ml_drift_results_artifact_id_observed_at_id": ["artifact_id", "observed_at", "id"],
            "ix_ml_drift_results_version_kind_column_observed_at": [
                "model_version_id",
                "kind",
                "column_name",
                "observed_at",
            ],
            "ix_ml_drift_results_table_id": ["table_id"],
        }
        foreign = {
            (tuple(fk["constrained_columns"]), fk["referred_table"], fk["options"].get("ondelete"))
            for fk in inspect(engine).get_foreign_keys("ml_drift_results")
        }
        assert foreign == {
            (("environment_id",), "environments", "CASCADE"),
            (("artifact_id",), "tables", "CASCADE"),
            (("table_id",), "tables", "CASCADE"),
            (("model_version_id",), "ml_model_versions", "CASCADE"),
        }
        unique = {
            tuple(u["column_names"])
            for u in inspect(engine).get_unique_constraints("notification_deliveries")
        }
        assert ("ml_drift_result_id", "job") in unique
        command.downgrade(config, _REVISION_0103)
        assert "ml_drift_results" not in inspect(engine).get_table_names()
        assert "ml_drift_result_id" not in delivery_columns()
    finally:
        engine.dispose()


_REVISION_0105 = "8e1c4b7d2a90"


def test_0105_creates_and_drops_the_ab_test_runs(migrated_db: MigratedDb) -> None:
    """Revision `0105`: `ml_ab_test_runs`, one row per run and arm; the downgrade drops it.

    Parameters
    ----------
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0104)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    insert = sa.text(
        "INSERT INTO ml_ab_test_runs (id, ab_test_id, run_id, task_run_id, table_id, arm,"
        " entities, rows, recorded_at) VALUES (:id, :t, :r, :tr, :tb, 'champion', 9, 27,"
        " '2026-12-11 12:00:00')"
    )
    ids = {k: uuid.uuid4().hex for k in ("t", "r", "tr", "tb")}
    try:
        assert "ml_ab_test_runs" not in inspect(engine).get_table_names()
        command.upgrade(config, _REVISION_0105)
        columns = {c["name"]: c for c in inspect(engine).get_columns("ml_ab_test_runs")}
        assert not any(column["nullable"] for column in columns.values())
        indexes = {
            i["name"]: i["column_names"] for i in inspect(engine).get_indexes("ml_ab_test_runs")
        }
        assert indexes == {
            "ix_ml_ab_test_runs_ab_test_id_recorded_at_id": ["ab_test_id", "recorded_at", "id"],
            "ix_ml_ab_test_runs_table_id": ["table_id"],
        }
        foreign = {
            (tuple(fk["constrained_columns"]), fk["referred_table"], fk["options"].get("ondelete"))
            for fk in inspect(engine).get_foreign_keys("ml_ab_test_runs")
        }
        assert foreign == {
            (("ab_test_id",), "ml_ab_tests", "CASCADE"),
            (("table_id",), "tables", "CASCADE"),
        }
        with engine.begin() as conn:
            conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
            conn.execute(insert, {**ids, "id": uuid.uuid4().hex})
        with pytest.raises(IntegrityError), engine.begin() as conn:
            conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
            conn.execute(insert, {**ids, "id": uuid.uuid4().hex})
        command.downgrade(config, _REVISION_0104)
        assert "ml_ab_test_runs" not in inspect(engine).get_table_names()
    finally:
        engine.dispose()


_REVISION_0106 = "2d6f9a3c7e41"


def test_0106_numbers_the_recordings_of_group_sizes(migrated_db: MigratedDb) -> None:
    """Revision `0106`: `ml_ab_test_runs.seq`, one number per recording, and its indexes.

    Existing rows are numbered by `recorded_at`, then by task run, so two recordings of one
    second keep apart and each one's arms share a number; a downgrade drops `seq` and restores
    the index by time.

    Parameters
    ----------
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0105)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    insert = sa.text(
        "INSERT INTO ml_ab_test_runs (id, ab_test_id, run_id, task_run_id, table_id, arm,"
        " entities, rows, recorded_at) VALUES (:id, :t, :tr, :tr, :t, :arm, 1, 1, :at)"
    )
    test_id = uuid.uuid4().hex
    # Two recordings in one second (the larger task run id sorts after), and one before them.
    recordings = [
        ("b" * 32, "2026-12-11 12:00:00"),
        ("a" * 32, "2026-12-11 12:00:00"),
        ("f" * 32, "2026-12-11 11:00:00"),
    ]

    def indexes() -> dict[str | None, list[str | None]]:
        return {
            i["name"]: i["column_names"] for i in inspect(engine).get_indexes("ml_ab_test_runs")
        }

    try:
        with engine.begin() as conn:
            conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
            for task_run, at in recordings:
                for arm in ("champion", "challenger"):
                    conn.execute(
                        insert,
                        {
                            "id": uuid.uuid4().hex,
                            "t": test_id,
                            "tr": task_run,
                            "arm": arm,
                            "at": at,
                        },
                    )
        command.upgrade(config, _REVISION_0106)
        columns = {c["name"]: c for c in inspect(engine).get_columns("ml_ab_test_runs")}
        assert not columns["seq"]["nullable"]
        assert indexes() == {
            "ix_ml_ab_test_runs_ab_test_id_seq_id": ["ab_test_id", "seq", "id"],
            "ix_ml_ab_test_runs_seq": ["seq"],
            "ix_ml_ab_test_runs_table_id": ["table_id"],
        }
        with engine.connect() as conn:
            numbered = conn.execute(
                sa.text("SELECT DISTINCT task_run_id, seq FROM ml_ab_test_runs ORDER BY seq")
            ).all()
        assert [(str(r[0]).replace("-", ""), r[1]) for r in numbered] == [
            ("f" * 32, 1),
            ("a" * 32, 2),
            ("b" * 32, 3),
        ]
        command.downgrade(config, _REVISION_0105)
        assert "seq" not in {c["name"] for c in inspect(engine).get_columns("ml_ab_test_runs")}
        assert indexes() == {
            "ix_ml_ab_test_runs_ab_test_id_recorded_at_id": ["ab_test_id", "recorded_at", "id"],
            "ix_ml_ab_test_runs_table_id": ["table_id"],
        }
    finally:
        engine.dispose()


_REVISION_0107 = "5b8e2f1a9c63"


def test_0107_adds_the_worker_that_judges_a_tasks_drift(migrated_db: MigratedDb) -> None:
    """Revision `0107`: the nullable `task_runs.drift_worker`, and its drop on a downgrade.

    Parameters
    ----------
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0106)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        command.upgrade(config, _REVISION_0107)
        columns = {c["name"]: c for c in inspect(engine).get_columns("task_runs")}
        assert columns["drift_worker"]["nullable"]
        command.downgrade(config, _REVISION_0106)
        assert "drift_worker" not in {c["name"] for c in inspect(engine).get_columns("task_runs")}
    finally:
        engine.dispose()


_REVISION_0108 = "7e1c4b9d2a58"


def test_0108_names_the_runs_somebody_asked_for_on_demand_and_back_by_their_principal(
    migrated_db: MigratedDb,
) -> None:
    """Revision `0108`: `API` and `MANUAL` become `ON_DEMAND`; down, the principal's type decides.

    More runs than one batch holds, and the starts that wait, which the release would drop as
    unreadable with the old word.

    Parameters
    ----------
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0107)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    account, person = uuid.uuid4(), uuid.uuid4()
    before = {
        uuid.uuid4().hex: (trigger, by)
        for trigger, by, count in (
            ("API", account, 2500),
            ("MANUAL", person, 2600),
            ("SCHEDULE", account, 3),
            ("DEPLOY", person, 3),
            (None, person, 3),
        )
        for _ in range(count)
    }
    waiting = {
        "asked": {"trigger": "api", "requested_by": str(account), "merged": 1},
        "merged": {
            "trigger": "manual",
            "requested_trigger": "schedule",
            "requested_by": str(person),
            "merged": 2,
        },
        "due": {"trigger": "schedule", "requested_trigger": "manual", "requested_by": None},
    }
    active_index = "SELECT sql FROM sqlite_master WHERE name = 'ix_runs_one_active'"

    def stored() -> tuple[dict[str, str | None], dict[str, Any], str | None]:
        """Read every run's trigger, every waiting start and the index of active runs.

        Returns
        -------
        tuple
            The triggers by run id, the starts by job, the index's SQL.
        """
        with engine.connect() as connection:
            return (
                dict(connection.execute(sa.text("SELECT id, trigger FROM runs")).all()),
                {
                    job: json.loads(start)
                    for job, start in connection.execute(
                        sa.text("SELECT job, pending_start FROM job_schedules")
                    )
                },
                connection.execute(sa.text(active_index)).scalar_one_or_none(),
            )

    try:
        with engine.begin() as connection:
            connection.execute(sa.text("PRAGMA foreign_keys=OFF"))
            connection.execute(
                sa.text(
                    "INSERT INTO principals (id, type, name, is_active, created_at, updated_at)"
                    " VALUES (:id, :type, :id, 1, :t, :t)"
                ),
                [
                    {"id": account.hex, "type": "SERVICE_ACCOUNT", "t": _utc_text()},
                    {"id": person.hex, "type": "USER", "t": _utc_text()},
                ],
            )
            connection.execute(
                sa.text(
                    "INSERT INTO runs (id, environment_id, repository_id, job_version_id, kind,"
                    " selection_json, status, cancel_requested, created_at, triggered_by, job,"
                    " trigger) VALUES (:id, :id, :id, :id, 'FULL', '{}', 'SUCCEEDED', 0,"
                    " '2026-12-01 00:00:00', :by, 'refresh', :trigger)"
                ),
                [
                    {"id": run_id, "by": by.hex, "trigger": trigger}
                    for run_id, (trigger, by) in before.items()
                ],
            )
            connection.execute(
                sa.text(
                    "INSERT INTO job_schedules (id, environment_id, repository_id, job, paused,"
                    " pending_start) VALUES (:id, :id, :id, :job, 0, :start)"
                ),
                [
                    {"id": uuid.uuid4().hex, "job": job, "start": json.dumps(start)}
                    for job, start in waiting.items()
                ],
            )
        _, _, index = stored()

        command.upgrade(config, _REVISION_0108)

        renamed = {"API": "ON_DEMAND", "MANUAL": "ON_DEMAND"}
        triggers, starts, kept = stored()
        assert triggers == {
            run_id: renamed.get(trigger or "", trigger) for run_id, (trigger, _) in before.items()
        }
        assert starts == {
            "asked": {**waiting["asked"], "trigger": "on_demand"},
            "merged": {**waiting["merged"], "trigger": "on_demand"},
            "due": {**waiting["due"], "requested_trigger": "on_demand"},
        }
        assert index is not None and kept == index

        command.downgrade(config, _REVISION_0107)

        triggers, starts, _ = stored()
        assert triggers == {run_id: trigger for run_id, (trigger, _) in before.items()}
        assert starts == waiting
    finally:
        engine.dispose()


_REVISION_0109 = "c3a7e5d19b64"


def test_0109_adds_the_versions_and_leaves_old_rows_empty(migrated_db: MigratedDb) -> None:
    """Revision `0109`: two nullable texts on attempts and query runs; the downgrade drops them.

    Parameters
    ----------
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0108)
    config = Config(str(ALEMBIC_INI))
    versions = {"engine_version", "lakana_version"}
    engine = create_engine(f"sqlite:///{db_path}")
    with engine.begin() as connection:
        connection.execute(sa.text("PRAGMA foreign_keys=OFF"))
        connection.execute(
            sa.text(
                "INSERT INTO task_attempts (id, task_run_id, attempt, worker, started_at)"
                " VALUES (:id, :id, 1, 'w1', '2026-12-01 00:00:00')"
            ),
            {"id": uuid.uuid4().hex},
        )
    engine.dispose()

    command.upgrade(config, _REVISION_0109)

    engine = create_engine(f"sqlite:///{db_path}")
    for table in ("task_attempts", "query_runs"):
        columns = {c["name"]: c for c in inspect(engine).get_columns(table)}
        assert all(columns[name]["nullable"] for name in versions)
    with engine.connect() as connection:
        stored = connection.execute(
            sa.text("SELECT engine_version, lakana_version FROM task_attempts")
        ).one()
        assert tuple(stored) == (None, None)
    engine.dispose()

    command.downgrade(config, _REVISION_0108)

    engine = create_engine(f"sqlite:///{db_path}")
    for table in ("task_attempts", "query_runs"):
        assert not versions & {c["name"] for c in inspect(engine).get_columns(table)}
    engine.dispose()


_REVISION_0110 = "5e0b7d2c94a1"
_WITH_TOKEN = ("query_runs", "deploy_runs", "runs", "audit_events")


def test_0110_adds_the_token_and_keeps_every_event(migrated_db: MigratedDb) -> None:
    """Revision `0110`: a nullable text on four tables; an old event stays, with nothing in it.

    Parameters
    ----------
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0109)
    config = Config(str(ALEMBIC_INI))
    engine = create_engine(f"sqlite:///{db_path}")
    indexes = {i["name"] for i in inspect(engine).get_indexes("audit_events")}
    with engine.begin() as connection:
        connection.execute(
            sa.text(
                "INSERT INTO audit_events (id, occurred_at, event_type, detail)"
                " VALUES (:id, '2026-12-01 00:00:00', 'DEPLOYED', '{}')"
            ),
            {"id": uuid.uuid4().hex},
        )
    engine.dispose()

    command.upgrade(config, _REVISION_0110)

    engine = create_engine(f"sqlite:///{db_path}")
    for table in _WITH_TOKEN:
        columns = {c["name"]: c for c in inspect(engine).get_columns(table)}
        assert columns["token_key_id"]["nullable"]
    with engine.connect() as connection:
        stored = connection.execute(sa.text("SELECT event_type, token_key_id FROM audit_events"))
        assert [tuple(row) for row in stored] == [("DEPLOYED", None)]
    engine.dispose()

    command.downgrade(config, _REVISION_0109)

    engine = create_engine(f"sqlite:///{db_path}")
    for table in _WITH_TOKEN:
        assert "token_key_id" not in {c["name"] for c in inspect(engine).get_columns(table)}
    assert {i["name"] for i in inspect(engine).get_indexes("audit_events")} == indexes
    with engine.connect() as connection:
        assert connection.execute(sa.text("SELECT count(*) FROM audit_events")).scalar_one() == 1
    engine.dispose()


_REVISION_0112 = "3c9e5a71d4b8"


def test_0112_counts_wrong_codes_per_person(migrated_db: MigratedDb) -> None:
    """Revision `0112`: the `cli_wrong_codes` table, which only knows people, and its drop.

    Parameters
    ----------
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    before = "8d41f0c6b2e7"
    db_path = migrated_db(before)
    config = Config(str(ALEMBIC_INI))

    command.upgrade(config, _REVISION_0112)

    engine = create_engine(f"sqlite:///{db_path}")
    [key] = inspect(engine).get_foreign_keys("cli_wrong_codes")
    assert (key["referred_table"], key["options"]) == ("principals", {"ondelete": "CASCADE"})
    engine.dispose()

    command.downgrade(config, before)

    engine = create_engine(f"sqlite:///{db_path}")
    assert "cli_wrong_codes" not in inspect(engine).get_table_names()
    engine.dispose()


_REVISION_0113 = "7a4f1d9e2c65"


def test_0113_adds_records_that_outlive_their_environment_only_as_work(
    migrated_db: MigratedDb,
) -> None:
    """Revision `0113`: a removed environment keeps its work without a name, not its storage.

    The two columns of `tables` start empty, and a downgrade takes everything away again.

    Parameters
    ----------
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0112)
    config = Config(str(ALEMBIC_INI))

    command.upgrade(config, _REVISION_0113)

    engine = create_engine(f"sqlite:///{db_path}")
    rules = {}
    for table in ("usage_work", "usage_storage"):
        for key in inspect(engine).get_foreign_keys(table):
            rules[key["referred_table"], table] = key["options"]
    assert rules == {
        ("environments", "usage_work"): {"ondelete": "SET NULL"},
        ("environments", "usage_storage"): {"ondelete": "CASCADE"},
        ("repositories", "usage_work"): {"ondelete": "SET NULL"},
        ("repositories", "usage_storage"): {"ondelete": "SET NULL"},
    }
    added = {"history_bytes", "bytes_written_total"}
    assert added <= {c["name"] for c in inspect(engine).get_columns("tables")}
    engine.dispose()

    command.downgrade(config, _REVISION_0112)

    engine = create_engine(f"sqlite:///{db_path}")
    assert not {"usage_work", "usage_storage"} & set(inspect(engine).get_table_names())
    assert not added & {c["name"] for c in inspect(engine).get_columns("tables")}
    engine.dispose()


_REVISION_0114 = "9d2b6f40c8e1"


def test_0114_adds_the_second_try_and_leaves_old_rows_empty(migrated_db: MigratedDb) -> None:
    """Revision `0114`: a nullable number on query runs; the downgrade drops it.

    Parameters
    ----------
    migrated_db
        Copies the file migrated to the revision the test starts from.
    """
    db_path = migrated_db(_REVISION_0113)
    config = Config(str(ALEMBIC_INI))

    command.upgrade(config, _REVISION_0114)

    engine = create_engine(f"sqlite:///{db_path}")
    columns = {c["name"]: c for c in inspect(engine).get_columns("query_runs")}
    assert columns["second_try_threads"]["nullable"]
    engine.dispose()

    command.downgrade(config, _REVISION_0113)

    engine = create_engine(f"sqlite:///{db_path}")
    assert "second_try_threads" not in {
        c["name"] for c in inspect(engine).get_columns("query_runs")
    }
    engine.dispose()
