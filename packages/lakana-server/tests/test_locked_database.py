"""Tests for requests while another process holds the write lock of a local instance's database."""

import sqlite3
from collections.abc import Iterator
from contextlib import closing

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, update

from lakana_core.models import PersonalAccessToken
from lakana_server.app import create_app
from lakana_server.settings import Settings
from tests.conftest import AUTH_HEADER


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    """Provide a client of an app whose database connections never wait for a lock.

    One request has been made, so the token's sign-in is audited and no other request writes
    that row.

    Parameters
    ----------
    settings
        The app's settings, on a database file of the test's own.

    Yields
    ------
    TestClient
        The client.
    """
    with TestClient(create_app(settings), raise_server_exceptions=False) as client:
        engine = client.app.state.engine
        event.listen(engine, "connect", lambda raw, _: raw.execute("PRAGMA busy_timeout=0"))
        engine.dispose()
        assert client.get("/api/v1/principals", headers=AUTH_HEADER).status_code == 200
        yield client


@pytest.mark.parametrize(("revoked", "status"), [(False, 200), (True, 401)])
def test_only_a_valid_token_is_answered_while_the_lock_is_held(
    client: TestClient,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    revoked: bool,
    status: int,
) -> None:
    """The note of the token's last use is left out; its checks are not."""
    values = {"last_used_at": None}
    if revoked:
        values["revoked_at"] = PersonalAccessToken.created_at
    with client.app.state.engine.begin() as connection:
        connection.execute(update(PersonalAccessToken).values(values))
    # A refusal's audit row is a write of its own: here its per-address limit is used up.
    limiter = client.app.state.auth_audit_limiter
    monkeypatch.setattr(limiter, "admit", lambda _client: (False, 0))
    database = settings.database.url.removeprefix("sqlite:///")

    with closing(sqlite3.connect(database, isolation_level=None)) as other:
        other.execute("BEGIN IMMEDIATE")
        response = client.get("/api/v1/principals", headers=AUTH_HEADER)

    assert response.status_code == status, response.text
