"""Reading a model's A/B tests: the tests, every change, and the group sizes of each run.

A test is every period of one name on one model in one environment (`MlAbTest`, written by the
deploys that start, widen, end and resume it). Its history is read back from those periods, in
their `seq` order, which the deploys write under the model's lock: times alone cannot order them,
since one second can hold several deploys. The group sizes come from `MlAbTestRun`, which the
worker writes from what each scoring run reported.

**Who sees what.** The caller (`MlModelService`) authorizes `READ_TABLE` on the model before any
of this runs. Group sizes are shown only for the prediction tables the reader may read (D11):
`can_read` answers that, and the tables it refuses are not named, only counted
(`hidden_tables`).
"""

from __future__ import annotations

import enum
import functools
import hashlib
import uuid
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import ColumnElement, Select, and_, or_, select
from sqlalchemy.orm import Session

from lakana_core.ab.assign import moved_share
from lakana_core.ab.tests import AbTestChangeKind
from lakana_core.errors import CursorInvalidError, NotFoundError
from lakana_core.identifiers import NamespacePath, TableRef, fill_message, shown
from lakana_core.models import JobVersion, MlAbTest, MlAbTestRun, Namespace, Principal, Table
from lakana_core.pagination import (
    BAD_CURSOR,
    Page,
    check_list_limit,
    decode_tuple_cursor,
    encode_tuple_cursor,
    page_in_order,
)

TESTS_KIND = "model-ab-tests"
"""The cursor kind of a model's list of A/B tests."""
HISTORY_KIND = "model-ab-test-history"
"""The cursor kind of one test's history."""
RUNS_KIND = "model-ab-test-runs"
"""The cursor kind of one test's group sizes per run."""

AB_TEST_NOT_FOUND = (
    "{model} has no A/B test `{test}` in {environment}; `lakana model ab-test list {model} --env "
    "{environment}` lists its tests."
)
"""Why a test is not shown: no period of that name stood on the model in the environment."""

_NEWEST_FIRST = (MlAbTestRun.seq.desc(), MlAbTestRun.task_run_id.desc(), MlAbTestRun.id.desc())
"""The order of a test's group sizes: the latest recording first, each recording's rows together."""

ROW_GONE = (
    "The entry the last page ended with is no longer in this list, so the next page cannot be "
    "found. Start the listing again without `cursor`."
)
"""Why the group sizes of a test's runs do not go on after a row that is deleted or hidden."""

CanRead = Callable[[Sequence[str]], Sequence[bool]]
"""Whether the reader may read each of some tables, by dotted name, in order."""


class AbTestStatus(enum.StrEnum):
    """Whether an A/B test stands.

    An open list (#964): a reader keeps a value it does not know.
    """

    RUNNING = "running"
    """A period of the test is open: scoring runs split by it."""
    ENDED = "ended"
    """Its last period closed; its rows and history stay."""


@dataclass(frozen=True, kw_only=True)
class AbTestArmSize:
    """How many entities and rows one run acted on in one arm, in one prediction table.

    Parameters
    ----------
    arm
        The arm's pointer.
    table
        The prediction table's dotted name.
    entities
        The distinct keys of the arm's acted-on rows.
    rows
        The arm's acted-on rows.
    """

    arm: str
    table: str
    entities: int
    rows: int


@dataclass(frozen=True, kw_only=True)
class AbTestSizes:
    """The group sizes of the newest run a reader may see.

    Parameters
    ----------
    run_id
        The run.
    recorded_at
        When the worker recorded it.
    arms
        Each arm of each prediction table the reader may read, by table and arm.
    """

    run_id: uuid.UUID
    recorded_at: datetime
    arms: tuple[AbTestArmSize, ...]


@dataclass(frozen=True, kw_only=True)
class AbTestView:
    """A model's A/B test, as a reader of the model sees it.

    Parameters
    ----------
    name
        The test's name.
    status
        Whether it stands.
    arms
        Its arms in its newest period: pointer → share in basis points (1000 is 10 %).
    started_at
        When the deploy that first started it ran.
    started_commit
        That deploy's commit.
    started_by
        Who ran it; `None` once that principal is deleted.
    ended_at
        When it ended; `None` while it runs.
    sizes
        The newest run's group sizes, of the tables the reader may read; `None` when there is
        none.
    hidden_tables
        How many prediction tables of the test the reader may not read.
    """

    name: str
    status: AbTestStatus
    arms: Mapping[str, int]
    started_at: datetime
    started_commit: str
    started_by: str | None
    ended_at: datetime | None
    sizes: AbTestSizes | None
    hidden_tables: int


@dataclass(frozen=True, kw_only=True)
class AbTestHistoryEntry:
    """One change of an A/B test, read back from its periods.

    Parameters
    ----------
    change
        What the deploy did.
    before
        The arms before (pointer → basis points); `None` when the test did not stand.
    after
        The arms after; `None` when it ended.
    moved_share
        Basis points of the entities that changed arm.
    at
        When the deploy, rollback or undeploy ran.
    commit_sha
        Its project version's commit; `None` for an undeploy, and for an ending whose project
        version is gone.
    deployed_by
        Who ran it; `None` once that principal is deleted.
    """

    change: AbTestChangeKind
    before: Mapping[str, int] | None
    after: Mapping[str, int] | None
    moved_share: int
    at: datetime
    commit_sha: str | None
    deployed_by: str | None


@dataclass(frozen=True, kw_only=True)
class AbTestRunView:
    """The size of one arm of one run of an A/B test, in one prediction table.

    Parameters
    ----------
    run_id
        The run.
    recorded_at
        When the worker recorded it.
    table
        The prediction table's dotted name.
    arm
        The arm's pointer.
    entities
        The distinct keys of the arm's acted-on rows.
    rows
        The arm's acted-on rows.
    """

    run_id: uuid.UUID
    recorded_at: datetime
    table: str
    arm: str
    entities: int
    rows: int


@dataclass(frozen=True, kw_only=True)
class AbTestRunPage:
    """One page of a test's group sizes, newest recorded first.

    Parameters
    ----------
    items
        The sizes on this page.
    next_cursor
        The cursor of the next page; `None` on the last.
    hidden_tables
        How many prediction tables of the test the reader may not read; their rows are left out.
    """

    items: list[AbTestRunView]
    next_cursor: str | None
    hidden_tables: int


def _periods(session: Session, artifact_id: uuid.UUID, name: str | None) -> list[MlAbTest]:
    """Read the periods of a model's tests, in `seq` order.

    Parameters
    ----------
    session
        Database session.
    artifact_id
        The model's artifact.
    name
        Only this test's periods; every test's when `None`.

    Returns
    -------
    list of MlAbTest
        The periods, oldest first.
    """
    query = select(MlAbTest).where(MlAbTest.artifact_id == artifact_id)
    if name is not None:
        query = query.where(MlAbTest.name == name)
    return list(session.scalars(query.order_by(MlAbTest.seq)))


def _principal_names(session: Session, ids: Iterable[uuid.UUID | None]) -> dict[uuid.UUID, str]:
    """Read the names of some principals.

    Parameters
    ----------
    session
        Database session.
    ids
        Their ids; `None` is skipped.

    Returns
    -------
    dict
        Id → name, for each principal that still exists.
    """
    wanted = {i for i in ids if i is not None}
    query = select(Principal.id, Principal.name).where(Principal.id.in_(wanted))
    return {principal_id: name for principal_id, name in session.execute(query)}


class _Tables:
    """The prediction tables of a test, split into those the reader may and may not read.

    Parameters
    ----------
    session
        Database session.
    environment
        The model's environment.
    periods
        The test's periods.
    can_read
        Whether the reader may read each table.
    """

    def __init__(
        self,
        session: Session,
        environment: str,
        periods: Collection[MlAbTest],
        can_read: CanRead,
    ) -> None:
        rows = session.execute(
            select(Table.id, Namespace.path, Table.name)
            .join(Namespace, Namespace.id == Table.namespace_id)
            .where(
                Table.id.in_(
                    select(MlAbTestRun.table_id)
                    .where(MlAbTestRun.ab_test_id.in_([p.id for p in periods]))
                    .distinct()
                )
            )
        ).all()
        named = {
            table_id: TableRef(environment, NamespacePath.parse(path), name).dotted()
            for table_id, path, name in rows
        }
        ids = sorted(named, key=lambda table_id: named[table_id])
        answers = can_read([named[table_id] for table_id in ids]) if ids else []
        self.names = {t: named[t] for t, ok in zip(ids, answers, strict=True) if ok}
        """Table id → dotted name, for each table the reader may read."""
        self.hidden = len(ids) - len(self.names)
        """How many tables the reader may not read."""


def _view(
    session: Session, environment: str, periods: Sequence[MlAbTest], can_read: CanRead
) -> AbTestView:
    """Present one test from its periods.

    Parameters
    ----------
    session
        Database session.
    environment
        The model's environment.
    periods
        The test's periods, oldest first; at least one.
    can_read
        Whether the reader may read each table.

    Returns
    -------
    AbTestView
        The test, with the newest run's sizes the reader may see.
    """
    first, last = periods[0], periods[-1]
    tables = _Tables(session, environment, periods, can_read)
    return AbTestView(
        name=first.name,
        status=AbTestStatus.RUNNING if last.ended_at is None else AbTestStatus.ENDED,
        arms=dict(last.arms),
        started_at=first.started_at,
        started_commit=first.commit_sha,
        started_by=None
        if first.deployed_by is None
        else _principal_names(session, [first.deployed_by]).get(first.deployed_by),
        ended_at=last.ended_at,
        sizes=_newest_sizes(session, periods, tables),
        hidden_tables=tables.hidden,
    )


def _newest_sizes(
    session: Session, periods: Collection[MlAbTest], tables: _Tables
) -> AbTestSizes | None:
    """Read the sizes of the newest recorded run that wrote a table the reader may read.

    Parameters
    ----------
    session
        Database session.
    periods
        The test's periods.
    tables
        The tables the reader may read.

    Returns
    -------
    AbTestSizes or None
        Only that run's rows of readable tables; `None` when there is none.
    """
    if not tables.names:
        return None
    mine = and_(
        MlAbTestRun.ab_test_id.in_([p.id for p in periods]),
        MlAbTestRun.table_id.in_(list(tables.names)),
    )
    newest = session.scalars(
        select(MlAbTestRun).where(mine).order_by(*_NEWEST_FIRST).limit(1)
    ).first()
    if newest is None:  # a table deleted since `tables` was read took its rows along
        return None
    rows = session.scalars(select(MlAbTestRun).where(mine, MlAbTestRun.run_id == newest.run_id))
    arms = sorted(
        (
            AbTestArmSize(
                arm=row.arm, table=tables.names[row.table_id], entities=row.entities, rows=row.rows
            )
            for row in rows
        ),
        key=lambda size: (size.table, size.arm),
    )
    return AbTestSizes(run_id=newest.run_id, recorded_at=newest.recorded_at, arms=tuple(arms))


def list_ab_tests(
    session: Session,
    ref: TableRef,
    artifact_id: uuid.UUID,
    can_read: CanRead,
    *,
    status: AbTestStatus | None,
    limit: int,
    cursor: str | None,
) -> Page[AbTestView]:
    """List a model's A/B tests, the newest started first.

    The order is the place of each test's first period in the model's test history, which the
    deploys write under the model's lock, so it holds when several deploys share one second.

    Parameters
    ----------
    session
        Database session.
    ref
        The model.
    artifact_id
        Its artifact.
    can_read
        Whether the reader may read each table.
    status
        Only tests in this state; every test when `None`.
    limit
        Most tests returned.
    cursor
        The `next_cursor` of the previous page.

    Returns
    -------
    Page of AbTestView
        One page of tests.

    Raises
    ------
    ValidationError
        If `limit` is out of range or `cursor` is not one this list issued.
    """
    by_name: dict[str, list[MlAbTest]] = {}
    for period in _periods(session, artifact_id, None):
        by_name.setdefault(period.name, []).append(period)
    tests = [
        periods
        for periods in by_name.values()
        if status is None or (status is AbTestStatus.RUNNING) == (periods[-1].ended_at is None)
    ]
    page = page_in_order(
        tests,
        kind=TESTS_KIND,
        key_of=lambda periods: (f"{periods[0].seq:010d}",),
        limit=limit,
        cursor=cursor,
        descending=True,
    )
    return Page(
        [_view(session, ref.environment, periods, can_read) for periods in page.items],
        page.next_cursor,
    )


def _test_periods(
    session: Session, ref: TableRef, artifact_id: uuid.UUID, test: str
) -> list[MlAbTest]:
    """Read one test's periods, or refuse a test that never stood.

    Parameters
    ----------
    session
        Database session.
    ref
        The model.
    artifact_id
        Its artifact.
    test
        The test's name.

    Returns
    -------
    list of MlAbTest
        Its periods, oldest first; at least one.

    Raises
    ------
    NotFoundError
        If no period of that name stood on the model (`ab_test_not_found`).
    """
    periods = _periods(session, artifact_id, test)
    if not periods:
        raise NotFoundError(
            fill_message(
                AB_TEST_NOT_FOUND, model=ref.dotted(), test=shown(test), environment=ref.environment
            ),
            code="ab_test_not_found",
        )
    return periods


def get_ab_test(
    session: Session, ref: TableRef, artifact_id: uuid.UUID, test: str, can_read: CanRead
) -> AbTestView:
    """Show one A/B test of a model.

    Parameters
    ----------
    session
        Database session.
    ref
        The model.
    artifact_id
        Its artifact.
    test
        The test's name.
    can_read
        Whether the reader may read each table.

    Returns
    -------
    AbTestView
        The test.

    Raises
    ------
    NotFoundError
        If no test of that name stood on the model (`ab_test_not_found`).
    """
    return _view(session, ref.environment, _test_periods(session, ref, artifact_id, test), can_read)


@functools.lru_cache(maxsize=256)
def _moved(before: tuple[tuple[str, int], ...], after: tuple[tuple[str, int], ...]) -> int:
    """Count the share of entities a change of arms moves, once per pair of arms.

    Parameters
    ----------
    before
        The arms before, as sorted items.
    after
        The arms after, as sorted items.

    Returns
    -------
    int
        Basis points (`lakana_core.ab.assign.moved_share`).
    """
    return moved_share(dict(before), dict(after))


def _entry(
    change: AbTestChangeKind,
    before: Mapping[str, int] | None,
    after: Mapping[str, int] | None,
    *,
    at: datetime,
    commit_sha: str | None,
    deployed_by: str | None,
) -> AbTestHistoryEntry:
    """Build one change, with the share of entities it moved.

    Parameters
    ----------
    change
        What the deploy did.
    before
        The arms before.
    after
        The arms after.
    at
        When.
    commit_sha
        The commit.
    deployed_by
        Who.

    Returns
    -------
    AbTestHistoryEntry
        The change.
    """
    return AbTestHistoryEntry(
        change=change,
        before=None if before is None else dict(before),
        after=None if after is None else dict(after),
        moved_share=_moved(
            tuple(sorted((before or {}).items())), tuple(sorted((after or {}).items()))
        ),
        at=at,
        commit_sha=commit_sha,
        deployed_by=deployed_by,
    )


def _follows(before: MlAbTest, row: MlAbTest) -> bool:
    """Say whether one deploy closed a period and opened the next: a change of share.

    Parameters
    ----------
    before
        The test's previous period.
    row
        The next one.

    Returns
    -------
    bool
        Whether the project version that closed `before` opened `row`. A test that ended and
        resumed was closed and opened by two deploys, each with its own project version.
    """
    return before.ended_at is not None and before.ended_job_version_id == row.job_version_id


def keyed_history(
    periods: Sequence[MlAbTest],
    *,
    commits: Mapping[uuid.UUID, str],
    names: Mapping[uuid.UUID, str],
) -> list[tuple[tuple[str, str], AbTestHistoryEntry]]:
    """Read one test's periods as its changes, each with the key a page resumes by.

    A period opened by the deploy that closed the one before it is a change of share; any other
    period is the test starting (its first) or resuming. A closed period that no such deploy
    followed is the test ending.

    Parameters
    ----------
    periods
        The test's periods, oldest first.
    commits
        Project version id → commit, for the project versions that closed a period.
    names
        Principal id → name.

    Returns
    -------
    list of tuple
        ``(key, change)``, newest first; the key is the period's `seq` and whether it opens or
        closes it.
    """
    entries: list[tuple[tuple[str, str], AbTestHistoryEntry]] = []
    for index, row in enumerate(periods):
        before = periods[index - 1] if index else None
        if before is not None and _follows(before, row):
            change, arms_before = AbTestChangeKind.SHARE_CHANGED, before.arms
        else:
            change = AbTestChangeKind.STARTED if before is None else AbTestChangeKind.RESUMED
            arms_before = None
        place = f"{row.seq:010d}"
        entries.append(
            (
                (place, "0"),
                _entry(
                    change,
                    arms_before,
                    row.arms,
                    at=row.started_at,
                    commit_sha=row.commit_sha,
                    deployed_by=None if row.deployed_by is None else names.get(row.deployed_by),
                ),
            )
        )
        after = periods[index + 1] if index + 1 < len(periods) else None
        if row.ended_at is not None and (after is None or not _follows(row, after)):
            closer = row.ended_job_version_id
            entries.append(
                (
                    (place, "1"),
                    _entry(
                        AbTestChangeKind.ENDED,
                        row.arms,
                        None,
                        at=row.ended_at,
                        commit_sha=None if closer is None else commits.get(closer),
                        deployed_by=None if row.ended_by is None else names.get(row.ended_by),
                    ),
                )
            )
    return sorted(entries, key=lambda pair: pair[0], reverse=True)


def ab_test_history(
    session: Session,
    ref: TableRef,
    artifact_id: uuid.UUID,
    test: str,
    *,
    limit: int,
    cursor: str | None,
) -> Page[AbTestHistoryEntry]:
    """List every change of one A/B test, newest first.

    Parameters
    ----------
    session
        Database session.
    ref
        The model.
    artifact_id
        Its artifact.
    test
        The test's name.
    limit
        Most changes returned.
    cursor
        The `next_cursor` of the previous page.

    Returns
    -------
    Page of AbTestHistoryEntry
        One page of changes.

    Raises
    ------
    NotFoundError
        If no test of that name stood on the model (`ab_test_not_found`).
    ValidationError
        If `limit` is out of range or `cursor` is not one this list issued.
    """
    periods = _test_periods(session, ref, artifact_id, test)
    closers = {p.ended_job_version_id for p in periods if p.ended_job_version_id is not None}
    commits = {
        version_id: sha
        for version_id, sha in session.execute(
            select(JobVersion.id, JobVersion.commit_sha).where(JobVersion.id.in_(closers))
        )
    }
    names = _principal_names(
        session, [p.deployed_by for p in periods] + [p.ended_by for p in periods]
    )
    page = page_in_order(
        keyed_history(periods, commits=commits, names=names),
        kind=HISTORY_KIND,
        key_of=lambda pair: pair[0],
        limit=limit,
        cursor=cursor,
        descending=True,
    )
    return Page([entry for _, entry in page.items], page.next_cursor)


def _digest_of(row_id: uuid.UUID) -> str:
    """Name a recorded size in a cursor without giving its id.

    Parameters
    ----------
    row_id
        The row's id.

    Returns
    -------
    str
        The first 32 hexadecimal characters of its SHA-256.
    """
    return hashlib.sha256(row_id.bytes).hexdigest()[:32]


def _sizes_after(session: Session, query: Select[Any], cursor: str) -> ColumnElement[bool]:
    """Keep the group sizes that come after the last one of the previous page.

    The order goes by numbers the answer does not show, so the cursor holds the row's time and a
    digest of its id, and the row is found again by them.

    Parameters
    ----------
    session
        Database session.
    query
        The rows of the list.
    cursor
        The `next_cursor` of the previous page.

    Returns
    -------
    ColumnElement
        True for the rows after it, in the list's own order.

    Raises
    ------
    CursorInvalidError
        If `cursor` is not one this list issued, or its row is deleted or no longer one the
        reader may see: the same answer for both, as where the next page starts is not known.
    """
    try:
        raw_at, digest = decode_tuple_cursor(RUNS_KIND, cursor)
        at = datetime.fromisoformat(raw_at)
        if at.tzinfo is None:
            raise CursorInvalidError(BAD_CURSOR)
        at = at.astimezone(UTC)
    except (ValueError, OverflowError) as exc:
        raise CursorInvalidError(BAD_CURSOR) from exc
    same_time = session.scalars(query.where(MlAbTestRun.recorded_at == at))
    last: MlAbTestRun | None = next(
        (row for row in same_time if _digest_of(row.id) == digest), None
    )
    if last is None:
        raise CursorInvalidError(ROW_GONE)
    same_run = and_(MlAbTestRun.seq == last.seq, MlAbTestRun.task_run_id == last.task_run_id)
    return or_(
        MlAbTestRun.seq < last.seq,
        and_(MlAbTestRun.seq == last.seq, MlAbTestRun.task_run_id < last.task_run_id),
        and_(same_run, MlAbTestRun.id < last.id),
    )


def ab_test_runs(
    session: Session,
    ref: TableRef,
    artifact_id: uuid.UUID,
    test: str,
    can_read: CanRead,
    *,
    limit: int,
    cursor: str | None,
) -> AbTestRunPage:
    """List the group sizes of every run of one A/B test, newest recorded first.

    One item is one arm of one run in one prediction table. The order is the order the worker
    recorded the runs in (`MlAbTestRun.seq`), not their times, which one second can share; the
    rows of one recording stay together.

    Parameters
    ----------
    session
        Database session.
    ref
        The model.
    artifact_id
        Its artifact.
    test
        The test's name.
    can_read
        Whether the reader may read each table.
    limit
        Most items returned.
    cursor
        The `next_cursor` of the previous page.

    Returns
    -------
    AbTestRunPage
        One page of sizes, only of tables the reader may read, and how many tables are hidden.

    Raises
    ------
    NotFoundError
        If no test of that name stood on the model (`ab_test_not_found`).
    CursorInvalidError
        If `limit` is out of range or `cursor` is not one this list issued.
    """
    check_list_limit(limit)
    periods = _test_periods(session, ref, artifact_id, test)
    tables = _Tables(session, ref.environment, periods, can_read)
    query = select(MlAbTestRun).where(
        MlAbTestRun.ab_test_id.in_([p.id for p in periods]),
        MlAbTestRun.table_id.in_(list(tables.names)),
    )
    if cursor is not None:
        query = query.where(_sizes_after(session, query, cursor))
    rows = list(session.scalars(query.order_by(*_NEWEST_FIRST).limit(limit + 1)))
    page = rows[:limit]
    next_cursor = None
    if len(rows) > limit:
        last = page[-1]
        next_cursor = encode_tuple_cursor(
            RUNS_KIND, (last.recorded_at.isoformat(), _digest_of(last.id))
        )
    return AbTestRunPage(
        items=[
            AbTestRunView(
                run_id=row.run_id,
                recorded_at=row.recorded_at,
                table=tables.names[row.table_id],
                arm=row.arm,
                entities=row.entities,
                rows=row.rows,
            )
            for row in page
        ],
        next_cursor=next_cursor,
        hidden_tables=tables.hidden,
    )
