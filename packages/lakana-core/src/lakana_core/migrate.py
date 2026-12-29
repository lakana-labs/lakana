"""Apply the metadata database migrations without an alembic.ini file.

`alembic.ini` lives outside `src/` and isn't shipped in the wheel, so
installed deployments (`lakana-server migrate`, local mode) build the Alembic
configuration here, from the migrations directory inside `lakana_core`.
"""

from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Connection

from lakana_core.config import DatabaseConfig
from lakana_core.db import create_engine
from lakana_core.one_server import MIGRATION_LOCK_KEY, one_at_a_time
from lakana_core.upgrade_check import (
    OLD_REVISION,
    SchemaAge,
    UpgradeStoppedError,
    find_old_forms,
    read_only,
    stop_message,
)

_MIGRATIONS = Path(__file__).resolve().parent / "migrations"


def alembic_config(url: str) -> Config:
    """Build an Alembic config for the packaged migrations and `url`.

    Parameters
    ----------
    url
        SQLAlchemy URL of the metadata database.

    Returns
    -------
    Config
        A config whose `script_location` is `lakana_core/migrations` and whose
        `sqlalchemy.url` is `url`.

    Notes
    -----
    `Config.set_main_option` stores the value in a `ConfigParser`, which
    treats `%` as the start of an interpolation sequence and raises
    `ValueError: invalid interpolation syntax` on any other use of it — a
    URL-encoded character in a password (`%40` for `@`) or a data directory
    path containing `%` would otherwise crash this function outright. `%`
    is escaped as `%%` here for both options before storing them;
    `ConfigParser` un-escapes it back to a literal `%` on read, so
    `get_main_option` returns the exact, unescaped value.
    """
    config = Config()
    config.set_main_option("script_location", str(_MIGRATIONS).replace("%", "%%"))
    config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    return config


def schema_age(revision: str | None) -> SchemaAge:
    """Say which release's schema a database has.

    Parameters
    ----------
    revision
        The database's migration; `None` for a database without one.

    Returns
    -------
    SchemaAge
        The age. A migration this release does not know is a later release's.
    """
    if revision == OLD_REVISION:
        return SchemaAge.PREVIOUS
    script = ScriptDirectory(str(_MIGRATIONS))
    older = {entry.revision for entry in script.iterate_revisions(OLD_REVISION, "base")}
    return SchemaAge.OLDER if revision is None or revision in older else SchemaAge.LATER


def current_revision(connection: Connection) -> str | None:
    """Read which migration a database is at.

    Parameters
    ----------
    connection
        The database.

    Returns
    -------
    str or None
        The migration; `None` for a new database.
    """
    return MigrationContext.configure(connection).get_current_revision()


def _stop_for_old_forms(url: str) -> None:
    """Stop an upgrade while the database holds what this release no longer reads.

    A new database and one that is already at this release's schema are not looked at.

    Parameters
    ----------
    url
        SQLAlchemy URL of the metadata database.

    Raises
    ------
    UpgradeStoppedError
        With every kind of old form found and the steps that fix them
        (`lakana_core.upgrade_check`).
    """
    engine = read_only(url)
    try:
        with engine.connect() as connection:
            current = current_revision(connection)
            head = ScriptDirectory.from_config(alembic_config(url)).get_current_head()
            if current is None or current == head:
                return
            age = schema_age(current)
            message = stop_message(find_old_forms(connection, age), age)
    finally:
        engine.dispose()
    if message is not None:
        raise UpgradeStoppedError(message)


def upgrade(url: str, revision: str = "head") -> None:
    """Upgrade the database at `url` to `revision`.

    An upgrade to the head first looks for what this release no longer reads, and stops before
    its first change while there is any. On PostgreSQL one process upgrades at a time: another
    waits, and then finds nothing to do.

    Parameters
    ----------
    url
        SQLAlchemy URL of the metadata database.
    revision
        Target revision; `"head"` by default.

    Raises
    ------
    UpgradeStoppedError
        If the database holds old forms; it is unchanged.
    """
    engine = create_engine(DatabaseConfig(url=url))
    try:
        with one_at_a_time(engine, MIGRATION_LOCK_KEY, "migrating the database"):
            if revision == "head":
                _stop_for_old_forms(url)
            command.upgrade(alembic_config(url), revision)
    finally:
        engine.dispose()


def downgrade(url: str, revision: str) -> None:
    """Downgrade the database at `url` to `revision`.

    Parameters
    ----------
    url
        SQLAlchemy URL of the metadata database.
    revision
        Target revision, e.g. `"-1"` or a revision id.
    """
    command.downgrade(alembic_config(url), revision)
