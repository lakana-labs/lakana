"""Needs your attention: what failed or is late, filtered by what the person may read now."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from functools import partial

import pytest
from core_test_helpers import ensure_table
from home_test_helpers import (
    check_result,
    deployed_job,
    environment,
    finished_deploy,
    finished_run,
    fired_freshness,
    grant,
    person,
    query_of,
    table_read,
)
from sqlalchemy import delete, event, func, select, update
from sqlalchemy.orm import Session

from lakana_core.audit.authorization import AuditingAuthorization
from lakana_core.audit.denial_limiter import DenialAuditLimiter
from lakana_core.auth import Action, AllowAllAuthorization, PrincipalRef, SecurableKind
from lakana_core.errors import PermissionDenied
from lakana_core.grants.authorization import GrantAuthorization
from lakana_core.grants.roles import Role
from lakana_core.grants.service import GrantService
from lakana_core.home import attention as attention_module
from lakana_core.home.attention import (
    AttentionItem,
    AttentionService,
    StoredCredentialItem,
)
from lakana_core.models import (
    AuditEvent,
    CheckOutcome,
    DeployKind,
    DeployStatus,
    Environment,
    Grant,
    JobVersion,
    QueryRunStatus,
    RecentOpen,
    RunStatus,
    SignInLink,
    StoredCredential,
    Table,
    Worker,
)
from lakana_core.runs.service import RunService

_LEASE = 60

_NOW: list[datetime] = []
"""The test's start, whole seconds, so a row's time and the expected one are the same moment."""


@pytest.fixture(autouse=True)
def _start() -> None:
    """Fix the moment `_ago` counts back from, once per test."""
    _NOW[:] = [datetime.now(UTC).replace(microsecond=0)]


def _ago(**delta: float) -> datetime:
    """Name a moment before the test's start.

    Parameters
    ----------
    **delta
        `timedelta` arguments.

    Returns
    -------
    datetime
        The start minus the delta, in UTC.
    """
    return _NOW[0] - timedelta(**delta)


@pytest.fixture
def svc(session: Session) -> AttentionService:
    """Provide the service with the server's auditing authorization.

    Parameters
    ----------
    session
        Database session.

    Returns
    -------
    AttentionService
        The service under test.
    """
    authz = AuditingAuthorization(GrantAuthorization(session), session, DenialAuditLimiter(1000))
    return AttentionService(session, authz, lease_seconds=_LEASE)


@pytest.fixture
def admin(session: Session) -> PrincipalRef:
    """Persist an administrator.

    Parameters
    ----------
    session
        Database session.

    Returns
    -------
    PrincipalRef
        Their reference.
    """
    ref = person(session, "ada")
    grant(session, ref, role=Role.ADMIN)
    return ref


@pytest.fixture
def analyst(session: Session) -> PrincipalRef:
    """Persist an analyst of `dev`.

    Parameters
    ----------
    session
        Database session.

    Returns
    -------
    PrincipalRef
        Their reference.
    """
    ref = person(session, "alice")
    grant(session, ref, role=Role.ANALYST, environment_name="dev")
    return ref


def _late(session: Session, name: str, environment_name: str = "dev") -> uuid.UUID:
    """Persist a table in `gold` whose newest freshness row fired an hour ago.

    Parameters
    ----------
    session
        Database session.
    name
        The table's name.
    environment_name
        Its environment.

    Returns
    -------
    uuid.UUID
        The table's id.
    """
    env_id, table_id = ensure_table(session, environment_name, "gold", name)
    fired_freshness(session, env_id, table_id, observed_at=_ago(hours=1))
    return table_id


def _opened(session: Session, who: PrincipalRef, dotted: str) -> None:
    """Record that a person opened a table of `dev`.

    Parameters
    ----------
    session
        Database session.
    who
        The person.
    dotted
        The table's dotted name.
    """
    session.add(
        RecentOpen(
            id=uuid.uuid4(),
            principal_id=who.id,
            kind="table",
            environment_id=environment(session, "dev"),
            ref=dotted,
            opened_at=_ago(minutes=5),
        )
    )
    session.commit()


def _worker(
    session: Session, worker_id: str, host: str, *, beat: datetime, started: datetime
) -> None:
    """Persist a worker row.

    Parameters
    ----------
    session
        Database session.
    worker_id
        Its id.
    host
        Its host.
    beat
        Its last heartbeat.
    started
        When it started.
    """
    session.add(
        Worker(id=worker_id, host=host, started_at=started, version="1.0.0", heartbeat_at=beat)
    )
    session.commit()


def _link(
    session: Session, who: PrincipalRef, *, expires: datetime, used: bool = False
) -> uuid.UUID:
    """Persist a recovery link for a person.

    Parameters
    ----------
    session
        Database session.
    who
        The person it signs in.
    expires
        When it expires.
    used
        Whether it was used.

    Returns
    -------
    uuid.UUID
        Its id.
    """
    link_id = uuid.uuid4()
    session.add(
        SignInLink(
            id=link_id,
            public_id=link_id.hex[:16],
            secret_hash="0" * 64,
            kind="recovery",
            principal_id=who.id,
            created_at=_ago(hours=2),
            expires_at=expires,
            used_at=_ago(hours=1) if used else None,
        )
    )
    session.commit()
    return link_id


def test_admin_sees_a_job_whose_newest_run_failed(
    svc: AttentionService, admin: PrincipalRef, session: Session
) -> None:
    repo, version = deployed_job(session, "dev", "shop", "nightly")
    run = finished_run(
        session, repo, version, job="nightly", status=RunStatus.FAILED, finished_at=_ago(hours=1)
    )
    whole = finished_run(
        session, repo, version, job=None, status=RunStatus.FAILED, finished_at=_ago(hours=2)
    )
    items, next_cursor = svc.for_caller(admin)
    assert items == [
        AttentionItem("run_failed", "dev", "nightly", str(run.id), _ago(hours=1)),
        AttentionItem("run_failed", "dev", "shop", str(whole.id), _ago(hours=2)),
    ]
    assert next_cursor is None


def test_a_failed_run_followed_by_a_success_is_not_listed(
    svc: AttentionService, admin: PrincipalRef, session: Session
) -> None:
    repo, version = deployed_job(session, "dev", "shop", "nightly")
    finished_run(
        session, repo, version, job="nightly", status=RunStatus.FAILED, finished_at=_ago(hours=2)
    )
    finished_run(
        session, repo, version, job="nightly", status=RunStatus.SUCCEEDED, finished_at=_ago(hours=1)
    )
    finished_run(
        session, repo, version, job="weekly", status=RunStatus.FAILED, finished_at=_ago(days=8)
    )
    assert svc.for_caller(admin) == ([], None)


def test_a_reader_of_the_environment_sees_its_failed_jobs(
    svc: AttentionService, session: Session
) -> None:
    reader = person(session, "rita")
    grant(session, reader, action=Action.READ_ENVIRONMENT, environment_name="dev")
    repo, version = deployed_job(session, "dev", "shop", "nightly")
    run = finished_run(
        session, repo, version, job="nightly", status=RunStatus.FAILED, finished_at=_ago(hours=1)
    )
    other, elsewhere = deployed_job(session, "prod", "books", "nightly")
    finished_run(
        session, other, elsewhere, job="nightly", status=RunStatus.FAILED, finished_at=_ago(hours=1)
    )
    assert svc.for_caller(reader) == (
        [AttentionItem("run_failed", "dev", "nightly", str(run.id), _ago(hours=1))],
        None,
    )


def test_home_and_the_failed_list_agree_for_a_reader_of_one_environment(
    svc: AttentionService, session: Session
) -> None:
    reader = person(session, "rita")
    grant(session, reader, action=Action.READ_ENVIRONMENT, environment_name="dev")
    for env in ("dev", "prod", "test"):
        repo, version = deployed_job(session, env, f"shop_{env}", "nightly")
        for job, hours in (("nightly", 1), (None, 2)):
            finished_run(
                session,
                repo,
                version,
                job=job,
                status=RunStatus.FAILED,
                finished_at=_ago(hours=hours),
            )
    runs = RunService(session, GrantAuthorization(session))
    listed, next_cursor = runs.failed_page(reader)
    home = [item for item in svc.for_caller(reader)[0] if item.kind == "run_failed"]
    assert [item.ref for item in home] == [str(row.run.id) for row in listed]
    assert {row.run.environment for row in listed} == {"dev"}
    assert [item.title for item in home] == ["nightly", "shop_dev"]
    assert next_cursor is None
    with pytest.raises(PermissionDenied):
        runs.failed_page(reader, environment="prod")


def test_admin_sees_late_tables_open_recovery_links_and_lost_workers(
    svc: AttentionService, admin: PrincipalRef, session: Session
) -> None:
    late = _late(session, "sales")
    env_id, on_time = ensure_table(session, "dev", "gold", "stock")
    fired_freshness(session, env_id, on_time, observed_at=_ago(hours=3))
    fired_freshness(session, env_id, on_time, state="ok", observed_at=_ago(hours=2))
    carol = person(session, "carol")
    open_link = _link(session, carol, expires=_ago(hours=-1))
    _link(session, carol, expires=_ago(hours=1))
    _link(session, carol, expires=_ago(hours=-1), used=True)
    unbound = _link(session, carol, expires=_ago(hours=-1))
    session.execute(update(SignInLink).where(SignInLink.id == unbound).values(principal_id=None))
    session.commit()
    _worker(session, "w-lost", "db-1", beat=_ago(minutes=10), started=_ago(days=1))
    _worker(session, "w-alive", "db-2", beat=_ago(seconds=1), started=_ago(minutes=5))
    _worker(session, "w-old", "db-2", beat=_ago(minutes=20), started=_ago(days=2))
    items, _ = svc.for_caller(admin)
    assert late
    assert items == [
        AttentionItem("worker_lost", None, "db-1", "w-lost", _ago(minutes=10)),
        AttentionItem("table_late", "dev", "gold.sales", "gold.sales", _ago(hours=1)),
        AttentionItem("recovery_link_open", None, "carol", str(open_link), _ago(hours=2)),
    ]


def test_admin_sees_the_newest_failed_or_errored_result_of_each_check(
    svc: AttentionService, admin: PrincipalRef, session: Session
) -> None:
    _, table_id = ensure_table(session, "dev", "gold", "sales")
    repo, version = deployed_job(session, "dev", "shop", "nightly")
    run = finished_run(
        session, repo, version, job="nightly", status=RunStatus.SUCCEEDED, finished_at=_ago(hours=1)
    )
    failed = "gold.sales/not_null_id"
    check_result(
        session, run, table_id, name=failed, outcome=CheckOutcome.FAILED, finished_at=_ago(hours=1)
    )
    check_result(
        session,
        run,
        None,
        name="gold.gone/unique_id",
        outcome=CheckOutcome.ERRORED,
        finished_at=_ago(hours=2),
        error="boom",
    )
    fixed = "gold.sales/unique_id"
    earlier = finished_run(
        session, repo, version, job="nightly", status=RunStatus.SUCCEEDED, finished_at=_ago(hours=3)
    )
    check_result(
        session,
        earlier,
        table_id,
        name=fixed,
        outcome=CheckOutcome.FAILED,
        finished_at=_ago(hours=3),
    )
    check_result(
        session, run, table_id, name=fixed, outcome=CheckOutcome.PASSED, finished_at=_ago(hours=1)
    )
    items, _ = svc.for_caller(admin)
    assert items == [
        AttentionItem("check_failed", "dev", failed, str(run.id), _ago(hours=1)),
        AttentionItem("check_failed", "dev", "gold.gone/unique_id", str(run.id), _ago(hours=2)),
    ]


def test_reader_sees_only_tables_they_read_or_opened(
    svc: AttentionService, analyst: PrincipalRef, session: Session
) -> None:
    read = _late(session, "sales")
    _late(session, "stock")
    other = _late(session, "other")
    table_read(session, analyst, read, _ago(days=1))
    table_read(session, analyst, other, _ago(days=9))
    _opened(session, analyst, "gold.stock")
    _opened(session, analyst, "not-a-dotted-name")
    _opened(session, analyst, "gold.missing")
    repo, version = deployed_job(session, "dev", "shop", "nightly")
    run = finished_run(
        session, repo, version, job="nightly", status=RunStatus.FAILED, finished_at=_ago(hours=2)
    )
    check_result(
        session,
        run,
        read,
        name="gold.sales/not_null_id",
        outcome=CheckOutcome.FAILED,
        finished_at=_ago(hours=2),
    )
    check_result(
        session,
        run,
        other,
        name="gold.other/not_null_id",
        outcome=CheckOutcome.FAILED,
        finished_at=_ago(hours=2),
    )
    items, _ = svc.for_caller(analyst)
    assert sorted((item.kind, item.title) for item in items) == [
        ("check_failed", "gold.sales/not_null_id"),
        ("run_failed", "nightly"),
        ("table_late", "gold.sales"),
        ("table_late", "gold.stock"),
    ]


def test_attention_drops_a_table_the_person_can_no_longer_read(
    svc: AttentionService, analyst: PrincipalRef, session: Session
) -> None:
    sales = _late(session, "sales")
    stock = _late(session, "stock")
    table_read(session, analyst, sales, _ago(hours=5))
    table_read(session, analyst, stock, _ago(hours=5))
    assert len(svc.for_caller(analyst)[0]) == 2
    session.execute(delete(Table).where(Table.id == stock))
    session.commit()
    assert [item.ref for item in svc.for_caller(analyst)[0]] == ["gold.sales"]
    session.execute(
        update(Grant).where(Grant.principal_id == analyst.id).values(revoked_at=datetime.now(UTC))
    )
    session.commit()
    assert svc.for_caller(analyst) == ([], None)


def test_reader_sees_no_check_without_reading_the_environment(
    svc: AttentionService, session: Session
) -> None:
    reader = person(session, "rita")
    grant(session, reader, action=Action.READ_TABLE, environment_name="dev")
    sales = _late(session, "sales")
    table_read(session, reader, sales, _ago(hours=5))
    repo, version = deployed_job(session, "dev", "shop", "nightly")
    run = finished_run(
        session, repo, version, job="nightly", status=RunStatus.FAILED, finished_at=_ago(hours=2)
    )
    check_result(
        session,
        run,
        sales,
        name="gold.sales/not_null_id",
        outcome=CheckOutcome.FAILED,
        finished_at=_ago(hours=2),
    )
    assert [item.kind for item in svc.for_caller(reader)[0]] == ["table_late"]


def test_reader_sees_no_reference_check_whose_target_they_may_not_read(
    svc: AttentionService, admin: PrincipalRef, session: Session
) -> None:
    reader = person(session, "tom")
    sales = _late(session, "sales")
    grants = GrantService(session, AllowAllAuthorization())
    grants.grant(
        admin,
        principal="tom",
        action=Action.READ_ENVIRONMENT,
        kind=SecurableKind.ENVIRONMENT,
        environment="dev",
    )
    grants.grant(
        admin,
        principal="tom",
        role=Role.VIEWER,
        kind=SecurableKind.TABLE,
        environment="dev",
        namespace="gold",
        table="sales",
    )
    table_read(session, reader, sales, _ago(hours=5))
    repo, version = deployed_job(session, "dev", "shop", "nightly")
    run = finished_run(
        session, repo, version, job="nightly", status=RunStatus.FAILED, finished_at=_ago(hours=2)
    )
    for name, generated in (("gold.sales/ref_store_id", True), ("gold.sales/positive", False)):
        check_result(
            session,
            run,
            sales,
            name=name,
            outcome=CheckOutcome.FAILED,
            finished_at=_ago(hours=2),
            generated=generated,
        )
    assert sorted((item.kind, item.title) for item in svc.for_caller(reader)[0]) == [
        ("check_failed", "gold.sales/positive"),
        ("run_failed", "nightly"),
        ("table_late", "gold.sales"),
    ]


def test_reader_sees_their_own_failed_queries_not_others(
    svc: AttentionService, analyst: PrincipalRef, session: Session
) -> None:
    own = query_of(session, analyst, status=QueryRunStatus.FAILED)
    query_of(session, analyst, status=QueryRunStatus.SUCCEEDED)
    query_of(session, person(session, "bob"), status=QueryRunStatus.FAILED)
    repo, version = deployed_job(session, "dev", "shop", "nightly")
    pipeline = finished_run(
        session, repo, version, job="nightly", status=RunStatus.FAILED, finished_at=_ago(hours=1)
    )
    query_of(session, analyst, status=QueryRunStatus.FAILED, pipeline=pipeline)
    query_of(session, analyst, "prod", status=QueryRunStatus.FAILED)
    query_of(session, analyst, "prod", status=QueryRunStatus.FAILED)
    items, _ = svc.for_caller(analyst)
    assert [(item.kind, item.environment, item.title, item.ref) for item in items] == [
        ("query_failed", "dev", f"Query {str(own.id)[:8]}", str(own.id)),
        ("run_failed", "dev", "nightly", str(pipeline.id)),
    ]


def test_attention_hides_rows_of_a_deleted_environment(
    svc: AttentionService, admin: PrincipalRef, session: Session
) -> None:
    repo, version = deployed_job(session, "dev", "shop", "nightly")
    finished_run(
        session, repo, version, job="nightly", status=RunStatus.FAILED, finished_at=_ago(hours=1)
    )
    _late(session, "sales")
    session.execute(update(Environment).values(deleted_at=datetime.now(UTC)))
    session.commit()
    assert svc.for_caller(admin) == ([], None)


def test_attention_writes_no_audit_event(
    svc: AttentionService, analyst: PrincipalRef, admin: PrincipalRef, session: Session
) -> None:
    sales = _late(session, "sales")
    _late(session, "secret", environment_name="prod")
    table_read(session, analyst, sales, _ago(hours=1))
    query_of(session, analyst, "prod", status=QueryRunStatus.FAILED)
    before = session.execute(select(func.count()).select_from(AuditEvent)).scalar()
    svc.for_caller(analyst)
    svc.for_caller(admin)
    assert session.execute(select(func.count()).select_from(AuditEvent)).scalar() == before


def test_attention_titles_carry_no_values_or_sql(
    svc: AttentionService, admin: PrincipalRef, analyst: PrincipalRef, session: Session
) -> None:
    _, table_id = ensure_table(session, "dev", "gold", "sales")
    repo, version = deployed_job(session, "dev", "shop", "nightly")
    run = finished_run(
        session,
        repo,
        version,
        job="nightly",
        status=RunStatus.FAILED,
        finished_at=_ago(hours=1),
        error_message="value 4711 is not allowed",
    )
    check_result(
        session,
        run,
        table_id,
        name="gold.sales/no_negative",
        outcome=CheckOutcome.ERRORED,
        finished_at=_ago(hours=1),
        error="row with 4711",
    )
    table_read(session, analyst, table_id, _ago(hours=1))
    failed = query_of(session, analyst, status=QueryRunStatus.FAILED)
    failed.sql_text = "SELECT 4711"
    failed.error_message = "4711 is wrong"
    session.commit()
    shown = [*svc.for_caller(admin)[0], *svc.for_caller(analyst)[0]]
    assert {item.kind for item in shown} == {"run_failed", "check_failed", "query_failed"}
    assert not [item for item in shown if "4711" in item.title + item.ref]


def test_the_list_pages_newest_first_and_keeps_its_place_when_a_row_goes(
    svc: AttentionService, admin: PrincipalRef, session: Session
) -> None:
    repo, version = deployed_job(session, "dev", "shop", "nightly")
    runs = [
        finished_run(
            session,
            repo,
            version,
            job=f"job{minute}",
            status=RunStatus.FAILED,
            finished_at=_ago(minutes=minute + 1),
        )
        for minute in range(5)
    ]
    first, cursor = svc.for_caller(admin, limit=2)
    assert [item.title for item in first] == ["job0", "job1"]
    session.delete(runs[1])
    session.commit()
    second, cursor = svc.for_caller(admin, limit=2, cursor=cursor)
    assert [item.title for item in second] == ["job2", "job3"]
    third, cursor = svc.for_caller(admin, limit=2, cursor=cursor)
    assert ([item.title for item in third], cursor) == (["job4"], None)


def test_admin_sees_their_own_failed_queries(
    svc: AttentionService, admin: PrincipalRef, analyst: PrincipalRef, session: Session
) -> None:
    own = query_of(session, admin, status=QueryRunStatus.FAILED)
    query_of(session, analyst, status=QueryRunStatus.FAILED)
    items, _ = svc.for_caller(admin)
    assert [(item.kind, item.ref) for item in items] == [("query_failed", str(own.id))]


def _table_grants(session: Session, admin: PrincipalRef, name: str, tables: list[str]) -> None:
    """Let a person read the environment `dev` and only these tables of `gold`.

    Parameters
    ----------
    session
        Database session.
    admin
        Who grants.
    name
        The person's name.
    tables
        The tables they may read.
    """
    grants = GrantService(session, AllowAllAuthorization())
    grants.grant(
        admin,
        principal=name,
        action=Action.READ_ENVIRONMENT,
        kind=SecurableKind.ENVIRONMENT,
        environment="dev",
    )
    for table in tables:
        grants.grant(
            admin,
            principal=name,
            role=Role.VIEWER,
            kind=SecurableKind.TABLE,
            environment="dev",
            namespace="gold",
            table=table,
        )


def test_attention_drops_the_rows_of_one_table_whose_right_was_revoked(
    svc: AttentionService, admin: PrincipalRef, session: Session
) -> None:
    reader = person(session, "tess")
    repo, version = deployed_job(session, "dev", "shop", "nightly")
    run = finished_run(
        session, repo, version, job="nightly", status=RunStatus.FAILED, finished_at=_ago(hours=2)
    )
    for name in ("sales", "stock"):
        table_id = _late(session, name)
        table_read(session, reader, table_id, _ago(hours=5))
        check_result(
            session,
            run,
            table_id,
            name=f"gold.{name}/not_null_id",
            outcome=CheckOutcome.FAILED,
            finished_at=_ago(hours=2),
        )
    _table_grants(session, admin, "tess", ["sales", "stock"])
    assert len(svc.for_caller(reader)[0]) == 5
    session.execute(
        update(Grant)
        .where(Grant.principal_id == reader.id, Grant.table == "stock")
        .values(revoked_at=datetime.now(UTC))
    )
    session.commit()
    assert sorted((item.kind, item.title) for item in svc.for_caller(reader)[0]) == [
        ("check_failed", "gold.sales/not_null_id"),
        ("run_failed", "nightly"),
        ("table_late", "gold.sales"),
    ]


def _statements(session: Session, ask: Callable[[], object]) -> int:
    """Count the SQL statements a call issues.

    Parameters
    ----------
    session
        Database session.
    ask
        The call.

    Returns
    -------
    int
        The statements that reached the database.
    """
    seen: list[object] = []

    def count(*args: object) -> None:
        """Note one statement.

        Parameters
        ----------
        *args
            What SQLAlchemy passes.
        """
        seen.append(args)

    engine = session.get_bind()
    event.listen(engine, "before_cursor_execute", count)
    try:
        ask()
    finally:
        event.remove(engine, "before_cursor_execute", count)
    return len(seen)


def test_a_readers_attention_costs_the_same_for_five_tables_or_forty(session: Session) -> None:
    """The failed-runs rule adds a fixed number of statements, whatever the reader reads."""
    repo, version = deployed_job(session, "dev", "shop", "nightly")
    finished_run(
        session, repo, version, job="nightly", status=RunStatus.FAILED, finished_at=_ago(hours=1)
    )
    counts = []
    for many in (5, 40):
        reader = person(session, f"reader{many}")
        grant(session, reader, role=Role.ANALYST, environment_name="dev")
        for number in range(many):
            _, table_id = ensure_table(session, "dev", "gold", f"t{many}_{number}")
            table_read(session, reader, table_id, _ago(hours=1))
        for number in range(3):
            ensure_table(session, "dev", "gold", f"o{number}")
            _opened(session, reader, f"gold.o{number}")
        fresh = AttentionService(session, GrantAuthorization(session), lease_seconds=_LEASE)
        counts.append(_statements(session, partial(fresh.for_caller, reader)))
    assert counts[0] == counts[1]


def test_a_table_late_for_long_is_not_pushed_out_by_tables_that_recovered(
    svc: AttentionService, admin: PrincipalRef, session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(attention_module, "CANDIDATE_LIMIT", 1)
    env_id, late = ensure_table(session, "dev", "gold", "sales")
    fired_freshness(session, env_id, late, observed_at=_ago(days=30))
    _, recovered = ensure_table(session, "dev", "gold", "stock")
    fired_freshness(session, env_id, recovered, observed_at=_ago(days=2))
    fired_freshness(session, env_id, recovered, state="ok", observed_at=_ago(days=1))
    assert [item.ref for item in svc.for_caller(admin)[0]] == ["gold.sales"]


def test_attention_lists_the_newest_open_recovery_links(
    svc: AttentionService, admin: PrincipalRef, session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(attention_module, "CANDIDATE_LIMIT", 1)
    carol = person(session, "carol")
    older = _link(session, carol, expires=_ago(hours=-1))
    newer = _link(session, carol, expires=_ago(hours=-1))
    session.execute(
        update(SignInLink).where(SignInLink.id == older).values(created_at=_ago(hours=3))
    )
    session.commit()
    assert [item.ref for item in svc.for_caller(admin)[0]] == [str(newer)]


def test_repeated_failures_of_a_job_are_one_row_with_their_count(
    svc: AttentionService, admin: PrincipalRef, session: Session
) -> None:
    repo, version = deployed_job(session, "dev", "shop", "nightly_ranking")
    for hours, status in ((50, RunStatus.FAILED), (40, RunStatus.SUCCEEDED)):
        finished_run(
            session,
            repo,
            version,
            job="nightly_ranking",
            status=status,
            finished_at=_ago(hours=hours),
        )
    for hours in (30, 20):
        finished_run(
            session,
            repo,
            version,
            job="nightly_ranking",
            status=RunStatus.FAILED,
            finished_at=_ago(hours=hours),
        )
    newest = finished_run(
        session,
        repo,
        version,
        job="nightly_ranking",
        status=RunStatus.FAILED,
        finished_at=_ago(hours=10),
    )
    items, _ = svc.for_caller(admin)
    assert items == [
        AttentionItem(
            "run_failed",
            "dev",
            "nightly_ranking",
            str(newest.id),
            _ago(hours=10),
            count=3,
            since=_ago(hours=30),
        )
    ]


def test_a_failure_streak_counts_only_within_the_window(
    svc: AttentionService, admin: PrincipalRef, session: Session
) -> None:
    repo, version = deployed_job(session, "dev", "shop", "nightly")
    for days in (9, 8):
        finished_run(
            session,
            repo,
            version,
            job="nightly",
            status=RunStatus.FAILED,
            finished_at=_ago(days=days),
        )
    newest = finished_run(
        session, repo, version, job="nightly", status=RunStatus.FAILED, finished_at=_ago(hours=1)
    )
    items, _ = svc.for_caller(admin)
    assert [(item.ref, item.count, item.since) for item in items] == [(str(newest.id), 1, None)]


def test_a_failed_deploy_is_a_row_that_names_its_repository_and_deploy(
    svc: AttentionService, admin: PrincipalRef, session: Session
) -> None:
    repo, version = deployed_job(session, "prod", "analytics", "nightly")
    finished_deploy(session, repo, version, status=DeployStatus.SUCCEEDED, finished_at=_ago(days=2))
    finished_deploy(session, repo, version, status=DeployStatus.FAILED, finished_at=_ago(hours=5))
    newest = finished_deploy(
        session, repo, version, status=DeployStatus.FAILED, finished_at=_ago(hours=3)
    )
    finished_deploy(
        session,
        repo,
        version,
        status=DeployStatus.SUCCEEDED,
        finished_at=_ago(hours=1),
        kind=DeployKind.DRY_RUN,
    )
    items, _ = svc.for_caller(admin)
    assert items == [
        AttentionItem(
            "deploy_failed",
            "prod",
            "analytics",
            str(newest.id),
            _ago(hours=3),
            count=2,
            since=_ago(hours=5),
        )
    ]


def test_a_deploy_that_succeeded_after_a_failure_hides_it(
    svc: AttentionService, admin: PrincipalRef, session: Session
) -> None:
    repo, version = deployed_job(session, "dev", "shop", "nightly")
    finished_deploy(session, repo, version, status=DeployStatus.FAILED, finished_at=_ago(hours=3))
    finished_deploy(
        session,
        repo,
        version,
        status=DeployStatus.SUCCEEDED,
        finished_at=_ago(hours=1),
        kind=DeployKind.ROLLBACK,
    )
    old, elsewhere = deployed_job(session, "prod", "books", "nightly")
    finished_deploy(session, old, elsewhere, status=DeployStatus.FAILED, finished_at=_ago(days=8))
    dry, preview = deployed_job(session, "test", "maps", "nightly")
    finished_deploy(
        session,
        dry,
        preview,
        status=DeployStatus.FAILED,
        finished_at=_ago(hours=1),
        kind=DeployKind.DRY_RUN,
    )
    assert svc.for_caller(admin) == ([], None)


def test_a_reader_sees_failed_deploys_only_where_they_may_read_the_environment(
    svc: AttentionService, session: Session
) -> None:
    reader = person(session, "rita")
    grant(session, reader, action=Action.READ_ENVIRONMENT, environment_name="dev")
    repo, version = deployed_job(session, "dev", "shop", "nightly")
    seen = finished_deploy(
        session, repo, version, status=DeployStatus.FAILED, finished_at=_ago(hours=1)
    )
    other, elsewhere = deployed_job(session, "prod", "analytics", "nightly")
    finished_deploy(
        session, other, elsewhere, status=DeployStatus.FAILED, finished_at=_ago(hours=1)
    )
    assert svc.for_caller(reader) == (
        [AttentionItem("deploy_failed", "dev", "shop", str(seen.id), _ago(hours=1))],
        None,
    )


def test_repeated_failures_of_a_check_are_one_row_with_their_count(
    svc: AttentionService, admin: PrincipalRef, session: Session
) -> None:
    _, table_id = ensure_table(session, "dev", "gold", "station_ranking")
    repo, version = deployed_job(session, "dev", "shop", "nightly")
    name = "gold.station_ranking/not_null_station_id"
    newest = None
    for hours, outcome in (
        (9, CheckOutcome.PASSED),
        (6, CheckOutcome.FAILED),
        (3, CheckOutcome.ERRORED),
        (1, CheckOutcome.FAILED),
    ):
        run = finished_run(
            session,
            repo,
            version,
            job="nightly",
            status=RunStatus.SUCCEEDED,
            finished_at=_ago(hours=hours),
        )
        check_result(
            session, run, table_id, name=name, outcome=outcome, finished_at=_ago(hours=hours)
        )
        newest = run
    assert newest is not None
    items, _ = svc.for_caller(admin)
    assert items == [
        AttentionItem(
            "check_failed", "dev", name, str(newest.id), _ago(hours=1), count=3, since=_ago(hours=6)
        )
    ]


def test_two_jobs_of_one_repository_count_their_own_failures(
    svc: AttentionService, admin: PrincipalRef, session: Session
) -> None:
    """The streaks of objects that share a partition prefix never mix."""
    repo, version = deployed_job(session, "dev", "shop", "nightly_ranking")
    plan = (
        ("nightly_ranking", RunStatus.FAILED, 30),
        ("hourly_stock", RunStatus.FAILED, 25),
        ("nightly_ranking", RunStatus.FAILED, 20),
        ("hourly_stock", RunStatus.SUCCEEDED, 15),
        (None, RunStatus.FAILED, 12),
        ("nightly_ranking", RunStatus.FAILED, 10),
        ("hourly_stock", RunStatus.FAILED, 5),
    )
    runs = {}
    for job, status, hours in plan:
        runs[job] = finished_run(
            session, repo, version, job=job, status=status, finished_at=_ago(hours=hours)
        )
    items, _ = svc.for_caller(admin)
    assert items == [
        AttentionItem(
            "run_failed", "dev", "hourly_stock", str(runs["hourly_stock"].id), _ago(hours=5)
        ),
        AttentionItem(
            "run_failed",
            "dev",
            "nightly_ranking",
            str(runs["nightly_ranking"].id),
            _ago(hours=10),
            count=3,
            since=_ago(hours=30),
        ),
        AttentionItem("run_failed", "dev", "shop", str(runs[None].id), _ago(hours=12)),
    ]


def _stored(session: Session, version: JobVersion, found_at: datetime, line: int = 3) -> None:
    """Record a line the upgrade's credential scan found in a version.

    Parameters
    ----------
    session
        Database session; commits.
    version
        The version.
    found_at
        When the scan found it.
    line
        The line.
    """
    session.add(
        StoredCredential(
            job_version_id=version.id,
            environment_id=version.environment_id,
            path="assets/gold/f.sql",
            line=line,
            rule="aws-access-token",
            found_at=found_at,
        )
    )
    session.commit()


def test_a_stored_credential_is_one_row_per_line_with_its_newest_version(
    svc: AttentionService, admin: PrincipalRef, session: Session
) -> None:
    """Versions that hold the same line are one row; a line marked rotated is gone, however old."""
    repo, older = deployed_job(session, "prod", "analytics", "nightly")
    older.created_at = _ago(days=1)
    newer = JobVersion(
        id=uuid.uuid4(),
        repository_id=repo.id,
        environment_id=older.environment_id,
        commit_sha="c" * 40,
        manifest_json={},
        code_uri="file:///c.tar.gz",
        code_sha256="0" * 64,
        created_at=_ago(hours=1),
    )
    session.add(newer)
    session.commit()
    for version in (older, newer):
        _stored(session, version, _ago(hours=2))
    _stored(session, older, _ago(days=31), line=9)
    rotated = session.scalars(select(StoredCredential).where(StoredCredential.line == 9)).one()
    rotated.rotated_at = _ago(days=1)
    session.commit()
    newest = session.scalars(
        select(StoredCredential).where(StoredCredential.job_version_id == newer.id)
    ).one()
    items, _ = svc.for_caller(admin)
    assert items == [
        AttentionItem(
            "credential_stored",
            "prod",
            "assets/gold/f.sql",
            str(newer.id),
            _ago(hours=2),
            stored=StoredCredentialItem(
                str(newest.id),
                "analytics",
                "assets/gold/f.sql",
                3,
                "aws-access-token",
                "c" * 40,
                2,
                ("rotate",),
            ),
        )
    ]


def test_a_reader_sees_stored_credentials_only_where_they_may_read_the_environment(
    svc: AttentionService, session: Session
) -> None:
    reader = person(session, "rita")
    grant(session, reader, action=Action.READ_ENVIRONMENT, environment_name="dev")
    _, seen = deployed_job(session, "dev", "shop", "nightly")
    _, hidden = deployed_job(session, "prod", "analytics", "nightly")
    _stored(session, seen, _ago(hours=1))
    _stored(session, hidden, _ago(hours=1))
    items, _ = svc.for_caller(reader)
    assert [(item.kind, item.environment, item.ref) for item in items] == [
        ("credential_stored", "dev", str(seen.id))
    ]
    assert items[0].stored is not None
    assert items[0].stored.actions == ()
    nobody = person(session, "nora")
    assert svc.for_caller(nobody) == ([], None)


def test_admin_sees_each_name_to_rename_with_its_command(
    svc: AttentionService, admin: PrincipalRef, analyst: PrincipalRef, session: Session
) -> None:
    """A name with a dot inside one part is listed for an administrator only, found on read."""
    ensure_table(session, "dev", "le.gacy", "t")
    ensure_table(session, "dev", "gold", "a.b")

    items, _ = svc.for_caller(admin)
    others, _ = svc.for_caller(analyst)

    legacy = [item for item in items if item.kind == "legacy_name"]
    assert [(item.environment, item.title, item.ref, item.command) for item in legacy] == [
        (
            "dev",
            "gold.a.b",
            "gold.a.b",
            "lakana table rename --parts gold a.b --to a_b --env dev",
        ),
        ("dev", "le.gacy", "le.gacy", "lakana ns rename --parts le.gacy --to le_gacy --env dev"),
    ]
    assert all(item.at >= _NOW[0] for item in legacy)
    assert not [item for item in others if item.kind == "legacy_name"]


def test_names_to_rename_are_paged_though_each_read_dates_them_anew(
    svc: AttentionService, admin: PrincipalRef, session: Session
) -> None:
    for name in ("a.b", "c.d", "e.f"):
        ensure_table(session, "dev", "gold", name)
    seen: list[str] = []
    cursor = None
    while True:
        page, cursor = svc.for_caller(admin, limit=1, cursor=cursor)
        seen += [item.title for item in page]
        if cursor is None:
            break
    assert seen == ["gold.a.b", "gold.c.d", "gold.e.f"]
