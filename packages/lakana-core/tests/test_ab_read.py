"""Reading a model's A/B tests: the tests, every change, and the group sizes of each run."""

from __future__ import annotations

import base64
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta

import pytest
from core_test_helpers import ensure_table
from sqlalchemy import select
from sqlalchemy.orm import Session
from test_ab_tests import _changed, _deploy, _test, _versions
from test_ml_pointer_reads import _REF, _service
from test_ml_pointers import _grant_model
from test_projects_deploys import _read_environment_only, _repo, env

from lakana_core.ab.read import RUNS_KIND, AbTestStatus, _newest_sizes, _Tables
from lakana_core.ab.tests import next_sizes_seq
from lakana_core.auth import PrincipalRef
from lakana_core.errors import CursorInvalidError, NotFoundError, PermissionDenied, ValidationError
from lakana_core.grants.authorization import GrantAuthorization
from lakana_core.identifiers import NamespacePath, TableRef
from lakana_core.ml.service import MlModelService
from lakana_core.models import MlAbTest, MlAbTestRun
from lakana_core.pagination import encode_tuple_cursor

__all__ = ["env"]  # the fixture, imported for the tests below

_MODEL = "gold.m"
_T0 = datetime(2026, 12, 7, 12, tzinfo=UTC)


def _sizes(
    session: Session,
    table: str,
    arms: Mapping[str, tuple[int, int]],
    recorded_at: datetime,
    *,
    period: MlAbTest | None = None,
    ids: tuple[uuid.UUID, uuid.UUID] | None = None,
) -> uuid.UUID:
    """Store the group sizes one scoring run reported, as the worker does.

    Parameters
    ----------
    session
        Database session; committed here.
    table
        The prediction table's dotted name; created when missing.
    arms
        Arm → (entities, rows).
    recorded_at
        When the worker recorded the attempt.
    period
        The test period the run saw; the newest period when `None`.
    ids
        The run's and its task run's ids; new random ones when `None`. Given, the rows' ids are
        the run's with its last bits changed per arm, so they sort as the run's id does.

    Returns
    -------
    uuid.UUID
        The run's id.
    """
    namespace, name = table.split(".")
    _, table_id = ensure_table(session, "dev", namespace, name)
    if period is None:
        period = session.scalars(select(MlAbTest).order_by(MlAbTest.seq.desc())).first()
    assert period is not None
    run_id, task_run_id = ids or (uuid.uuid4(), uuid.uuid4())
    seq = next_sizes_seq(session, period.id)
    for index, (arm, (entities, rows)) in enumerate(arms.items()):
        session.add(
            MlAbTestRun(
                # Given ids pin the row ids beside the run's, so an order by id is the same in
                # every run of the test.
                id=uuid.uuid4() if ids is None else uuid.UUID(int=run_id.int ^ index),
                ab_test_id=period.id,
                run_id=run_id,
                task_run_id=task_run_id,
                table_id=table_id,
                arm=arm,
                entities=entities,
                rows=rows,
                recorded_at=recorded_at,
                seq=seq,
            )
        )
    session.commit()
    return run_id


def _widened_ended_and_renamed(session: Session, principal: PrincipalRef) -> None:
    """Start `retention_jan` at 10 %, widen it to 20 %, then end it by starting `winter`.

    All three deploys run within one second, as they do in a fast test and as they may on a
    database whose clock has one-second resolution.

    Parameters
    ----------
    session
        Database session.
    principal
        The deployer.
    """
    _versions(session, 3, 5)
    repo = _repo(session)
    _deploy(session, principal, repo, "a" * 40, {_MODEL: _test()})
    _deploy(session, principal, repo, "b" * 40, {_MODEL: _test(share="20%")})
    _deploy(session, principal, repo, "c" * 40, {_MODEL: _test(name="winter", share="5%")})


def test_tests_are_listed_newest_first_and_filtered(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    _widened_ended_and_renamed(session, principal)
    service = _service(session)
    page = service.list_ab_tests(principal, _REF)
    assert page.next_cursor is None
    assert [(t.name, t.status, dict(t.arms)) for t in page.items] == [
        ("winter", AbTestStatus.RUNNING, {"challenger": 500}),
        ("retention_jan", AbTestStatus.ENDED, {"challenger": 2000}),
    ]
    winter, jan = page.items
    # A test starts with its first period, and keeps that start when its share changes.
    assert (jan.started_commit, jan.started_by, winter.started_commit) == (
        "a" * 40,
        principal.name,
        "c" * 40,
    )
    assert (winter.ended_at, jan.ended_at is not None) == (None, True)
    assert (winter.sizes, winter.hidden_tables) == (None, 0)
    running = service.list_ab_tests(principal, _REF, status=AbTestStatus.RUNNING)
    assert [t.name for t in running.items] == ["winter"]
    ended = service.list_ab_tests(principal, _REF, status=AbTestStatus.ENDED)
    assert [t.name for t in ended.items] == ["retention_jan"]
    first = service.list_ab_tests(principal, _REF, limit=1)
    rest = service.list_ab_tests(principal, _REF, limit=1, cursor=first.next_cursor)
    assert [t.name for t in first.items + rest.items] == ["winter", "retention_jan"]
    assert rest.next_cursor is None
    assert service.get_ab_test(principal, _REF, "retention_jan") == jan
    with pytest.raises(ValidationError):
        service.list_ab_tests(principal, _REF, limit=1001)


def test_a_test_that_is_not_there_is_not_found(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    _widened_ended_and_renamed(session, principal)
    service = _service(session)
    for call in (
        lambda: service.get_ab_test(principal, _REF, "spring"),
        lambda: service.ab_test_history(principal, _REF, "spring"),
        lambda: service.ab_test_runs(principal, _REF, "spring"),
    ):
        with pytest.raises(NotFoundError) as missing:
            call()
        assert str(missing.value) == (
            "gold.m has no A/B test `spring` in dev; `lakana model ab-test list gold.m --env dev` "
            "lists its tests."
        )
        assert missing.value.code == "ab_test_not_found"


def test_history_is_the_audit_trail_newest_first(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    """Started, widened, ended and resumed, in deploys within one second, read back in order."""
    _versions(session, 3, 5)
    repo = _repo(session)
    _deploy(session, principal, repo, "a" * 40, {_MODEL: _test()})
    _deploy(session, principal, repo, "b" * 40, {_MODEL: _test(share="20%")})
    _deploy(session, principal, repo, "c" * 40, None)
    _deploy(session, principal, repo, "d" * 40, {_MODEL: _test(share="20%")})
    service = _service(session)
    history = service.ab_test_history(principal, _REF, "retention_jan")
    assert history.next_cursor is None
    audited = [
        (e["change"], e["arms_before"], e["arms_after"], e["moved_share"], e["commit_sha"])
        for e in reversed(_changed(session))
    ]
    assert [
        (e.change.value, e.before, e.after, e.moved_share, e.commit_sha) for e in history.items
    ] == audited
    assert [e.change.value for e in history.items] == [
        "resumed",
        "ended",
        "share_changed",
        "started",
    ]
    assert {e.deployed_by for e in history.items} == {principal.name}
    pages, cursor = [], None
    while True:
        part = service.ab_test_history(principal, _REF, "retention_jan", limit=1, cursor=cursor)
        pages.extend(part.items)
        if part.next_cursor is None:
            break
        cursor = part.next_cursor
    assert pages == list(history.items)
    # A cursor of another list is refused.
    first = service.ab_test_history(principal, _REF, "retention_jan", limit=1)
    with pytest.raises(ValidationError):
        service.list_ab_tests(principal, _REF, cursor=first.next_cursor)
    (test,) = service.list_ab_tests(principal, _REF).items
    assert (test.status, test.started_commit) == (AbTestStatus.RUNNING, "a" * 40)


def test_an_ending_by_an_undeploy_has_no_commit(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    _versions(session, 3, 5)
    _deploy(session, principal, _repo(session), "a" * 40, {_MODEL: _test()})
    period = session.scalars(select(MlAbTest)).one()
    period.ended_at = period.started_at + timedelta(hours=1)
    period.ended_by = None
    session.commit()
    ended, started = _service(session).ab_test_history(principal, _REF, "retention_jan").items
    assert (ended.change.value, ended.commit_sha, ended.deployed_by) == ("ended", None, None)
    assert (ended.before, ended.after, ended.moved_share) == ({"challenger": 1000}, None, 1000)
    assert started.change.value == "started"


def test_sizes_of_a_table_the_reader_cannot_read_are_hidden_and_counted(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    _versions(session, 3, 5)
    _deploy(session, principal, _repo(session), "a" * 40, {_MODEL: _test()})
    older = _sizes(session, "gold.scores", {"champion": (90, 180), "challenger": (10, 20)}, _T0)
    later = _T0 + timedelta(hours=1)
    newest = _sizes(session, "gold.scores", {"champion": (91, 91), "challenger": (9, 9)}, later)
    _sizes(session, "gold.secret", {"champion": (5, 5)}, later + timedelta(hours=1))
    reader = _read_environment_only(session, principal, "gold.scores")
    _grant_model(session, principal)
    service = _service(session, GrantAuthorization(session))
    test = service.get_ab_test(reader, _REF, "retention_jan")
    assert test.hidden_tables == 1
    assert test.sizes is not None
    assert (test.sizes.run_id, test.sizes.recorded_at) == (newest, later)
    assert [(s.table, s.arm, s.entities, s.rows) for s in test.sizes.arms] == [
        ("gold.scores", "challenger", 9, 9),
        ("gold.scores", "champion", 91, 91),
    ]
    runs = service.ab_test_runs(reader, _REF, "retention_jan")
    assert runs.hidden_tables == 1
    assert [r.run_id for r in runs.items] == [newest, newest, older, older]
    assert {(r.table, r.arm, r.entities) for r in runs.items[:2]} == {
        ("gold.scores", "challenger", 9),
        ("gold.scores", "champion", 91),
    }
    # Whoever may read every table sees the newest run, on the other table.
    whole = _service(session).get_ab_test(principal, _REF, "retention_jan")
    assert whole.hidden_tables == 0
    assert whole.sizes is not None
    assert [(s.table, s.arm) for s in whole.sizes.arms] == [("gold.secret", "champion")]
    assert len(_service(session).ab_test_runs(principal, _REF, "retention_jan").items) == 5


def test_sizes_of_no_readable_table_are_null(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    _versions(session, 3, 5)
    _deploy(session, principal, _repo(session), "a" * 40, {_MODEL: _test()})
    _sizes(session, "gold.secret", {"champion": (5, 5)}, _T0)
    reader = _read_environment_only(session, principal)
    _grant_model(session, principal)
    service = _service(session, GrantAuthorization(session))
    (test,) = service.list_ab_tests(reader, _REF).items
    assert (test.sizes, test.hidden_tables) == (None, 1)
    runs = service.ab_test_runs(reader, _REF, "retention_jan")
    assert (runs.items, runs.next_cursor, runs.hidden_tables) == ([], None, 1)


def test_runs_are_paged_newest_first_across_periods(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    """A run recorded in the widened period comes before one of the first; equal times by id."""
    _versions(session, 3, 5)
    repo = _repo(session)
    _deploy(session, principal, repo, "a" * 40, {_MODEL: _test()})
    first_period = session.scalars(select(MlAbTest)).one()
    _deploy(session, principal, repo, "b" * 40, {_MODEL: _test(share="20%")})
    _sizes(
        session, "gold.scores", {"champion": (9, 9), "challenger": (1, 1)}, _T0, period=first_period
    )
    _sizes(
        session, "gold.scores", {"champion": (8, 8), "challenger": (2, 2)}, _T0 + timedelta(days=1)
    )
    service = _service(session)
    every = service.ab_test_runs(principal, _REF, "retention_jan").items
    later = _T0 + timedelta(days=1)
    assert [r.recorded_at for r in every] == [later, later, _T0, _T0]
    assert {r.entities for r in every[:2]} == {8, 2}
    assert {r.entities for r in every[2:]} == {9, 1}
    pages, cursor = [], None
    while True:
        part = service.ab_test_runs(principal, _REF, "retention_jan", limit=3, cursor=cursor)
        pages.extend(part.items)
        if part.next_cursor is None:
            break
        cursor = part.next_cursor
    assert pages == list(every)
    with pytest.raises(ValidationError):
        service.ab_test_history(principal, _REF, "retention_jan", cursor=cursor or "x")
    for odd in ("not-a-cursor", encode_tuple_cursor(RUNS_KIND, ("yesterday", "x", "y"))):
        with pytest.raises(ValidationError):
            service.ab_test_runs(principal, _REF, "retention_jan", cursor=odd)


def test_the_cursor_of_the_runs_names_no_row_and_no_task_run(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    """The answer hides the task run from a task's token; its cursor must not name it either."""
    _versions(session, 3, 5)
    _deploy(session, principal, _repo(session), "a" * 40, {_MODEL: _test()})
    for hour in range(3):
        at = _T0 + timedelta(hours=hour)
        _sizes(session, "gold.scores", {"champion": (9, 9), "challenger": (hour + 1, 1)}, at)
    service = _service(session)
    first = service.ab_test_runs(principal, _REF, "retention_jan", limit=3)
    assert first.next_cursor is not None
    text = base64.urlsafe_b64decode(first.next_cursor + "==").decode()
    for row in session.scalars(select(MlAbTestRun)):
        for hidden in (row.id, row.task_run_id, row.ab_test_id):
            assert str(hidden) not in text and hidden.hex not in text


def test_the_runs_go_on_exactly_after_the_last_row_or_say_to_start_again(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    """Recordings of one second page in recorded order; a page never skips rows in silence."""
    _versions(session, 3, 5)
    _deploy(session, principal, _repo(session), "a" * 40, {_MODEL: _test()})
    # The last one recorded has the earliest time, as after two workers waited for one lock.
    for n, at in enumerate((_T0, _T0, _T0, _T0 - timedelta(seconds=5)), start=1):
        _sizes(session, "gold.scores" if n != 3 else "gold.other", {"champion": (n, n)}, at)
    service = _service(session)
    every = service.ab_test_runs(principal, _REF, "retention_jan")
    assert [row.entities for row in every.items] == [4, 3, 2, 1]
    cursors: list[str] = []
    walked: list[int] = []
    cursor: str | None = None
    while cursor is not None or not walked:
        page = service.ab_test_runs(principal, _REF, "retention_jan", limit=1, cursor=cursor)
        walked += [row.entities for row in page.items]
        cursor = page.next_cursor
        cursors += [cursor] if cursor else []
    assert walked == [4, 3, 2, 1]

    # The second page ended with `gold.other`: hidden from one reader, then deleted for all.
    def refusal(who: PrincipalRef, reads: MlModelService) -> str:
        """Ask for the page after `gold.other`.

        Parameters
        ----------
        who
            The reader.
        reads
            The service under its rights.

        Returns
        -------
        str
            The refusal's text.
        """
        with pytest.raises(CursorInvalidError) as caught:
            reads.ab_test_runs(who, _REF, "retention_jan", limit=1, cursor=cursors[1])
        return str(caught.value)

    reader = _read_environment_only(session, principal, "gold.m", "gold.scores")
    limited = _service(session, GrantAuthorization(session))
    assert [r.entities for r in limited.ab_test_runs(reader, _REF, "retention_jan").items] == [
        4,
        2,
        1,
    ]
    hidden = refusal(reader, limited)
    session.delete(session.scalars(select(MlAbTestRun).where(MlAbTestRun.entities == 3)).one())
    session.commit()
    assert refusal(principal, service) == hidden
    assert "Start the listing again without `cursor`" in hidden


def test_a_reader_without_read_gets_the_same_answer_for_missing_and_existing(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    _versions(session, 3, 5)
    _deploy(session, principal, _repo(session), "a" * 40, {_MODEL: _test()})
    reader = _read_environment_only(session, principal)
    service = _service(session, GrantAuthorization(session))
    ghost = TableRef("dev", NamespacePath.from_parts(["gold"]), "ghost")
    for call in (
        lambda ref: service.list_ab_tests(reader, ref),
        lambda ref: service.get_ab_test(reader, ref, "retention_jan"),
        lambda ref: service.get_ab_test(reader, ref, "spring"),
        lambda ref: service.ab_test_history(reader, ref, "retention_jan"),
        lambda ref: service.ab_test_runs(reader, ref, "retention_jan"),
    ):
        with pytest.raises(PermissionDenied) as real:
            call(_REF)
        with pytest.raises(PermissionDenied) as missing:
            call(ghost)
        assert str(real.value).replace("gold.m", "x") == str(missing.value).replace(
            "gold.ghost", "x"
        )


def test_runs_recorded_in_one_second_keep_the_order_they_were_recorded_in(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    """Two runs at one `recorded_at`, the older with the larger ids: the later one is newest."""
    _versions(session, 3, 5)
    _deploy(session, principal, _repo(session), "a" * 40, {_MODEL: _test()})
    high, low = uuid.UUID("f" * 32), uuid.UUID("0" * 32)
    older = _sizes(
        session, "gold.scores", {"champion": (9, 9), "challenger": (1, 1)}, _T0, ids=(high, high)
    )
    newer = _sizes(
        session, "gold.scores", {"champion": (8, 8), "challenger": (2, 2)}, _T0, ids=(low, low)
    )
    service = _service(session)
    test = service.get_ab_test(principal, _REF, "retention_jan")
    assert test.sizes is not None
    assert (test.sizes.run_id, {s.entities for s in test.sizes.arms}) == (newer, {8, 2})
    every = service.ab_test_runs(principal, _REF, "retention_jan").items
    assert [r.run_id for r in every] == [newer, newer, older, older]
    pages, cursor = [], None
    while True:
        part = service.ab_test_runs(principal, _REF, "retention_jan", limit=1, cursor=cursor)
        pages.extend(part.items)
        if part.next_cursor is None:
            break
        cursor = part.next_cursor
    assert pages == list(every)


def test_sizes_of_a_table_deleted_meanwhile_are_none(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    """A table read as readable whose rows are gone by the next statement shows no sizes."""
    _versions(session, 3, 5)
    _deploy(session, principal, _repo(session), "a" * 40, {_MODEL: _test()})
    periods = session.scalars(select(MlAbTest)).all()
    tables = _Tables.__new__(_Tables)
    tables.names = {uuid.uuid4(): "gold.gone"}
    tables.hidden = 0
    assert _newest_sizes(session, periods, tables) is None


def test_a_recording_is_numbered_after_every_recording_before_it(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    """The next number is one more than the largest, whichever test recorded it."""
    _versions(session, 3, 5)
    _deploy(session, principal, _repo(session), "a" * 40, {_MODEL: _test()})
    period = session.scalars(select(MlAbTest)).one()
    assert next_sizes_seq(session, period.id) == 1
    _sizes(session, "gold.scores", {"champion": (1, 1)}, _T0)
    _sizes(session, "gold.scores", {"champion": (1, 1)}, _T0)
    assert next_sizes_seq(session, period.id) == 3
