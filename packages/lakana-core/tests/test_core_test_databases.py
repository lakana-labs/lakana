"""Guards: a core test's database is a private copy of one schema, committed without fsync."""

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest
from core_test_helpers import copied_catalog
from sqlalchemy import Engine, inspect, text
from sqlalchemy.orm import Session

from lakana_core.config import DatabaseConfig
from lakana_core.db import create_engine
from lakana_core.models import Base


@pytest.fixture
def file_engine(tmp_path: Path, catalog_template: Path) -> Iterator[Engine]:
    """Provide an engine on a copy of the template, as the file-database modules build it.

    Parameters
    ----------
    tmp_path
        Holds the copy.
    catalog_template
        The session's database with the schema created.

    Yields
    ------
    Engine
        The engine; disposed afterwards.
    """
    engine = create_engine(DatabaseConfig(url=copied_catalog(catalog_template, tmp_path / "c.db")))
    yield engine
    engine.dispose()


def test_a_file_copy_skips_fsync_but_keeps_every_production_pragma(file_engine: Engine) -> None:
    """Commits skip the disk flush; WAL, foreign keys and busy timeout stay as shipped."""
    with file_engine.connect() as connection:
        pragma = connection.exec_driver_sql
        assert pragma("PRAGMA synchronous").scalar() == 0
        assert pragma("PRAGMA journal_mode").scalar() == "wal"
        assert pragma("PRAGMA foreign_keys").scalar() == 1
        assert pragma("PRAGMA busy_timeout").scalar_one() > 0


def test_the_in_memory_session_loads_the_schema_and_keeps_foreign_keys(session: Session) -> None:
    """The memory database starts from the template's image, with the factory's pragmas."""
    assert set(inspect(session.connection()).get_table_names()) >= set(Base.metadata.tables)
    assert session.execute(text("PRAGMA foreign_keys")).scalar() == 1


@pytest.mark.parametrize("attempt", ["first", "second"])
def test_every_test_gets_a_database_of_its_own_with_the_full_schema(
    attempt: str, file_engine: Engine, session: Session, catalog_template: Path
) -> None:
    """A file copy and a memory database are fresh: the schema is complete, nothing leaks.

    Both parametrized runs first check that no earlier test's write is visible, then write,
    so whichever runs second (in any order, in any process) would see a leak.
    """
    assert Path(str(file_engine.url.database)) != catalog_template
    assert set(inspect(file_engine).get_table_names()) >= set(Base.metadata.tables)
    with file_engine.begin() as connection:
        assert not inspect(connection).has_table("leak_probe")
        connection.execute(text("CREATE TABLE leak_probe (attempt TEXT)"))
        connection.execute(text("INSERT INTO leak_probe VALUES (:a)"), {"a": attempt})
    assert not inspect(session.connection()).has_table("leak_probe")
    session.execute(text("CREATE TABLE leak_probe (attempt TEXT)"))
    session.commit()
    with sqlite3.connect(f"file:{catalog_template}?mode=ro", uri=True) as template:
        names = {row[0] for row in template.execute("SELECT name FROM sqlite_master")}
    assert "leak_probe" not in names


def test_the_catalog_template_cannot_be_written(catalog_template: Path) -> None:
    """The shared template is read-only, so a test that opened it by mistake fails loudly."""
    assert not catalog_template.stat().st_mode & 0o222
