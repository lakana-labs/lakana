"""Reading a table's stored profiles, as a reader may see them (#341).

Only a table's own profiles are read (subject ``table``, state ``done``), newest first. The
values of a column are hidden by health's rule (`lakana_core.catalog.health_read.Visibility`,
signal ``drift``): under a row filter that applies to the reader, or when the reader's policies
cannot be read, every column's values are hidden; under a column mask, that column's, and any
column the current schema does not have. A hidden column keeps its name, kind and row count;
its null count and every value field are `None`, and `values_hidden` says so. A stored profile
this code cannot read shows no rows and no columns, never a value.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import ColumnElement, Select, and_, func, or_, select
from sqlalchemy.orm import Session

from lakana_core.drift.profile import ColumnProfile, Profile, parse_profile
from lakana_core.drift.queue import DONE, TABLE
from lakana_core.errors import NotFoundError, ValidationError
from lakana_core.models import DriftProfile
from lakana_core.pagination import BAD_CURSOR, Page, decode_tuple_cursor, encode_tuple_cursor
from lakana_core.projects.drift import entry_drift, stored_drift

if TYPE_CHECKING:
    # At run time `catalog` imports this module (through `catalog.service`).
    from lakana_core.catalog.health_read import Visibility

logger = logging.getLogger(__name__)

PROFILES_KIND = "table_profiles"
"""The cursor kind of a table's list of profiles (`pagination.encode_cursor`)."""

PROFILE_NOT_FOUND = (
    "{table} has no profile of snapshot {snapshot} in {environment}; `lakana table profile list "
    "{table} --env {environment}` lists the profiled snapshots."
)
"""Why a table's profile of a snapshot is not shown: none is done for it."""

_SIGNAL = "drift"
"""The health signal whose hiding rule a profile follows."""


@dataclass(frozen=True, kw_only=True)
class ColumnProfileView:
    """One column of a profile, as a reader sees it.

    Parameters
    ----------
    name
        The column's name.
    kind
        ``number``, ``date``, ``timestamp``, ``category`` or ``other``.
    rows
        Every row of the profiled read.
    nulls
        The null rows; `None` when hidden.
    counts_only
        Whether a policy restricted the column when it was profiled, so no values were kept.
    quantiles
        The 101 percentiles of a number, date or timestamp column; `None` when hidden or none.
    mean
        Their mean; `None` when hidden or none.
    top
        The most common values with their counts in the sample; `None` when hidden or none.
    other
        The sampled non-null rows outside `top`; `None` when hidden or none.
    distinct
        The approximate number of distinct values; `None` when hidden or none.
    values_hidden
        Whether a policy that applies to the reader left out `nulls` and the values.
    """

    name: str
    kind: str
    rows: int
    nulls: int | None
    counts_only: bool
    quantiles: tuple[float, ...] | None
    mean: float | None
    top: tuple[tuple[str, int], ...] | None
    other: int | None
    distinct: int | None
    values_hidden: bool


@dataclass(frozen=True, kw_only=True)
class TableProfileView:
    """One profile of a table, as a reader sees it.

    Parameters
    ----------
    id
        The profile row's id.
    snapshot_id
        The snapshot profiled: the rows it added.
    profiled_at
        When the profile was done.
    rows
        The rows profiled; `None` when the stored profile cannot be read.
    sampled
        The rows the values come from, or `None` when every row was read (or unreadable).
    reference
        Whether a `drift:` reference time names this profile, so it is kept.
    columns
        The columns; `None` in a list, empty when the stored profile cannot be read.
    """

    id: uuid.UUID
    snapshot_id: int | None
    profiled_at: datetime
    rows: int | None
    sampled: int | None
    reference: bool
    columns: tuple[ColumnProfileView, ...] | None = None


def drift_settings(stored: object) -> dict[str, object] | None:
    """Give a table's stored `drift:` as a reader sees it.

    Parameters
    ----------
    stored
        ``tables.drift_config``; untrusted, like a stored manifest.

    Returns
    -------
    dict or None
        ``columns`` (a list, or ``all``), ``reference`` (``previous`` or a UTC time),
        ``threshold`` and ``every`` (seconds); `None` for none, and for one this code cannot
        read.
    """
    config = stored_drift(stored)
    if config is None:
        return None
    settings = entry_drift(config)
    del settings["by"]
    return settings


def _parsed(row: DriftProfile) -> Profile | None:
    """Read a stored profile, never failing on one this code cannot read.

    Parameters
    ----------
    row
        The profile's row.

    Returns
    -------
    Profile or None
        The profile; `None` for a damaged one, which is logged with the row's id.
    """
    try:
        return parse_profile(row.profile)
    except ValueError:
        logger.warning("The stored drift profile %s cannot be read; it is shown empty.", row.id)
        return None


def _column(column: ColumnProfile, visibility: Visibility) -> ColumnProfileView:
    """Show one column, its values left out when the reader may not see them.

    Parameters
    ----------
    column
        The stored column.
    visibility
        What the reader may not see.

    Returns
    -------
    ColumnProfileView
        The column.
    """
    if visibility.hides(_SIGNAL, column.name):
        return ColumnProfileView(
            name=column.name,
            kind=column.kind,
            rows=column.rows,
            nulls=None,
            counts_only=column.counts_only,
            quantiles=None,
            mean=None,
            top=None,
            other=None,
            distinct=None,
            values_hidden=True,
        )
    return ColumnProfileView(
        name=column.name,
        kind=column.kind,
        rows=column.rows,
        nulls=column.nulls,
        counts_only=column.counts_only,
        quantiles=column.quantiles,
        mean=column.mean,
        top=column.top,
        other=column.other,
        distinct=column.distinct,
        values_hidden=False,
    )


def _view(row: DriftProfile, visibility: Visibility | None) -> TableProfileView:
    """Show one profile row.

    Parameters
    ----------
    row
        The row, done.
    visibility
        What the reader may not see; `None` leaves the columns out (a list).

    Returns
    -------
    TableProfileView
        The profile.
    """
    profile = _parsed(row)
    columns = None
    if visibility is not None:
        columns = () if profile is None else tuple(_column(c, visibility) for c in profile.columns)
    # A done row always has its time; the creation time stands in for a row that lost it.
    return TableProfileView(
        id=row.id,
        snapshot_id=row.snapshot_id,
        profiled_at=row.done_at or row.created_at,
        rows=None if profile is None else profile.rows,
        sampled=None if profile is None else profile.sampled,
        reference=row.reference,
        columns=columns,
    )


def _done(table_id: uuid.UUID) -> Select[DriftProfile]:
    """Select a table's own done profiles.

    Parameters
    ----------
    table_id
        The table.

    Returns
    -------
    Select
        The rows.
    """
    return select(DriftProfile).where(
        DriftProfile.table_id == table_id,
        DriftProfile.subject == TABLE,
        DriftProfile.state == DONE,
        DriftProfile.done_at.is_not(None),
    )


def _sequence() -> ColumnElement[int]:
    """Give a profile's snapshot sequence, with -1 for a row that has none.

    Returns
    -------
    ColumnElement
        The ordering value.
    """
    return func.coalesce(DriftProfile.sequence_number, -1)


def list_table_profiles(
    session: Session, table_id: uuid.UUID, *, limit: int, cursor: str | None
) -> Page[TableProfileView]:
    """List a table's profiles, newest snapshot first, without their columns.

    The order is the profiled snapshots' sequence, then when each profile was queued, so a
    reference profile of an old snapshot, done after newer loads, is listed under its snapshot.

    Parameters
    ----------
    session
        Database session.
    table_id
        The table.
    limit
        The most profiles of the page.
    cursor
        Where the previous page ended.

    Returns
    -------
    Page of TableProfileView
        One page; each profile's `columns` is `None`.

    Raises
    ------
    ValidationError
        If `limit` is below 1 or the cursor is not one of this list.
    """
    if limit < 1:
        raise ValidationError(f"limit must be at least 1, got {limit}.")
    query = _done(table_id)
    sequence = _sequence()
    if cursor is not None:
        try:
            raw_sequence, raw_created, raw_id = decode_tuple_cursor(PROFILES_KIND, cursor)
            after = (int(raw_sequence), datetime.fromisoformat(raw_created), uuid.UUID(raw_id))
        except ValueError as exc:
            raise ValidationError(BAD_CURSOR) from exc
        query = query.where(
            or_(
                sequence < after[0],
                and_(sequence == after[0], DriftProfile.created_at < after[1]),
                and_(
                    sequence == after[0],
                    DriftProfile.created_at == after[1],
                    DriftProfile.id < after[2],
                ),
            )
        )
    rows = list(
        session.scalars(
            query.order_by(
                sequence.desc(), DriftProfile.created_at.desc(), DriftProfile.id.desc()
            ).limit(limit + 1)
        )
    )
    page = rows[:limit]
    next_cursor = None
    if len(rows) > limit:
        last = page[-1]
        sequence_of = -1 if last.sequence_number is None else last.sequence_number
        key = (str(sequence_of), last.created_at.isoformat(), str(last.id))
        next_cursor = encode_tuple_cursor(PROFILES_KIND, key)
    return Page([_view(row, None) for row in page], next_cursor)


def get_table_profile(
    session: Session,
    table_id: uuid.UUID,
    snapshot_id: int,
    visibility: Visibility,
    *,
    table: str,
    environment: str,
) -> TableProfileView:
    """Show a table's profile of one snapshot, with its columns.

    Parameters
    ----------
    session
        Database session.
    table_id
        The table.
    snapshot_id
        The snapshot; its newest done profile is shown.
    visibility
        What the reader may not see.
    table
        The table's dotted name, for the message.
    environment
        Its environment, for the message.

    Returns
    -------
    TableProfileView
        The profile, with its columns.

    Raises
    ------
    NotFoundError
        ``table_profile_not_found`` when the table has no done profile of the snapshot.
    """
    row = session.scalars(
        _done(table_id)
        .where(DriftProfile.snapshot_id == snapshot_id)
        .order_by(DriftProfile.done_at.desc(), DriftProfile.id.desc())
        .limit(1)
    ).first()
    if row is None:
        raise NotFoundError(
            PROFILE_NOT_FOUND.format(table=table, snapshot=snapshot_id, environment=environment),
            code="table_profile_not_found",
        )
    return _view(row, visibility)
