"""The table list and the search on a real PostgreSQL: one ranked read, integer cursors (M7 3a)."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator, Sequence
from datetime import UTC, datetime
from typing import Any

import pytest
from home_test_helpers import deployed_job, environment, person, run_of
from sqlalchemy import event, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from testcontainers.postgres import PostgresContainer

from lakana_core.auth import AllowAllAuthorization, PrincipalRef, SecurableKind
from lakana_core.catalog import search
from lakana_core.catalog.search import CatalogSearch, SearchPage
from lakana_core.catalog.table_listing import DEFAULT_ORDER, SortOrder, TableListing, TableSort
from lakana_core.config import DatabaseConfig
from lakana_core.db import create_engine
from lakana_core.errors import ValidationError
from lakana_core.grants.authorization import GrantAuthorization
from lakana_core.grants.roles import Role
from lakana_core.grants.service import GrantService
from lakana_core.identifiers import NAMESPACE_SEPARATOR
from lakana_core.models import Base, Namespace, Table, TableColumn, TableType
from lakana_core.pagination import encode_sorted_cursor

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def engine() -> Iterator[Engine]:
    """Start one Postgres.

    Yields
    ------
    Engine
        An engine on it.
    """
    with PostgresContainer("postgres:16-alpine", driver="pg8000") as pg:
        engine = create_engine(DatabaseConfig(url=pg.get_connection_url()))
        yield engine
        engine.dispose()


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    """Give each test a fresh schema.

    Parameters
    ----------
    engine
        The engine.

    Yields
    ------
    Session
        A session on the fresh schema.
    """
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        yield s


def _world(session: Session) -> tuple[PrincipalRef, PrincipalRef]:
    """Build `dev` with eight tables in `silver` and two in `gold`, three columns each.

    Parameters
    ----------
    session
        Database session.

    Returns
    -------
    tuple of PrincipalRef
        An administrator, and a reader of the namespace `silver` alone.
    """
    admin, reader = person(session, "admin"), person(session, "reader")
    grants = GrantService(session, AllowAllAuthorization())
    grants.grant(admin, principal="admin", role=Role.ADMIN, kind=SecurableKind.INSTANCE)
    dev = environment(session, "dev")
    for path, count in (("silver", 8), ("gold", 2)):
        ns = Namespace(
            id=uuid.uuid4(), environment_id=dev, path=path.replace(".", NAMESPACE_SEPARATOR)
        )
        session.add(ns)
        session.flush()
        for n in range(count):
            table = Table(
                id=uuid.uuid4(),
                namespace_id=ns.id,
                name=f"c{path}{n}",
                table_type=TableType.ICEBERG,
                row_count=n,
            )
            session.add(table)
            session.flush()
            for m in range(3):
                session.add(
                    TableColumn(
                        id=uuid.uuid4(), table_id=table.id, name=f"c{n}_{m}", type="int", position=m
                    )
                )
    session.commit()
    grants.grant(
        admin,
        principal="reader",
        role=Role.VIEWER,
        kind=SecurableKind.NAMESPACE,
        environment="dev",
        namespace="silver",
    )
    session.commit()
    return admin, reader


def _ranked(engine: Engine, call: Callable[[], object]) -> int:
    """Count the ranked search statements a call sends.

    Parameters
    ----------
    engine
        The engine.
    call
        What to run, without arguments.

    Returns
    -------
    int
        How many statements were ordered by the search rank.
    """
    statements: list[str] = []

    def _keep(conn: object, cursor: object, statement: str, *args: object) -> None:
        """Keep one statement.

        Parameters
        ----------
        conn
            The connection.
        cursor
            The cursor.
        statement
            The SQL.
        *args
            The rest.
        """
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", _keep)
    try:
        call()
    finally:
        event.remove(engine, "before_cursor_execute", _keep)
    return sum("ORDER BY hits.rank" in s for s in statements)


def test_a_streamed_search_asks_the_rights_while_it_reads(
    session: Session, engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    # chunks of 2: the reader's rights are asked between fetches of the one open statement
    monkeypatch.setattr(search, "CHUNK", 2)
    admin, reader = _world(session)
    found = CatalogSearch(session, GrantAuthorization(session))
    pages: list[SearchPage] = []
    assert _ranked(engine, lambda: pages.append(found.search(reader, "dev", "c", limit=30))) == 1
    names = {h.name.split(".")[0] for h in pages[0].results}
    assert names == {"silver"}
    listing = TableListing(session, GrantAuthorization(session))
    listed: list[list[str]] = []
    assert (
        _ranked(engine, lambda: listed.append([i.name for i in listing.list(admin, q="c").items]))
        == 1
    )
    assert len(listed[0]) == 10


@pytest.mark.parametrize(
    ("sort", "value", "ok"),
    [
        (TableSort.HEALTH, 2**15 - 1, True),
        (TableSort.HEALTH, 2**15, False),
        (TableSort.ROWS, 2**63 - 1, True),
        (TableSort.ROWS, 2**63, False),
        (TableSort.SIZE, -(2**63), True),
        (TableSort.SIZE, -(2**63) - 1, False),
    ],
)
def test_an_integer_cursor_is_read_or_refused_never_sent_out_of_range(
    session: Session, sort: TableSort, value: int, ok: bool
) -> None:
    admin, _ = _world(session)
    listing = TableListing(session, GrantAuthorization(session))
    sort_name = f"{sort.value}:{DEFAULT_ORDER[sort].value}"
    cursor = encode_sorted_cursor("tables", sort_name, (value,), uuid.uuid4())
    if ok:
        listing.list(admin, sort=sort, cursor=cursor)
    else:
        with pytest.raises(ValidationError, match="cursor is not valid"):
            listing.list(admin, sort=sort, cursor=cursor)


_SORT_COLUMNS = {
    TableSort.ROWS: "row_count",
    TableSort.SIZE: "size_bytes",
    TableSort.LAST_WRITE: "last_write_at",
    TableSort.LAST_READ: "last_read_at",
    TableSort.HEALTH: "health_rank",
    TableSort.CREATED: "created_at",
}
"""The stored key of each sort that has an index of its own."""


@pytest.mark.parametrize("order", list(SortOrder))
@pytest.mark.parametrize("sort", list(_SORT_COLUMNS))
def test_a_sorted_page_reads_its_index_in_order_without_a_sort(
    session: Session, engine: Engine, sort: TableSort, order: SortOrder
) -> None:
    # Postgres reads a `(key, id)` index backwards only as `DESC NULLS FIRST`; a descending
    # page sorts nulls last, so it needs an index of its own. Sorting and sequential scans are
    # priced out, so the plan shows a Sort only when no index gives the order.
    admin, _ = _world(session)
    sent: list[tuple[str, Sequence[Any]]] = []

    def _keep(
        conn: object, cursor: object, statement: str, parameters: Sequence[Any], *args: object
    ) -> None:
        """Keep one statement with its parameters.

        Parameters
        ----------
        conn
            The connection.
        cursor
            The cursor.
        statement
            The SQL.
        parameters
            Its parameters, as the driver takes them.
        *args
            The rest.
        """
        sent.append((statement, parameters))

    event.listen(engine, "before_cursor_execute", _keep)
    try:
        TableListing(session, GrantAuthorization(session)).list(admin, sort=sort, order=order)
    finally:
        event.remove(engine, "before_cursor_execute", _keep)
    column = _SORT_COLUMNS[sort]
    [(scan, parameters)] = [
        (s, p) for s, p in sent if f"ORDER BY tables.{column} {order.value.upper()}" in s
    ]
    with engine.connect() as conn:
        conn.exec_driver_sql("SET enable_seqscan = off")
        conn.exec_driver_sql("SET enable_sort = off")
        plan = "\n".join(row[0] for row in conn.exec_driver_sql(f"EXPLAIN {scan}", parameters))
    index = f"ix_tables_{column}_id_desc" if order is SortOrder.DESC else f"ix_tables_{column}_id"
    assert index in plan, plan
    assert "Sort" not in plan, plan


def test_name_matches_the_table_name_alone_in_any_case_and_only_where_readable(
    session: Session,
) -> None:
    admin, reader = _world(session)
    silver = session.scalars(select(Namespace).where(Namespace.path == "silver")).one()
    for name in ("Daily_Orders", "dailyxorders", "100%_sure", "a\\b", "a_b"):
        session.add(
            Table(id=uuid.uuid4(), namespace_id=silver.id, name=name, table_type=TableType.ICEBERG)
        )
    session.commit()
    listing = TableListing(session, GrantAuthorization(session))
    assert [i.name for i in listing.list(admin, name="DAILY_o").items] == ["Daily_Orders"]
    assert [i.name for i in listing.list(admin, name="%_").items] == ["100%_sure"]
    # the escape character itself is a literal too, under the server's standard strings
    assert [i.name for i in listing.list(admin, name="\\").items] == ["a\\b"]
    assert [i.name for i in listing.list(admin, name="a\\").items] == ["a\\b"]
    # `c0_0` is a column of every table and `silver.c` the start of a dotted table: no table's own
    # name holds either
    assert listing.list(admin, name="c0_").items == []
    assert listing.list(admin, name="silver.c").items == []
    assert [i.name for i in listing.list(admin, name="cGOLD").items] == ["cgold0", "cgold1"]
    assert listing.list(reader, name="cgold").items == []
    assert len(listing.list(reader, name="csilver").items) == 8


def test_a_run_hit_reads_its_start_time_and_a_nul_in_the_text_never_reaches_the_database(
    session: Session,
) -> None:
    admin, _ = _world(session)
    repo, version = deployed_job(session, "dev", "shop", "nightly")
    started = run_of(session, repo, version)
    started.started_at = datetime(2026, 11, 3, 4, 5, 6, tzinfo=UTC)
    waiting = run_of(session, repo, version)
    waiting.job = "nightly-load"
    started.job = "nightly-load"
    session.commit()
    found = CatalogSearch(session, GrantAuthorization(session))

    hits = found.search(admin, "dev", "nightly", kind=search.SearchKind.RUN).results

    assert {h.run_id: h.started_at for h in hits} == {
        started.id: datetime(2026, 11, 3, 4, 5, 6, tzinfo=UTC),
        waiting.id: None,
    }
    with pytest.raises(ValidationError, match="control, format or surrogate"):
        found.search(admin, "dev", "ord\x00ers")
