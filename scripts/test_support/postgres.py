"""One Postgres server per test process, one empty database per use.

Starting a Postgres container costs about two seconds; a database on a running server costs a few
milliseconds and keeps the tests apart just as well (a database has its own tables, sequences and
advisory locks; only roles and settings are shared, and no test creates or changes them). Every
integration module in all four packages therefore asks this module for a database instead of
starting a container of its own: the first ask in a process (the whole run, or one `pytest -n`
worker) starts the server, later asks reuse it, and `pytest_unconfigure` stops it. CI's shards
(`LAKANA_TEST_SHARD`) keep whole files together and each shard is its own process, so a shard
starts one server and no more.

A test that needs the schema asks for it: `shared_postgres(schema="orm")` gives a database that
already holds every table of `Base.metadata`, `shared_postgres(schema="migrated")` one at the
head of the Alembic migrations, `shared_postgres(schema=<revision id>)` one upgraded to that
revision. All are copied (`CREATE DATABASE ... TEMPLATE`) from a template
database that the process builds once per server, a few tens of milliseconds a copy instead of
seconds of DDL or of 100 migrations a test or module.

Use the context manager where a module used to write `with PostgresContainer(...) as pg:`::

    with shared_postgres() as pg:
        url = pg.get_connection_url()

The database is new (empty unless a schema was asked for), and dropped afterwards
(`WITH (FORCE)`, so a connection a test left open does not block the drop). The image is
`postgres:16-alpine`, the one most modules used;
`glibc=True` gives the Debian `postgres:16` for the tests whose subject is glibc's collation.
"""

from __future__ import annotations

import threading
import uuid
from collections.abc import Generator
from contextlib import contextmanager, suppress

import sqlalchemy
from testcontainers.postgres import PostgresContainer

IMAGE = "postgres:16-alpine"
GLIBC_IMAGE = "postgres:16"

_LOCK = threading.Lock()
_SERVERS: dict[str, PostgresContainer] = {}
_TEMPLATES: set[tuple[str, str]] = set()
"""The (image, schema) pairs whose template database exists on this process's servers."""


def _server(image: str) -> PostgresContainer:
    """Give the process's server of an image, starting it on the first call.

    Parameters
    ----------
    image
        The Docker image.

    Returns
    -------
    PostgresContainer
        The running server.
    """
    with _LOCK:
        if image not in _SERVERS:
            server = PostgresContainer(image, driver="pg8000")
            server.start()
            _SERVERS[image] = server
        return _SERVERS[image]


def stop_shared_postgres() -> None:
    """Stop the process's servers, if any were started."""
    with _LOCK:
        _TEMPLATES.clear()
        while _SERVERS:
            _SERVERS.popitem()[1].stop()


def _template(server: PostgresContainer, image: str, schema: str) -> str:
    """Give the name of a template database holding a schema, building it on the first call.

    A revision's template is built from the nearest older revision's template when the process
    has one, so a module that asks for many revisions pays for each migration once.

    Parameters
    ----------
    server
        The shared server.
    image
        The server's image.
    schema
        `"orm"` for the tables of `Base.metadata`, `"migrated"` for the Alembic head, or an
        Alembic revision id.

    Returns
    -------
    str
        The template database's name.

    Raises
    ------
    BaseException
        Whatever building the schema raised; the half-built template is dropped first, so the
        next ask builds it again and fails with the same error, not with "already exists".
    """
    from alembic.script import ScriptDirectory

    from lakana_core import migrate

    script = ScriptDirectory.from_config(migrate.alembic_config("postgresql://unused"))
    if schema == "orm":
        key = schema
    else:
        key = script.get_current_head() if schema == "migrated" else schema
        key = script.get_revision(key).revision
    name = f"template_{key}"
    with _LOCK:
        if (image, key) in _TEMPLATES:
            return name
        admin = sqlalchemy.create_engine(server.get_connection_url(), isolation_level="AUTOCOMMIT")
        try:
            base = None
            if key != "orm":
                base = next(
                    (
                        f"template_{older.revision}"
                        for older in script.iterate_revisions(key, "base")
                        if (image, older.revision) in _TEMPLATES
                    ),
                    None,
                )
            created = f'CREATE DATABASE "{name}"' + (f' TEMPLATE "{base}"' if base else "")
            # A template left by an attempt that failed half-way would hide that attempt's error
            # behind "already exists" on every later ask.
            dropped = sqlalchemy.text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
            with admin.connect() as connection:
                connection.execute(dropped)
                connection.execute(sqlalchemy.text(created))
            url = server.get_connection_url().rsplit("/", 1)[0] + "/" + name
            try:
                if key == "orm":
                    from lakana_core.models import Base

                    built = sqlalchemy.create_engine(url)
                    try:
                        Base.metadata.create_all(built)
                    finally:
                        built.dispose()
                else:
                    migrate.upgrade(url, key)
            except BaseException:
                # A failing drop (the server gone, say) must not replace the build's own error.
                with suppress(Exception), admin.connect() as connection:
                    connection.execute(dropped)
                raise
        finally:
            admin.dispose()
        _TEMPLATES.add((image, key))
        return name


class PostgresDatabase:
    """One database on the shared server, with what a test asks of a container.

    Parameters
    ----------
    server
        The shared server.
    name
        The database's name.
    """

    def __init__(self, server: PostgresContainer, name: str) -> None:
        self._server = server
        self.dbname = name
        self.username = server.username
        self.password = server.password

    def get_connection_url(self) -> str:
        """Give the SQLAlchemy URL of this database (driver `pg8000`).

        Returns
        -------
        str
            The URL.
        """
        return self._server.get_connection_url().rsplit("/", 1)[0] + "/" + self.dbname

    def get_exposed_port(self, port: int) -> int:
        """Give the host port of the server.

        Parameters
        ----------
        port
            The container port (5432).

        Returns
        -------
        int
            The host port.
        """
        return int(self._server.get_exposed_port(port))


@contextmanager
def shared_postgres(
    *, glibc: bool = False, schema: str | None = None
) -> Generator[PostgresDatabase]:
    """Create a database on the process's server and drop it afterwards.

    Parameters
    ----------
    glibc
        Use the Debian image (`postgres:16`), whose C library collates text the way a production
        server does (punctuation is ignored in the first pass), instead of the Alpine image,
        whose musl library collates like C. Only a test of the collation itself needs it; it
        starts a second server in the process.
    schema
        `None` for an empty database; `"orm"` for one with every table of `Base.metadata`
        (what `Base.metadata.create_all` makes); `"migrated"` for one at the head of the Alembic
        migrations (what `migrate.upgrade` makes); an Alembic revision id for one upgraded to that
        revision (what `migrate.upgrade(url, revision)` makes). Copied from a template, so no test
        pays for it.

    Yields
    ------
    PostgresDatabase
        The new database.
    """
    image = GLIBC_IMAGE if glibc else IMAGE
    server = _server(image)
    template = _template(server, image, schema) if schema else None
    name = f"t{uuid.uuid4().hex}"
    admin = sqlalchemy.create_engine(server.get_connection_url(), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as connection:
            created = f'CREATE DATABASE "{name}"'
            if template:
                created += f' TEMPLATE "{template}"'
            connection.execute(sqlalchemy.text(created))
        yield PostgresDatabase(server, name)
    finally:
        with admin.connect() as connection:
            connection.execute(sqlalchemy.text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()
