"""Answer an administrator what the instance used in a period.

Only an administrator of the instance may ask, and the check comes before anything is looked up:
everyone else gets the same refusal, whether or not the environment they named exists.
"""

from __future__ import annotations

import enum
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from sqlalchemy import (
    Double,
    Select,
    SQLColumnExpression,
    Subquery,
    case,
    cast,
    distinct,
    func,
    null,
    select,
    tuple_,
    union_all,
)
from sqlalchemy.orm import Session

from lakana_core.auth import AuthorizationService, PrincipalRef
from lakana_core.db import db_now
from lakana_core.errors import CursorInvalidError, NotFoundError, ValidationError
from lakana_core.identifiers import shown
from lakana_core.identity.sessions import require_principal_admin
from lakana_core.models import Environment, Repository, UsageKind, UsageStorage, UsageWork
from lakana_core.pagination import check_list_limit, decode_tuple_cursor, encode_tuple_cursor
from lakana_core.usage.recording import limited, limited_bytes

DEFAULT_DAYS = 30
"""How many days an answer covers when none are named, today included."""

_CURSOR_KIND = "usage"


class UsageBy(enum.StrEnum):
    """How fine an answer is."""

    ENVIRONMENT = "environment"
    REPOSITORY = "repository"
    ASSET = "asset"
    """Each task's asset; everything else per repository."""
    TABLE = "table"
    """Each table's storage and maintenance; everything else per repository."""


@dataclass(frozen=True)
class UsageItem:
    """What one kind of use took in the period. A figure is `None` when it does not apply.

    Parameters
    ----------
    kind
        What it is (`UsageKind`); a later release may add kinds.
    environment
        The environment's name; `None` for idle time and for an environment that was removed.
    repository
        The repository's name.
    asset
        The asset, by asset.
    table
        The table, by table.
    worker_seconds
        The workers' time.
    failed_worker_seconds
        The part that ended in a failure.
    cpu_seconds
        Processor time.
    memory_gib_seconds
        Memory over time, an upper bound.
    bytes_read
        What was read.
    bytes_written
        What was written to tables.
    live_bytes
        The current version's files, the mean over the recorded days.
    history_bytes
        The files only older versions need, the same mean.
    """

    kind: str
    environment: str | None
    repository: str | None
    asset: str | None
    table: str | None
    worker_seconds: float | None
    failed_worker_seconds: float | None
    cpu_seconds: float | None
    memory_gib_seconds: float | None
    bytes_read: int | None
    bytes_written: int | None
    live_bytes: int | None
    history_bytes: int | None


@dataclass(frozen=True)
class UsageReport:
    """One page of an answer.

    Parameters
    ----------
    items
        The entries, by environment, kind, repository and name.
    next_cursor
        Where the next page starts; `None` on the last.
    since
        The first UTC day.
    until
        The last UTC day.
    complete
        Whether the last day is over and its storage is recorded.
    storage_days
        The days of the period whose storage is recorded.
    measured_worker_seconds
        The whole time of the workers, measured on its own; `None` for one environment.
    """

    items: Sequence[UsageItem]
    next_cursor: str | None
    since: date
    until: date
    complete: bool
    storage_days: int
    measured_worker_seconds: float | None


def read_usage(
    session: Session,
    authz: AuthorizationService,
    p: PrincipalRef,
    *,
    since: date | None = None,
    until: date | None = None,
    by: UsageBy = UsageBy.ENVIRONMENT,
    environment: str | None = None,
    limit: int,
    cursor: str | None = None,
) -> UsageReport:
    """Add up the records of a period.

    Parameters
    ----------
    session
        Database session.
    authz
        The request's authorization.
    p
        Who asks.
    since
        The first UTC day; `DEFAULT_DAYS` days up to `until` when `None`.
    until
        The last UTC day; today when `None`. With a cursor, `since` and `until` are the first
        page's, so a listing that goes on past midnight keeps its period.
    by
        How fine the answer is.
    environment
        Only this environment, a deleted one in its undo period included.
    limit
        The page size.
    cursor
        The `next_cursor` of the page before.

    Returns
    -------
    UsageReport
        The page.

    Raises
    ------
    PermissionDenied
        Unless `p` is an administrator of the instance with a personal credential.
    NotFoundError
        If there is no such environment.
    ValidationError
        If the period ends before it begins, or `limit` is out of range.
    CursorInvalidError
        If `cursor` is not one of this list.
    """
    require_principal_admin(session, authz, p, doing="see what the instance uses")
    check_list_limit(limit)
    today = db_now(session).date()
    after = None
    if cursor is not None:
        since, until, after = _position(cursor)
    until = today if until is None else until
    if since is None:
        since = date.fromordinal(max(until.toordinal() - DEFAULT_DAYS + 1, 1))
    if since > until:
        raise ValidationError(
            f"The period ends ({until}) before it begins ({since}). Give `since` a day that is "
            "not after `until`."
        )
    only = None if environment is None else _environment_id(session, environment)
    recorded = UsageStorage.day.between(since, until)
    days, last = session.execute(
        select(func.count(distinct(UsageStorage.day)), func.max(UsageStorage.day)).where(recorded)
    ).one()
    rows = _page(session, since, until, by, only, max(days, 1), limit, after)
    measured = (
        session.scalar(
            select(func.sum(UsageWork.worker_seconds)).where(
                UsageWork.day.between(since, until), UsageWork.kind == UsageKind.MEASURED
            )
        )
        if only is None
        else None
    )
    more = len(rows) > limit
    rows = rows[:limit]
    return UsageReport(
        items=[_item(row, by) for row in rows],
        next_cursor=encode_tuple_cursor(
            _CURSOR_KIND, (since.isoformat(), until.isoformat(), *rows[-1][:4])
        )
        if more
        else None,
        since=since,
        until=until,
        complete=until < today and last == until,
        storage_days=days,
        measured_worker_seconds=(limited(measured) or 0.0) if only is None else None,
    )


def _position(cursor: str) -> tuple[date, date, tuple[str, ...]]:
    """Read a cursor.

    Parameters
    ----------
    cursor
        The `next_cursor` of a page.

    Returns
    -------
    tuple
        The first and the last day of the first page, and the key of the last entry.

    Raises
    ------
    CursorInvalidError
        If it is not one of this list.
    """
    parts = decode_tuple_cursor(_CURSOR_KIND, cursor)
    try:
        since, until, *key = parts
        _environment, _kind, _repository, _name = key
        return date.fromisoformat(since), date.fromisoformat(until), tuple(key)
    except ValueError as exc:
        raise CursorInvalidError("The cursor is not one of this list.") from exc


def _environment_id(session: Session, name: str) -> uuid.UUID:
    """Find an environment, also a deleted one that can still be restored.

    Parameters
    ----------
    session
        Database session.
    name
        Its name.

    Returns
    -------
    uuid.UUID
        Its id.

    Raises
    ------
    NotFoundError
        If there is none.
    """
    found = session.scalar(select(Environment.id).where(Environment.name == name))
    if found is None:
        raise NotFoundError(f"Environment '{shown(name)}' not found.")
    return found


def _labelled(
    model: type[UsageWork] | type[UsageStorage],
    figures: Sequence[SQLColumnExpression],
    names: Sequence[UsageKind],
    since: date,
    until: date,
    by: UsageBy,
    only: uuid.UUID | None,
) -> Select:
    """Add up one of the two tables by the parts of the answer's key.

    Parameters
    ----------
    model
        The table.
    figures
        The sums, in the order of the answer.
    names
        The kinds whose names the answer lists.
    since
        The first day.
    until
        The last day.
    by
        How fine the answer is.
    only
        The only environment.

    Returns
    -------
    Select
        The key's four texts, empty where there is nothing, and the figures.
    """
    repository = func.coalesce(Repository.name, "") if by is not UsageBy.ENVIRONMENT else ""
    name = case((model.kind.in_(names), func.coalesce(model.name, "")), else_="") if names else ""
    # Labelled below the sums: a value in the text of both `SELECT` and `GROUP BY` would be two
    # parameters to PostgreSQL, and two different expressions.
    rows = (
        select(
            func.coalesce(Environment.name, "").label("environment"),
            model.kind.label("kind"),
            func.coalesce(repository, "").label("repository"),
            func.coalesce(name, "").label("name"),
            *(cast(column, Double).label(f"f{place}") for place, column in enumerate(figures)),
        )
        .outerjoin(Environment, Environment.id == model.environment_id)
        .where(model.day.between(since, until), model.kind != UsageKind.MEASURED)
    )
    if by is not UsageBy.ENVIRONMENT:
        rows = rows.outerjoin(Repository, Repository.id == model.repository_id)
    if only is not None:
        rows = rows.where(model.environment_id == only)
    inner: Subquery = rows.subquery()
    key = [inner.c[part] for part in ("environment", "kind", "repository", "name")]
    return select(
        *key, *(func.sum(inner.c[f"f{place}"]).label(f"f{place}") for place in range(len(figures)))
    ).group_by(*key)


def _page(
    session: Session,
    since: date,
    until: date,
    by: UsageBy,
    only: uuid.UUID | None,
    days: int,
    limit: int,
    after: tuple[str, ...] | None,
) -> list[tuple]:
    """Read one row more than a page, ordered and cut by the database.

    Parameters
    ----------
    session
        Database session.
    since
        The first day.
    until
        The last day.
    by
        How fine the answer is.
    only
        The only environment.
    days
        The recorded days a mean is taken over.
    limit
        The page size.
    after
        The key of the last entry of the page before.

    Returns
    -------
    list of tuple
        The key's four texts, then the eight figures.
    """
    work = _labelled(
        UsageWork,
        [
            UsageWork.worker_seconds,
            UsageWork.failed_worker_seconds,
            UsageWork.cpu_seconds,
            UsageWork.memory_gib_seconds,
            UsageWork.bytes_read,
            null(),
            null(),
            null(),
        ],
        {UsageBy.ASSET: [UsageKind.TASK], UsageBy.TABLE: [UsageKind.MAINTENANCE]}.get(by, []),
        since,
        until,
        by,
        only,
    )
    storage = _labelled(
        UsageStorage,
        [
            null(),
            null(),
            null(),
            null(),
            null(),
            UsageStorage.bytes_written,
            UsageStorage.live_bytes,
            UsageStorage.history_bytes,
        ],
        [UsageKind.TABLE_STORAGE, UsageKind.DROPPED_TABLE_STORAGE] if by is UsageBy.TABLE else [],
        since,
        until,
        by,
        only,
    )
    both = union_all(work, storage).subquery()
    key = tuple(both.c)[:4]
    page = select(both).order_by(*key).limit(limit + 1)
    if after is not None:
        page = page.where(tuple_(*key) > tuple_(*after))
    return [
        (*row[:10], *(None if size is None else size / days for size in row[10:]))
        for row in session.execute(page)
    ]


def _item(row: tuple, by: UsageBy) -> UsageItem:
    """Turn a row into an entry.

    Parameters
    ----------
    row
        A row of `_page`.
    by
        How fine the answer is.

    Returns
    -------
    UsageItem
        The entry, with the name where it belongs.
    """
    environment, kind, repository, name, *figures = row
    # Added up as doubles, exact to 2^53: a sum of ``BIGINT`` fails in SQLite once it is too large.
    seconds, sizes = map(limited, figures[:4]), map(limited_bytes, figures[4:])
    return UsageItem(
        kind,
        environment or None,
        repository or None,
        (name or None) if by is UsageBy.ASSET else None,
        (name or None) if by is UsageBy.TABLE else None,
        *seconds,
        *sizes,
    )
