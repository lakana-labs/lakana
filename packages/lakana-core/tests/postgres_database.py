"""One Postgres server per test module, one empty database per test.

Starting a container costs about two seconds; a database on a running server costs a few
milliseconds and keeps the tests apart just as well. A module that needs it imports both names
and the server fixture starts by itself (`autouse`)::

    from postgres_database import fresh_database
    from postgres_database import postgres_server as _postgres_server

    def test_something() -> None:
        with fresh_database() as database:
            url = database.get_connection_url()
"""

from __future__ import annotations

import uuid
from collections.abc import Generator, Iterator
from contextlib import contextmanager

import pytest
import sqlalchemy
from testcontainers.postgres import PostgresContainer

_SERVER: list[PostgresContainer] = []


@pytest.fixture(scope="module", autouse=True)
def postgres_server() -> Iterator[None]:
    """Start one Postgres for the module.

    Yields
    ------
    None
        While the server runs.
    """
    with PostgresContainer("postgres:16", driver="pg8000") as server:
        _SERVER.append(server)
        yield
    _SERVER.clear()


class Database:
    """The one thing the tests ask of a database: its URL.

    Parameters
    ----------
    url
        The SQLAlchemy URL of the database.
    """

    def __init__(self, url: str) -> None:
        self._url = url

    def get_connection_url(self) -> str:
        """Give the URL.

        Returns
        -------
        str
            The SQLAlchemy URL.
        """
        return self._url


@contextmanager
def fresh_database() -> Generator[Database]:
    """Create an empty database on the module's server and drop it afterwards.

    Yields
    ------
    Database
        The new database.
    """
    admin_url = _SERVER[0].get_connection_url()
    name = f"t{uuid.uuid4().hex}"
    admin = sqlalchemy.create_engine(admin_url, isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as connection:
            connection.execute(sqlalchemy.text(f'CREATE DATABASE "{name}"'))
        yield Database(admin_url.rsplit("/", 1)[0] + "/" + name)
    finally:
        with admin.connect() as connection:
            connection.execute(sqlalchemy.text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()
