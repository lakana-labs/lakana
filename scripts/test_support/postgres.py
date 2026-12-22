"""One Postgres server per test process, one empty database per use.

Starting a Postgres container costs about two seconds; a database on a running server costs a few
milliseconds and keeps the tests apart just as well (a database has its own tables, sequences and
advisory locks; only roles and settings are shared, and no test creates or changes them). Every
integration module in all four packages therefore asks this module for a database instead of
starting a container of its own: the first ask in a process (the whole run, or one `pytest -n`
worker) starts the server, later asks reuse it, and `pytest_unconfigure` stops it. CI's shards
(`LAKANA_TEST_SHARD`) keep whole files together and each shard is its own process, so a shard
starts one server and no more.

Use the context manager where a module used to write `with PostgresContainer(...) as pg:`::

    with shared_postgres() as pg:
        url = pg.get_connection_url()

or the `postgres_database` fixture (`packages/conftest.py`) in a test that takes it. Either way
the database is new and empty, and dropped afterwards (`WITH (FORCE)`, so a connection a test left
open does not block the drop). The image is `postgres:16-alpine`, the one most modules used;
`glibc=True` gives the Debian `postgres:16` for the tests whose subject is glibc's collation.
"""

from __future__ import annotations

import threading
import uuid
from collections.abc import Generator
from contextlib import contextmanager

import sqlalchemy
from testcontainers.postgres import PostgresContainer

IMAGE = "postgres:16-alpine"
GLIBC_IMAGE = "postgres:16"

_LOCK = threading.Lock()
_SERVERS: dict[str, PostgresContainer] = {}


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
        while _SERVERS:
            _SERVERS.popitem()[1].stop()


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
def shared_postgres(*, glibc: bool = False) -> Generator[PostgresDatabase]:
    """Create an empty database on the process's server and drop it afterwards.

    Parameters
    ----------
    glibc
        Use the Debian image (`postgres:16`), whose C library collates text the way a production
        server does (punctuation is ignored in the first pass), instead of the Alpine image,
        whose musl library collates like C. Only a test of the collation itself needs it; it
        starts a second server in the process.

    Yields
    ------
    PostgresDatabase
        The new database.
    """
    server = _server(GLIBC_IMAGE if glibc else IMAGE)
    name = f"t{uuid.uuid4().hex}"
    admin = sqlalchemy.create_engine(server.get_connection_url(), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as connection:
            connection.execute(sqlalchemy.text(f'CREATE DATABASE "{name}"'))
        yield PostgresDatabase(server, name)
    finally:
        with admin.connect() as connection:
            connection.execute(sqlalchemy.text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()
