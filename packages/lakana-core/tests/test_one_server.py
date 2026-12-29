"""What servers do one after the other, and what only one may do (`lakana_core.one_server`).

The PostgreSQL lock runs here against stand-ins for its functions, which show the order of the
calls. That it keeps two real processes apart is `test_side_by_side_integration.py` of the server.
"""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path

import pytest
import sqlalchemy
from sqlalchemy import Engine, event

from lakana_core import one_server
from lakana_core.errors import ConflictError
from lakana_core.one_server import one_at_a_time, sole_server


def _postgres(
    calls: list[str], *, refusals: int = 0, settings: str = "idle_session_timeout"
) -> Engine:
    """Build an engine that says it is PostgreSQL and records the advisory lock's calls.

    Parameters
    ----------
    calls
        Gets the name of each call.
    refusals
        How many tries find the lock taken.
    settings
        The one setting this PostgreSQL knows.

    Returns
    -------
    Engine
        The engine, on SQLite.
    """
    engine = sqlalchemy.create_engine("sqlite://")
    tries = iter([False] * refusals + [True])
    answers = {
        "pg_try_advisory_lock": lambda key: next(tries),
        "pg_advisory_unlock": lambda key: True,
    }

    @event.listens_for(engine, "connect")
    def _register(connection: sqlite3.Connection, record: object) -> None:
        for name, answer in answers.items():
            connection.create_function(
                name, 1, lambda key, name=name, answer=answer: calls.append(name) or answer(key)
            )
        connection.execute(f"CREATE TEMP TABLE pg_settings AS SELECT '{settings}' AS name")
        connection.create_function(
            "set_config", 3, lambda name, value, local: calls.append(f"{name}={value}")
        )

    engine.connect().close()
    engine.dialect.name = "postgresql"
    return engine


def test_the_lock_is_held_during_the_block_and_freed_when_it_fails() -> None:
    calls: list[str] = []
    with pytest.raises(ValueError, match="stop"), one_at_a_time(_postgres(calls), 7, "starting"):
        assert calls == ["idle_session_timeout=0", "pg_try_advisory_lock"]
        raise ValueError("stop")
    assert calls[1:] == ["pg_try_advisory_lock", "pg_advisory_unlock"]


def test_a_postgresql_without_the_idle_session_limit_takes_the_lock_too() -> None:
    calls: list[str] = []
    with one_at_a_time(_postgres(calls, settings="work_mem"), 7, "starting"):
        assert calls == ["pg_try_advisory_lock"]


def test_a_process_that_has_to_wait_says_so_once_and_tries_until_the_lock_is_free(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(one_server, "RETRY_SECONDS", 0)
    calls: list[str] = []
    with (
        caplog.at_level(logging.INFO, logger="lakana_core.one_server"),
        one_at_a_time(_postgres(calls, refusals=3), 7, "migrating the database"),
    ):
        assert calls[1:] == ["pg_try_advisory_lock"] * 4
    assert caplog.text.count("Another process is migrating the database; waiting") == 1


def test_sqlite_takes_no_lock() -> None:
    with one_at_a_time(sqlalchemy.create_engine("sqlite://"), 7, "starting"):
        pass


def test_one_server_at_a_time_serves_a_sqlite_file(tmp_path: Path) -> None:
    url = f"sqlite:///{tmp_path / 'lakana.db'}"
    with sole_server(url):
        with sole_server(f"sqlite:///{tmp_path / 'other.db'}"):
            pass
        with pytest.raises(ConflictError, match="use PostgreSQL"), sole_server(url):
            pass
    with sole_server(url):
        pass


@pytest.mark.parametrize("name", ["link.db", "file:{}/a%20b.db?uri=true"])
def test_another_name_of_the_same_sqlite_file_is_refused_too(tmp_path: Path, name: str) -> None:
    (tmp_path / "link.db").symlink_to(tmp_path / "a b.db")
    other = name.format(tmp_path) if name.startswith("file:") else tmp_path / name
    with (
        sole_server(f"sqlite:///{tmp_path / 'a b.db'}"),
        pytest.raises(ConflictError, match="already uses"),
        sole_server(f"sqlite:///{other}"),
    ):
        pass


def test_a_lock_file_that_cannot_be_opened_is_named_with_the_reason(tmp_path: Path) -> None:
    (tmp_path / "lakana.db-server").mkdir()
    with (
        pytest.raises(ConflictError, match=r"lakana\.db-server.*Is a directory.*write access"),
        sole_server(f"sqlite:///{tmp_path / 'lakana.db'}"),
    ):
        pass


@pytest.mark.parametrize(
    "url",
    [
        "postgresql+pg8000://u:p@localhost:1/db",
        "sqlite://",
        "sqlite:///file:shared?mode=memory&uri=true",
    ],
)
def test_any_other_database_is_let_through_twice(url: str) -> None:
    with sole_server(url), sole_server(url):
        pass
