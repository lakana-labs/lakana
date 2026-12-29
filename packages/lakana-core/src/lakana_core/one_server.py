"""What servers that start at the same moment do one after the other, and what only one may do.

Several servers may share a PostgreSQL database. Two things they do at start check first and write
then, so two of them must not do it at once: the migrations and the first start's records (the
first administrator, the public address, the sign-in provider). `one_at_a_time` lets one server in
and makes the others wait; they then find the work done.

A SQLite database serves one server. `sole_server` holds a lock beside the file for as long as the
server runs, so a second one stops with the reason instead of competing for the file.
"""

from __future__ import annotations

import contextlib
import fcntl
import logging
import time
from collections.abc import Generator
from pathlib import Path
from urllib.parse import unquote, urlsplit

from sqlalchemy import URL, Engine, make_url, text
from sqlalchemy.exc import DBAPIError

from lakana_core.errors import ConflictError

logger = logging.getLogger(__name__)

MIGRATION_LOCK_KEY = int.from_bytes(b"lkmigrat", "big", signed=True)
"""The PostgreSQL advisory lock key of a migration."""

START_LOCK_KEY = int.from_bytes(b"lkstarts", "big", signed=True)
"""The PostgreSQL advisory lock key of the records a server makes at its start."""

SERVER_LOCK_SUFFIX = "-server"
"""Appended to a SQLite file's name for the file its server locks."""

SECOND_SQLITE_SERVER = (
    "Another Lakana server already uses the SQLite database {path}. SQLite serves one server. "
    "Stop the other server first. To run several servers side by side, use PostgreSQL "
    "(LAKANA_DATABASE__URL)."
)

UNUSABLE_SQLITE_LOCK = (
    "Cannot open {path}, the file a server locks beside its SQLite database: {reason}. "
    "The server's user needs write access to this file and its directory."
)

RETRY_SECONDS = 0.5
"""How long a waiting process pauses between two tries for the lock."""


@contextlib.contextmanager
def one_at_a_time(engine: Engine, key: int, what: str) -> Generator[None]:
    """Run the block while no other process runs one with the same key.

    On PostgreSQL a session-level advisory lock on a connection of its own: it is free again when
    the block ends or its process dies. On SQLite nothing is locked, as one server uses the file.

    Parameters
    ----------
    engine
        The metadata database.
    key
        The lock.
    what
        What the other process is doing, for the log line of one that waits.

    Yields
    ------
    None
        While the lock is held.
    """
    if engine.dialect.name != "postgresql":
        yield
        return
    with engine.connect() as connection:
        # Autocommit: a lock held by an open transaction would run into PostgreSQL's
        # idle_in_transaction_session_timeout where one is set. The connection is idle while the
        # block runs, so idle_session_timeout is off for it; detached, it is closed at the end and
        # takes that setting with it. PostgreSQL 13 and older do not know the setting.
        connection.connection.rollback()  # the pool's own check may have opened a transaction
        connection.execution_options(isolation_level="AUTOCOMMIT")
        connection.detach()
        connection.execute(
            text(
                "SELECT set_config(name, '0', false) FROM pg_settings"
                " WHERE name = 'idle_session_timeout'"
            )
        )
        # Short tries, not one long pg_advisory_lock: that would run into a statement_timeout, and
        # a CREATE INDEX CONCURRENTLY of the holder would wait for it.
        attempt = text("SELECT pg_try_advisory_lock(:key)")
        if not connection.execute(attempt, {"key": key}).scalar():
            logger.info("Another process is %s; waiting until it has finished.", what)
            while not connection.execute(attempt, {"key": key}).scalar():
                time.sleep(RETRY_SECONDS)
        try:
            yield
        finally:
            try:
                connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": key})
            except (DBAPIError, OSError):
                connection.invalidate()  # the lock ends with its connection


def _sqlite_file(url: URL) -> Path | None:
    """Return the file of a SQLite URL, links followed; None for a database in memory.

    Parameters
    ----------
    url
        The URL. With ``uri=true`` its database is a ``file:`` address.

    Returns
    -------
    Path | None
        The file every name of this database leads to.
    """
    name = url.database or ""
    if name.startswith("file:") and "uri" in url.query:
        if url.query.get("mode") == "memory":
            return None
        name = unquote(urlsplit(name).path)
    return None if name in ("", ":memory:") else Path(name).resolve()


@contextlib.contextmanager
def sole_server(url: str) -> Generator[None]:
    """Refuse to serve a SQLite file that another server process serves.

    Parameters
    ----------
    url
        SQLAlchemy URL of the metadata database; anything but a SQLite file is let through.

    Yields
    ------
    None
        While this process holds the file's lock. The system frees it when the process ends,
        however it ends; the empty lock file stays.

    Raises
    ------
    ConflictError
        If another process holds it, or the lock file cannot be opened.
    """
    parsed = make_url(url)
    file = _sqlite_file(parsed) if parsed.get_backend_name() == "sqlite" else None
    if file is None:
        yield
        return
    path = file.with_name(file.name + SERVER_LOCK_SUFFIX)
    try:
        opened = path.open("w")
    except OSError as error:
        raise ConflictError(UNUSABLE_SQLITE_LOCK.format(path=path, reason=error.strerror)) from None
    with opened as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ConflictError(SECOND_SQLITE_SERVER.format(path=file)) from None
        yield
