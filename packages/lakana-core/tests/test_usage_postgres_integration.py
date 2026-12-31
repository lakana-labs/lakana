"""The usage records on Postgres: folding, removing and reading give what they give on SQLite."""

from __future__ import annotations

import time
import uuid
from collections import Counter
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta

import pytest
from scripts.test_support.postgres import shared_postgres
from sqlalchemy import Engine, delete, event, select, text
from sqlalchemy.orm import Session

from lakana_core.auth import AllowAllAuthorization, PrincipalRef
from lakana_core.config import DatabaseConfig
from lakana_core.db import create_engine
from lakana_core.models import (
    Environment,
    Namespace,
    PrincipalType,
    Repository,
    RepositoryKind,
    Table,
    TableType,
    UsageKind,
    UsageStorage,
    UsageWork,
)
from lakana_core.models.namespace import NAMESPACE_PATH_MAX
from lakana_core.models.table import TABLE_NAME_MAX
from lakana_core.usage import reading, upkeep
from lakana_core.usage.reading import UsageBy, UsageItem, read_usage
from lakana_core.usage.recording import LARGEST, DayTotal, Figures, Subject, write_totals

pytestmark = pytest.mark.integration

_TODAY = date(2026, 12, 28)
_CLOSED = _TODAY - timedelta(days=3)


@pytest.fixture
def session(monkeypatch: pytest.MonkeyPatch) -> Iterator[Session]:
    """Provide a migrated Postgres with a closed and a forgotten day of two workers.

    Parameters
    ----------
    monkeypatch
        Holds the clock, and lets the test ask as an administrator.

    Yields
    ------
    Session
        The session.
    """
    noon = datetime(2026, 12, 28, 12, tzinfo=UTC)
    for module in (reading, upkeep):
        monkeypatch.setattr(module, "db_now", lambda _session: noon)
    monkeypatch.setattr(reading, "require_principal_admin", lambda *_args, **_kwargs: None)
    with shared_postgres(schema="migrated") as database:
        engine = create_engine(DatabaseConfig(url=database.get_connection_url()))
        with Session(engine) as opened:
            environment = Environment(id=uuid.uuid4(), name="dev", storage_root="file:///nowhere")
            shop = Repository(
                id=uuid.uuid4(), name="shop", kind=RepositoryKind.HTTPS, url="https://example.com/r"
            )
            opened.add_all([environment, shop])
            opened.flush()
            for day in (_CLOSED, date(2025, 10, 31)):
                for worker in ("w1", "w2"):
                    _add_day(opened, environment.id, shop.id, day, worker)
                opened.add(
                    UsageStorage(
                        id=uuid.uuid4(),
                        day=day,
                        kind="table_storage",
                        environment_id=environment.id,
                        repository_id=shop.id,
                        name="silver.a",
                        live_bytes=2**41,
                        history_bytes=7,
                        bytes_written=2**40,
                    )
                )
            opened.commit()
            yield opened
        engine.dispose()


def _add_day(
    session: Session, environment: uuid.UUID, repository: uuid.UUID, day: date, worker: str
) -> None:
    """Add what one worker did on one day.

    Parameters
    ----------
    session
        Database session.
    environment
        Where.
    repository
        Whose tasks.
    day
        When.
    worker
        Who.
    """
    for kind, name, seconds, size in (
        ("task", "silver.a", 1.5, 2**40),
        ("task", "silver.b", 0.5, None),
        ("interactive", None, 0.25, None),
        ("measured", None, 2.25, None),
    ):
        session.add(
            UsageWork(
                id=uuid.uuid4(),
                day=day,
                worker_id=worker,
                kind=kind,
                environment_id=None if kind == "measured" else environment,
                repository_id=repository if kind == "task" else None,
                name=name,
                worker_seconds=seconds,
                failed_worker_seconds=0.0,
                bytes_read=size,
            )
        )


def _read(session: Session, by: UsageBy) -> list[UsageItem]:
    """Read the closed day in pages of one entry.

    Parameters
    ----------
    session
        Database session.
    by
        How fine.

    Returns
    -------
    list of UsageItem
        Every entry.
    """
    asker = PrincipalRef(id=uuid.uuid4(), name="ada", type=PrincipalType.USER)
    items: list[UsageItem] = []
    cursor = None
    while True:
        page = read_usage(
            session,
            AllowAllAuthorization(),
            asker,
            since=_CLOSED,
            until=_CLOSED,
            by=by,
            environment="dev",
            limit=1,
            cursor=cursor,
        )
        items += page.items
        cursor = page.next_cursor
        if cursor is None:
            return items


def test_a_sweep_keeps_the_answers_and_removes_what_is_too_old(session: Session) -> None:
    """The workers' rows become one per thing; every way to ask gives the same as before."""
    before = {by: _read(session, by) for by in UsageBy}
    assert [(i.kind, i.asset, i.worker_seconds, i.bytes_read) for i in before[UsageBy.ASSET]] == [
        ("interactive", None, 0.5, None),
        ("table_storage", None, None, None),
        ("task", "silver.a", 3.0, 2**41),
        ("task", "silver.b", 1.0, None),
    ]
    (stored,) = (i for i in before[UsageBy.TABLE] if i.kind == "table_storage")
    assert (stored.table, stored.live_bytes, stored.bytes_written) == ("silver.a", 2**41, 2**40)

    upkeep.sweep_usage(session)

    rows = session.scalars(select(UsageWork)).all()
    assert {(row.day, row.worker_id) for row in rows} == {(_CLOSED, None)}
    assert len(rows) == 4
    assert {row.day for row in session.scalars(select(UsageStorage))} == {_CLOSED}
    assert {by: _read(session, by) for by in UsageBy} == before


def test_the_largest_figures_are_folded_and_answered(session: Session) -> None:
    """Two workers' rows at the column's limit add up to the largest figure, before and after."""
    for row in session.scalars(select(UsageWork).where(UsageWork.name == "silver.a")):
        row.bytes_read = 2**63 - 1
    session.commit()
    for _ in range(2):
        found = {item.asset: item for item in _read(session, UsageBy.ASSET)}
        assert found["silver.a"].bytes_read == LARGEST
        assert found["silver.b"].worker_seconds == 1
        upkeep.sweep_usage(session)


def _delete_repository(session: Session) -> None:
    """Delete `shop` as `RepositoryService.delete` does; the caller commits.

    Parameters
    ----------
    session
        Database session.
    """
    upkeep.forget_repository(session, session.scalars(select(Repository.id)).one())
    session.execute(delete(Repository))


def _remove_environment(session: Session) -> None:
    """Remove `dev` as the purge does; the caller commits.

    Parameters
    ----------
    session
        Database session.
    """
    environment_id = session.scalars(select(Environment.id).with_for_update()).one()
    upkeep.forget_environment(session, environment_id)
    session.execute(delete(Environment))


_REMOVALS = pytest.mark.parametrize("remove", [_delete_repository, _remove_environment])


def _totals(session: Session, count: int) -> list[DayTotal]:
    """Make what a worker measured of `count` assets of `shop` in `dev`.

    Parameters
    ----------
    session
        Database session.
    count
        How many.

    Returns
    -------
    list of DayTotal
        The totals.
    """
    environment_id = session.scalars(select(Environment.id)).one()
    repository_id = session.scalars(select(Repository.id)).one()
    session.rollback()
    return [
        DayTotal(
            uuid.uuid4(),
            _TODAY,
            Subject(UsageKind.TASK, environment_id, repository_id, f"silver.a{number}"),
            Figures(1.0),
        )
        for number in range(count)
    ]


def _names(session: Session, day: date) -> set[str | None]:
    """Read the names that the tasks of a day still have.

    Parameters
    ----------
    session
        Database session.
    day
        The day.

    Returns
    -------
    set
        The names, `None` for a row without one.
    """
    session.rollback()
    rows = select(UsageWork.name).where(UsageWork.day == day, UsageWork.kind == UsageKind.TASK)
    return set(session.scalars(rows))


@_REMOVALS
def test_nothing_waits_for_a_removal_and_nothing_brings_a_name_back(
    session: Session, remove: Callable[[Session], None]
) -> None:
    """While it runs, the writer keeps its rows and the sweep its day; later both have no name.

    Parameters
    ----------
    session
        Database session.
    remove
        The removal.
    """
    known, new = _totals(session, 2)
    environment_id = session.scalars(select(Environment.id)).one()
    namespace = Namespace(id=uuid.uuid4(), environment_id=environment_id, path="silver")
    session.add(namespace)
    session.flush()
    session.add(
        Table(id=uuid.uuid4(), namespace_id=namespace.id, name="a", table_type=TableType.ICEBERG)
    )
    session.commit()
    assert write_totals(session, "w1", [known], today=_TODAY) == set()
    with Session(session.get_bind()) as other:
        remove(other)
        began = time.monotonic()
        assert write_totals(session, "w1", [known, new], today=_TODAY) == {known.id, new.id}
        assert not upkeep._fold_oldest_day(session, _TODAY)
        # `dev` has no deployment, so its storage names no repository.
        assert upkeep.record_storage(session, _TODAY) is (remove is _delete_repository)
        assert time.monotonic() - began < 1
        other.commit()
    assert write_totals(session, "w1", [known, new], today=_TODAY) == set()
    while upkeep._fold_oldest_day(session, _TODAY):
        pass
    assert _names(session, _TODAY) == _names(session, _CLOSED) == {None}


@_REMOVALS
def test_a_removal_waits_for_the_fold_and_then_finds_its_rows(
    session: Session, remove: Callable[[Session], None]
) -> None:
    """The day's sums are read and the old rows deleted when the removal begins.

    Parameters
    ----------
    session
        Database session.
    remove
        The removal.
    """
    engine = session.get_bind()
    assert isinstance(engine, Engine)

    def removal() -> None:
        """Remove in a session of its own."""
        with Session(engine) as other:
            remove(other)
            other.commit()

    def once_deleted(_c: object, _cur: object, statement: str, *_rest: object) -> None:
        """Begin the removal after the fold's delete, and go on once it waits.

        Parameters
        ----------
        _c
            Not used.
        _cur
            Not used.
        statement
            What ran.
        *_rest
            Not used.
        """
        if statement.startswith("DELETE FROM usage_work") and not started:
            started.append(pool.submit(removal))
            _wait_until_blocked(engine)

    started: list = []
    with ThreadPoolExecutor(1) as pool:
        event.listen(engine, "after_cursor_execute", once_deleted)
        assert upkeep._fold_oldest_day(session, _TODAY)
        event.remove(engine, "after_cursor_execute", once_deleted)
        started[0].result(30)
    assert _names(session, date(2025, 10, 31)) == {None}


def _wait_until_blocked(engine: Engine) -> None:
    """Wait until a connection waits for a lock.

    Parameters
    ----------
    engine
        The engine.
    """
    waiting = text(
        "SELECT count(*) FROM pg_stat_activity "
        "WHERE wait_event_type = 'Lock' AND datname = current_database()"
    )
    until = time.monotonic() + 30
    with engine.connect() as connection:
        while not connection.scalar(waiting):
            assert time.monotonic() < until
            connection.rollback()
            time.sleep(0.01)


@pytest.mark.parametrize("count", [100, 1000])
def test_a_writer_never_makes_a_deletion_fail(session: Session, count: int) -> None:
    """Twelve deletions, each at another moment of a write, all succeed and leave no name.

    Parameters
    ----------
    session
        Database session.
    count
        How many rows the worker writes.
    """
    engine = session.get_bind()
    totals = _totals(session, count)
    shop = session.scalars(select(Repository)).one()
    kept = {c.key: getattr(shop, c.key) for c in Repository.__table__.columns}
    session.rollback()

    def write() -> str:
        """Write the totals as the worker does, again until none is left.

        Returns
        -------
        str
            How it ended.
        """
        with Session(engine) as other:
            while write_totals(other, "w1", totals, today=_TODAY):
                pass
        return "written"

    ends: Counter[str] = Counter()
    with ThreadPoolExecutor(1) as pool:
        for turn in range(12):
            session.execute(delete(UsageWork).where(UsageWork.day == _TODAY))
            if turn:
                session.add(Repository(**kept))
            session.commit()
            if turn % 2:
                write_totals(session, "w1", totals, today=_TODAY)
            writing = pool.submit(write)
            time.sleep(0.01 * (turn % 6) * count / 1000)
            _delete_repository(session)
            session.commit()
            ends["deleted"] += 1
            ends[writing.result(30)] += 1
            assert _names(session, _TODAY) == {None}
    assert ends == {"deleted": 12, "written": 12}


def test_an_environment_and_a_repository_can_go_at_once(session: Session) -> None:
    """They share rows and take them in one order, so neither is chosen as a deadlock's victim."""
    engine = session.get_bind()
    write_totals(session, "w1", _totals(session, 1000), today=_TODAY)

    def run(remove: Callable[[Session], None]) -> None:
        """Remove in a session of its own.

        Parameters
        ----------
        remove
            The removal.
        """
        with Session(engine) as other:
            remove(other)
            other.commit()

    with ThreadPoolExecutor(2) as pool:
        list(pool.map(run, [_delete_repository, _remove_environment], timeout=30))
    assert _names(session, _TODAY) == {None}
    assert not session.scalars(select(UsageStorage)).all()


def test_old_days_go_while_a_deletion_holds_some_of_their_rows(session: Session) -> None:
    """The sweep leaves those rows for its next turn and does not wait."""
    before = date(2025, 11, 1)
    with Session(session.get_bind()) as other:
        _delete_repository(other)
        assert not upkeep._remove_batch(session, UsageWork, before)
        assert _names(session, date(2025, 10, 31)) == {"silver.a", "silver.b"}
        other.rollback()
    assert not upkeep._remove_batch(session, UsageWork, before)
    assert session.scalars(select(UsageWork.day).distinct()).all() == [_CLOSED]


def test_the_storage_of_a_table_with_the_longest_name_is_recorded(session: Session) -> None:
    """PostgreSQL holds a column to its length, and the longest path and name fit."""
    environment_id = session.scalars(select(Environment.id)).one()
    path = "n" * NAMESPACE_PATH_MAX
    namespace = Namespace(id=uuid.uuid4(), environment_id=environment_id, path=path)
    name = "t" * TABLE_NAME_MAX
    session.add(namespace)
    session.flush()
    session.add(
        Table(id=uuid.uuid4(), namespace_id=namespace.id, name=name, table_type=TableType.ICEBERG)
    )
    session.commit()
    assert upkeep.record_storage(session, _TODAY)
    stored = select(UsageStorage.name).where(UsageStorage.day == _TODAY)
    assert session.scalars(stored).all() == [f"{path}.{name}"]
