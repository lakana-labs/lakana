"""`GET /api/v1/usage`: what the instance used, for administrators, and never whose work it was."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

import lakana
import lakana_worker.usage_meter as usage_meter
from lakana.errors import NotFound, ValidationError
from lakana.types import UsageItem
from lakana_core.errors import CursorInvalidError
from lakana_core.grants.authorization import GrantAuthorization
from lakana_core.models import (
    Base,
    Environment,
    Principal,
    Repository,
    RepositoryKind,
    UsageStorage,
    UsageWork,
)
from lakana_core.pagination import encode_tuple_cursor
from lakana_core.usage import reading
from lakana_core.usage.recording import LARGEST
from lakana_worker.poller import poll_once
from lakana_worker.usage_meter import METER, UsageWriter
from tests.conftest import AUTH_HEADER
from tests.server_test_helpers import create_environment, person

_URL = "/api/v1/usage"
_TODAY = date(2026, 12, 28)
_YESTERDAY = _TODAY - timedelta(days=1)


@pytest.fixture
def records(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> Iterator[Session]:
    """Provide `dev` and `prod` with three days of records, today the 28th of December.

    Parameters
    ----------
    client
        The server.
    monkeypatch
        Holds the database's clock.

    Yields
    ------
    Session
        A session on the server's database.
    """
    noon = datetime(2026, 12, 28, 12, tzinfo=UTC)
    monkeypatch.setattr(reading, "db_now", lambda _session: noon)
    for name in ("dev", "prod"):
        create_environment(client, name)
    with Session(client.app.state.engine) as session:
        shop = Repository(
            id=uuid.uuid4(), name="shop", kind=RepositoryKind.HTTPS, url="https://example.com/r"
        )
        session.add(shop)
        session.flush()
        ids = {row.name: row.id for row in session.scalars(select(Environment))}
        for days in range(3):
            day = _TODAY - timedelta(days=days)
            for kind, env, repository, name, seconds, cpu in (
                ("task", "dev", "shop", "silver.orders", 10.0, 2.0),
                ("task", "dev", "shop", "silver.lines", 5.0, 1.0),
                ("interactive", "dev", None, None, 4.0, None),
                ("maintenance", "prod", None, "gold.daily", 3.0, None),
                ("idle", None, None, None, 78.0, None),
                ("measured", None, None, None, 100.0, None),
            ):
                session.add(
                    UsageWork(
                        id=uuid.uuid4(),
                        day=day,
                        worker_id="host-7:42:abc",
                        kind=kind,
                        environment_id=ids.get(env or ""),
                        repository_id=shop.id if repository else None,
                        name=name,
                        worker_seconds=seconds,
                        failed_worker_seconds=0.0,
                        cpu_seconds=cpu,
                    )
                )
        # The second table was made on the second day, so the mean counts it for half.
        for days, table, size in ((2, "a", 100), (1, "a", 300), (1, "b", 2**40)):
            session.add(
                UsageStorage(
                    id=uuid.uuid4(),
                    day=_TODAY - timedelta(days=days),
                    kind="table_storage",
                    environment_id=ids["prod"],
                    repository_id=shop.id,
                    name=f"gold.{table}",
                    live_bytes=size,
                    history_bytes=10,
                    bytes_written=size,
                )
            )
        session.commit()
        yield session


@pytest.fixture
def admin(client: TestClient) -> Iterator[lakana.Client]:
    """Provide the SDK for the administrator.

    Parameters
    ----------
    client
        The server.

    Yields
    ------
    lakana.Client
        The client.
    """
    token = AUTH_HEADER["Authorization"].removeprefix("Bearer ")
    with lakana.Client(url="http://testserver", token=token, http_client=client) as made:
        yield made


def _by_kind(items: list[UsageItem]) -> dict[tuple[str | None, str], Any]:
    """Index entries by environment and kind.

    Parameters
    ----------
    items
        The entries.

    Returns
    -------
    dict
        The entries.
    """
    return {(item.environment, item.kind): item for item in items}


def test_a_period_adds_up_and_says_whether_it_is_over(
    records: Session, admin: lakana.Client
) -> None:
    """The kinds make up the measured time; storage is a mean, writing a sum; today is open."""
    page = admin.usage.list(since=_TODAY - timedelta(days=2))
    found = _by_kind(page.items)
    assert page.measured_worker_seconds == 300
    assert sum(item.worker_seconds or 0 for item in page) == 300
    assert (page.since, page.until, page.complete) == (date(2026, 12, 26), _TODAY, False)
    assert (found["dev", "task"].worker_seconds, found["dev", "task"].cpu_seconds) == (45, 9)
    stored = found["prod", "table_storage"]
    assert page.storage_days == 2
    assert stored.live_bytes == (100 + 300 + 2**40) // 2
    assert (stored.history_bytes, stored.bytes_written) == (15, 400 + 2**40)
    assert (stored.worker_seconds, stored.repository) == (None, None)
    people = found["dev", "interactive"]
    assert people.worker_seconds == 12
    assert (people.cpu_seconds, people.memory_gib_seconds, people.bytes_read) == (None,) * 3

    assert admin.usage.list(until=_YESTERDAY).complete is True
    assert admin.usage.list().since == date(2026, 11, 29)


def test_an_answer_can_go_down_to_assets_and_tables(records: Session, admin: lakana.Client) -> None:
    """Each way names what it is about and leaves the sums the same."""
    day: dict[str, Any] = {"since": _YESTERDAY, "until": _YESTERDAY}
    by_asset = list(admin.usage.iter(by="asset", page_size=2, **day))
    assert [(i.environment, i.kind, i.repository, i.asset, i.table) for i in by_asset] == [
        (None, "idle", None, None, None),
        ("dev", "interactive", None, None, None),
        ("dev", "task", "shop", "silver.lines", None),
        ("dev", "task", "shop", "silver.orders", None),
        ("prod", "maintenance", None, None, None),
        ("prod", "table_storage", "shop", None, None),
    ]
    by_table = [(i.kind, i.table) for i in admin.usage.iter(by="table", **day)]
    assert by_table[2:] == [
        ("task", None),
        ("maintenance", "gold.daily"),
        ("table_storage", "gold.a"),
        ("table_storage", "gold.b"),
    ]
    by_repository = _by_kind(list(admin.usage.iter(by="repository", **day)))
    assert by_repository["dev", "task"].worker_seconds == 15
    assert by_repository["dev", "task"].repository == "shop"


def test_a_figure_that_is_too_large_costs_only_itself(
    records: Session, admin: lakana.Client
) -> None:
    """Rows at the column's limit are answered, at most at the largest figure there is."""
    rows = records.scalars(select(UsageWork).where(UsageWork.kind == "task")).all()
    for row in rows:
        row.bytes_read = 2**63 - 1
    records.commit()
    found = _by_kind(admin.usage.list().items)
    assert found["dev", "task"].bytes_read == LARGEST
    assert found["dev", "task"].worker_seconds == 45
    assert found["prod", "maintenance"].worker_seconds == 9


def test_midnight_between_two_pages_changes_nothing(
    records: Session, admin: lakana.Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first page fixes the period, so the pages together are one answer."""
    whole = admin.usage.list(by="asset").items
    first = admin.usage.list(by="asset", limit=2)
    monkeypatch.setattr(reading, "db_now", lambda _s: datetime(2027, 1, 20, 0, 1, tzinfo=UTC))
    second = admin.usage.list(by="asset", limit=100, cursor=first.next_cursor)
    assert (
        (second.since, second.until) == (first.since, first.until) == (date(2026, 11, 29), _TODAY)
    )
    assert [*first.items, *second.items] == whole
    assert admin.usage.list().since == date(2026, 12, 22)


@pytest.mark.parametrize("key", [("a",), ("x", "y", "", "", "", ""), ("2026-12-01",) * 5])
def test_a_cursor_of_another_form_is_refused(key: tuple[str, ...]) -> None:
    """Two days and four names, nothing else.

    Parameters
    ----------
    key
        What the cursor holds.
    """
    with pytest.raises(CursorInvalidError):
        reading._position(encode_tuple_cursor("usage", key))


def test_one_environment_is_shown_alone(records: Session, admin: lakana.Client) -> None:
    """Without the whole measured time, which is the instance's."""
    page = admin.usage.list(environment="prod")
    assert {item.environment for item in page} == {"prod"}
    assert page.measured_worker_seconds is None
    with pytest.raises(NotFound, match="nowhere"):
        admin.usage.list(environment="nowhere")


def test_a_question_that_makes_no_sense_is_refused(records: Session, admin: lakana.Client) -> None:
    """An end before the beginning, and a way to look that does not exist."""
    with pytest.raises(ValidationError, match="before it begins"):
        admin.usage.list(since=_TODAY, until=_YESTERDAY)
    with pytest.raises(ValidationError):
        admin.usage.list(by="person")


def test_only_an_administrator_may_ask_and_learns_nothing_else(
    records: Session, client: TestClient
) -> None:
    """An environment's manager and a task token get one refusal, real environment or not."""
    manager = person(client, "bob", "ADMIN", "dev")
    minted = client.post(
        "/api/v1/task-tokens",
        headers=AUTH_HEADER,
        json={
            "principal": "admin",
            "environment": "dev",
            "asset_scope": ["gold.x"],
            "ttl_seconds": 60,
        },
    )
    task = {"Authorization": f"Bearer {minted.json()['token']}"}
    for headers in (manager, task):
        answers = [
            client.get(_URL, headers=headers, params=params)
            for params in ({}, {"environment": "dev"}, {"environment": "nowhere"})
        ]
        assert {answer.status_code for answer in answers} == {403}
        assert len({answer.json()["detail"] for answer in answers}) == 1
    assert client.get(_URL).status_code == 401


def test_the_records_have_no_place_for_a_person() -> None:
    """A new column is a decision: none may say or lead to who asked for the work."""
    tables = {name: set(Base.metadata.tables[name].columns.keys()) for name in _TABLES}
    assert tables == _TABLES


_TABLES = {
    "usage_work": {
        "id",
        "day",
        "worker_id",
        "kind",
        "environment_id",
        "repository_id",
        "name",
        "worker_seconds",
        "failed_worker_seconds",
        "cpu_seconds",
        "memory_gib_seconds",
        "bytes_read",
    },
    "usage_storage": {
        "id",
        "day",
        "kind",
        "environment_id",
        "repository_id",
        "table_id",
        "name",
        "live_bytes",
        "history_bytes",
        "bytes_written",
        "written_total",
    },
}


def test_a_persons_query_leaves_no_trace_of_them(
    client: TestClient, admin: lakana.Client, caplog: pytest.LogCaptureFixture
) -> None:
    """Their real query runs on a real worker; rows, answers and log lines know only `dev`."""
    create_environment(client, "dev")
    headers = person(client, "wilhelmina", "ANALYST", "dev")
    token = headers["Authorization"].removeprefix("Bearer ")
    asked = client.post(
        "/api/v1/environments/dev/queries", headers=headers, json={"sql": "SELECT 424242"}
    )
    query_id = asked.json()["query_id"]
    engine = client.app.state.engine
    caplog.set_level(logging.DEBUG, logger=usage_meter.__name__)
    caplog.set_level(logging.DEBUG, logger="lakana_core.usage")
    METER.start()
    try:
        with Session(engine) as session:
            principal_id = session.scalars(
                select(Principal.id).where(Principal.name == "wilhelmina")
            ).one()
            assert poll_once(session, GrantAuthorization(session), worker_id="w1")
    finally:
        METER.stop()
    assert UsageWriter(lambda: Session(engine), "w1").write_once()

    with Session(engine) as session:
        rows = [
            {column.key: getattr(row, column.key) for column in UsageWork.__table__.columns}
            for row in session.scalars(select(UsageWork))
        ]
    mine = next(row for row in rows if row["kind"] == "interactive")
    assert mine["worker_seconds"] > 0
    assert (mine["cpu_seconds"], mine["memory_gib_seconds"], mine["bytes_read"]) == (None,) * 3
    answers = [client.get(_URL, headers=AUTH_HEADER, params={"by": by}).text for by in _BY]
    lines = [r.getMessage() for r in caplog.records if "usage" in r.name]
    everything = "\n".join([repr(rows), *answers, *lines])
    assert "interactive" in everything
    for trace in (
        "wilhelmina",
        str(principal_id),
        principal_id.hex,
        query_id,
        uuid.UUID(query_id).hex,
        token,
        token.split("_")[1],
        "424242",
    ):
        assert trace not in everything


_BY = ("environment", "repository", "asset", "table")
