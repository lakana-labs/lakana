"""Tests for the "last used" note of a token and a session on a database another process holds.

On a local instance the server and the worker share one SQLite file. When the other process
holds the write lock, the note is left out and the credential works as always; every check of
the credential still counts.
"""

import sqlite3
import uuid
from collections.abc import Callable, Iterator
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from core_test_helpers import copied_catalog
from sqlalchemy import event, select, text, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from lakana_core.auth import AllowAllAuthorization, PrincipalRef
from lakana_core.config import DatabaseConfig
from lakana_core.db import create_engine, write_note
from lakana_core.errors import AuthenticationError, SessionEndedError
from lakana_core.identity.pats import PatService
from lakana_core.identity.sessions import SessionService
from lakana_core.identity.tokens import parse_token
from lakana_core.models import BrowserSession, PersonalAccessToken, Principal, PrincipalType

NOW = datetime(2026, 12, 25, 9, 0, tzinfo=UTC)
MINUTE = timedelta(minutes=1)


class _Local:
    """A local instance's database file with one person, one token and one browser session."""

    def __init__(self, session: Session, database: Path) -> None:
        """Create the person and the credentials.

        Parameters
        ----------
        session
            A session on the file whose connection never waits for a lock.
        database
            The file.
        """
        self.session = session
        self.database = database
        self.now = NOW
        person = Principal(id=uuid.uuid4(), type=PrincipalType.USER, name="ada", is_active=True)
        session.add(person)
        session.commit()
        self.ref = PrincipalRef(id=person.id, name="ada", type=person.type)
        self.pats = PatService(session, AllowAllAuthorization())
        issued = self.pats.issue(self.ref, "ada", name="laptop")
        parsed = parse_token(issued.token, "lakana_pat")
        assert parsed is not None
        self.key_id, self.secret = parsed
        self.sessions = SessionService(session, AllowAllAuthorization(), clock=lambda: self.now)
        self.cookie = self.sessions.start(
            person.id, via="passkey", replacing=None, peer="::1", user_agent="x", touched=True
        ).cookie_value
        session.commit()

    def use_token(self) -> PrincipalRef:
        """Verify the token at the instance's time.

        Returns
        -------
        PrincipalRef
            Whom it signs in.
        """
        return self.pats.verify(self.key_id, self.secret, now=self.now)

    def use_session(self) -> PrincipalRef:
        """Verify the browser session's cookie, as a request the person started.

        Returns
        -------
        PrincipalRef
            Whom it signs in.
        """
        return self.sessions.verify(self.cookie, extend=True)

    def token_used(self) -> datetime | None:
        """Read when the token was last used.

        Returns
        -------
        datetime or None
            The stored time.
        """
        return self.session.execute(select(PersonalAccessToken.last_used_at)).scalar_one()

    def session_seen(self) -> datetime:
        """Read when the browser session was last used.

        Returns
        -------
        datetime
            The stored time.
        """
        return self.session.execute(select(BrowserSession.last_seen_at)).scalar_one()


@pytest.fixture
def local(catalog_template: Path, tmp_path: Path) -> Iterator[_Local]:
    """Provide a local instance whose connection does not wait for a lock.

    Parameters
    ----------
    catalog_template
        The schema's template file.
    tmp_path
        Where the copy goes.

    Yields
    ------
    _Local
        The instance.
    """
    database = tmp_path / "lakana.db"
    engine = create_engine(DatabaseConfig(url=copied_catalog(catalog_template, database)))
    event.listen(engine, "connect", lambda raw, _: raw.execute("PRAGMA busy_timeout=0"))
    with Session(engine) as session:
        yield _Local(session, database)
    engine.dispose()


@pytest.fixture
def locked(local: _Local) -> Iterator[None]:
    """Hold the file's write lock from another connection for the whole test.

    Parameters
    ----------
    local
        The instance.

    Yields
    ------
    None
        While the lock is held.
    """
    with closing(sqlite3.connect(local.database, isolation_level=None)) as other:
        other.execute("BEGIN IMMEDIATE")
        yield
        other.execute("ROLLBACK")


@pytest.mark.usefixtures("locked")
def test_a_token_works_while_another_process_holds_the_write_lock(local: _Local) -> None:
    principal = local.use_token()

    assert (principal.id, principal.credential) == (local.ref.id, "pat")
    assert principal.token_id is not None
    assert local.token_used() is None


@pytest.mark.usefixtures("locked")
def test_a_session_works_while_another_process_holds_the_write_lock(local: _Local) -> None:
    local.now += MINUTE

    principal = local.use_session()

    assert principal.session is not None and principal.id == local.ref.id
    assert local.session_seen() == NOW


def _revoke(local: _Local) -> None:
    """Revoke the token.

    Parameters
    ----------
    local
        The instance.
    """
    local.pats.revoke(local.ref, "ada", local.key_id)


def _expire(local: _Local) -> None:
    """Let the token expire.

    Parameters
    ----------
    local
        The instance.
    """
    local.session.execute(update(PersonalAccessToken).values(expires_at=NOW))


def _deactivate(local: _Local) -> None:
    """Deactivate the token's owner.

    Parameters
    ----------
    local
        The instance.
    """
    local.session.execute(update(Principal).values(is_active=False))


@pytest.mark.parametrize(
    ("end", "message"),
    [(_revoke, "revoked"), (_expire, "expired"), (_deactivate, "not active")],
)
def test_a_token_that_ended_is_refused_while_the_lock_is_held(
    local: _Local, end: Callable[[_Local], None], message: str, request: pytest.FixtureRequest
) -> None:
    end(local)
    local.session.commit()
    request.getfixturevalue("locked")

    with pytest.raises(AuthenticationError, match=message):
        local.use_token()


def test_an_ended_session_is_refused_while_the_lock_is_held(
    local: _Local, request: pytest.FixtureRequest
) -> None:
    local.session.execute(update(BrowserSession).values(ended_at=NOW, end_reason="revoked"))
    local.session.commit()
    local.now += MINUTE
    request.getfixturevalue("locked")

    with pytest.raises(SessionEndedError):
        local.use_session()


def test_a_token_used_twice_within_a_minute_is_noted_once(local: _Local) -> None:
    local.use_token()
    commits: list[None] = []
    event.listen(local.session, "after_commit", lambda _session: commits.append(None))

    local.now = NOW + MINUTE - timedelta(seconds=1)
    local.use_token()
    assert (local.token_used(), commits) == (NOW, [])

    local.now = NOW + MINUTE
    local.use_token()
    assert (local.token_used(), len(commits)) == (NOW + MINUTE, 1)


def test_the_note_waits_a_short_while_and_the_connection_keeps_its_own_wait(
    local: _Local,
) -> None:
    raw = local.session.connection().exec_driver_sql
    raw("PRAGMA busy_timeout=30000")
    waits: list[int] = []

    def on_update(connection: object, cursor: sqlite3.Cursor, sql: str, *_: object) -> None:
        """Read the wait in force when the note is written.

        Parameters
        ----------
        connection
            SQLAlchemy's connection.
        cursor
            The driver's cursor.
        sql
            The statement.
        *_
            The statement's parameters and context.
        """
        if sql.startswith("UPDATE"):
            waits.append(cursor.connection.execute("PRAGMA busy_timeout").fetchone()[0])

    event.listen(local.session.get_bind(), "before_cursor_execute", on_update)

    local.use_token()

    assert waits == [1000]
    after = local.session.execute(text("PRAGMA busy_timeout")).scalar_one()
    assert after == 30000


@pytest.mark.usefixtures("locked")
def test_a_pending_write_of_the_caller_is_never_dropped_with_the_note(local: _Local) -> None:
    """Only the note may be left out: anything else the lock stops still fails."""
    local.session.add(
        Principal(id=uuid.uuid4(), type=PrincipalType.USER, name="bob", is_active=True)
    )

    with pytest.raises(OperationalError, match="locked"):
        write_note(local.session, update(PersonalAccessToken).values(last_used_at=NOW))


def test_another_database_error_still_fails_the_request(local: _Local) -> None:
    local.session.execute(
        text(
            "CREATE TRIGGER broken BEFORE UPDATE ON personal_access_tokens "
            "BEGIN SELECT * FROM no_such_table; END"
        )
    )
    local.session.commit()

    with pytest.raises(OperationalError, match="no_such_table"):
        local.use_token()
