"""The point-in-time join and the outcome window, as SQL building blocks.

A training set joins a **spine** (entity key and time per row) to feature tables "as of" each
spine row's time, so no row sees a value from after its time; an outcome ("churned within 30
days") is the first outcome row after the spine time and at most `within` later.

The meaning, which the worker's tests pin on DuckDB:

- a spine row at time ``t`` sees an event-time feature row with time ``<= t`` (the latest one,
  through ``ASOF LEFT JOIN``);
- it sees a history table's version when ``valid_from <= t < valid_to`` (an interval join, not
  ``ASOF``: ``ASOF`` would hand a closed version to a time inside a gap between versions);
- an outcome counts in ``(t, t + within]``;
- times are compared as ``epoch_us(...)``, never cast: a read query does not set the session
  time zone, and ``epoch_us`` gives the same instant for a ``DATE``, a ``TIMESTAMP`` and a
  ``TIMESTAMPTZ`` in every time zone;
- the join never adds or drops a spine row, except for overlapping history versions, which can
  happen when the history key checks are set to ``warn`` and make the interval join add rows;
  the result is ordered ``ORDER BY ALL``, so the same inputs always give the same rows in the
  same order when key and time are unique in each event-time feature table, which its generated
  ``key_unique`` check enforces unless set to warn. Ordering by the entity and the spine's time
  alone would sort less, but it is not a total order: the builder knows no key of the spine, and a
  spine may hold two rows for one entity and time (two labels, or a fact without such a key), whose
  order would then be undefined. ``ORDER BY ALL`` keeps the order total at the cost of a sort over
  every column.

The builders quote every identifier and check their arguments, not names against a catalog: the
deploy does that.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import cast

from lakana_core.errors import ValidationError
from lakana_core.identifiers import shown
from lakana_core.projects.history_columns import VALID_FROM, VALID_TO, added_columns
from lakana_core.projects.project_config import IDENTIFIER_MESSAGE, unsafe_identifier
from lakana_core.projects.sql_names import quote_identifier, quote_table

MAX_WITHIN = timedelta(days=3660)
"""The longest outcome window."""

NO_FEATURE_MESSAGE = "a training set needs at least one feature: add a feature table or column"
"""The refusal of a join with no feature table."""

WITHIN_MESSAGE = (
    "`within` must be more than zero and at most 3660 days: "
    "set `within` to more than zero and at most 3660 days"
)
"""The refusal of an outcome window that is empty, negative or longer than `MAX_WITHIN`."""

_MICROSECOND = timedelta(microseconds=1)


@dataclass(frozen=True)
class FeatureJoin:
    """One feature table joined to the spine.

    Parameters
    ----------
    table
        The feature table's dotted name.
    key
        Its entity key columns; the spine has columns of the same names.
    time
        Its event-time column; None for a table that keeps history (valid_from/valid_to).
    columns
        The columns to take, in order; None takes every column but the key, the time and, for
        history, `added_columns(table)`.
    """

    table: str
    key: tuple[str, ...]
    time: str | None
    columns: tuple[str, ...] | None = None


def _key_match(left: str, right: str, key: Sequence[str]) -> str:
    """Match two aliases on every key column.

    Parameters
    ----------
    left
        The alias written first in each comparison.
    right
        The alias written second.
    key
        The key columns, the same name on both sides.

    Returns
    -------
    str
        ``left."k" = right."k"`` per column, joined by ``AND``.
    """
    return " AND ".join(
        f"{left}.{quote_identifier(c)} = {right}.{quote_identifier(c)}" for c in key
    )


def _epoch(alias: str, column: str) -> str:
    """Write a column's instant in microseconds since the epoch.

    Parameters
    ----------
    alias
        The table alias.
    column
        The time column.

    Returns
    -------
    str
        ``epoch_us(alias."column")``.
    """
    return f"epoch_us({alias}.{quote_identifier(column)})"


def _check_columns(spine: str, spine_time: str, features: Sequence[FeatureJoin]) -> None:
    """Refuse a column the result would hold twice, among the names the arguments give.

    The spine keeps every column; of a feature table, the named columns can be checked against
    the spine's key and time and against each other. Names are compared case-folded, as DuckDB
    binds them (`Score` next to `score` would be renamed `Score_1`). Columns taken by ``*`` are
    not known here: the deploy, which knows the tables, checks them.

    Parameters
    ----------
    spine
        The spine's dotted name.
    spine_time
        The spine's time column; empty for a join as of one instant.
    features
        The feature tables.

    Raises
    ------
    ValidationError
        If two sources give a column of the same name, ignoring case.
    """
    the_spine = f"the spine {shown(spine)}"
    sources = {spine_time.casefold(): (spine_time, the_spine)} if spine_time else {}
    for feature in features:
        sources.update({c.casefold(): (c, the_spine) for c in feature.key})
    for feature in features:
        here = f"the feature table {shown(feature.table)}"
        for column in feature.columns or ():
            if column.casefold() in sources:
                name, source = sources[column.casefold()]
                was = "" if name == column else f" (as {shown(name)})"
                raise ValidationError(
                    f"the column {shown(column)} comes from both {source}{was} and {here}: "
                    "rename one of the columns in a feature asset"
                )
            sources[column.casefold()] = (column, here)


def _check_key(key: Sequence[str], message: str) -> None:
    """Refuse an empty key.

    Parameters
    ----------
    key
        The key columns.
    message
        The refusal.

    Raises
    ------
    ValidationError
        If `key` is empty.
    """
    if not key:
        raise ValidationError(message)


def _taken(alias: str, feature: FeatureJoin) -> str:
    """Write the select-list part that takes a feature table's columns.

    Parameters
    ----------
    alias
        The feature table's alias.
    feature
        The feature table.

    Returns
    -------
    str
        The named columns, or ``alias.* EXCLUDE (...)`` without the key, the time and a history
        table's added columns.
    """
    if feature.columns is not None:
        return ", ".join(f"{alias}.{quote_identifier(c)}" for c in feature.columns)
    left_out = _left_out(feature)
    return f"{alias}.* EXCLUDE ({', '.join(quote_identifier(c) for c in left_out)})"


def _left_out(feature: FeatureJoin) -> tuple[str, ...]:
    """Name the columns a whole feature table does not give to the result.

    Parameters
    ----------
    feature
        The feature table.

    Returns
    -------
    tuple of str
        Its key and its time, or for a table that keeps history its key and its added columns.
    """
    if feature.time is not None:
        return (*feature.key, feature.time)
    return (*feature.key, *added_columns(feature.table))


def whole_table_columns(feature: FeatureJoin, columns: Sequence[str]) -> tuple[str, ...]:
    """Name the columns a feature table taken whole gives, from the columns it has.

    The same columns ``alias.* EXCLUDE (...)`` gives in `point_in_time_sql` (DuckDB compares the
    names case-folded), so a join built with them explicitly reads exactly what the whole table
    would.

    Parameters
    ----------
    feature
        The feature table; its `columns` are not read.
    columns
        The table's columns, in order.

    Returns
    -------
    tuple of str
        `columns` but the key, the time and a history table's added columns, in order.
    """
    left_out = {column.casefold() for column in _left_out(feature)}
    return tuple(column for column in columns if column.casefold() not in left_out)


RUN_TIME_COLUMN = "__lakana_run_time"
"""The column a join as of one instant gives each spine row for that instant, then leaves out:
DuckDB's ``ASOF`` join needs a column on each side of its inequality."""


def _instant(at: datetime) -> str:
    """Write a fixed instant as a UTC timestamp literal.

    Parameters
    ----------
    at
        The instant; a naive value is taken as UTC.

    Returns
    -------
    str
        ``TIMESTAMPTZ '<UTC time>'``: only digits and separators in the quotes.
    """
    utc = at.replace(tzinfo=UTC) if at.tzinfo is None else at.astimezone(UTC)
    return f"TIMESTAMPTZ '{utc.strftime('%Y-%m-%d %H:%M:%S.%f')}+00'"


def _join(alias: str, feature: FeatureJoin, at: str) -> str:
    """Write the join of one feature table to the spine.

    Parameters
    ----------
    alias
        The feature table's alias.
    feature
        The feature table.
    at
        Each spine row's instant, ``epoch_us(s."<time column>")``.

    Returns
    -------
    str
        An ``ASOF LEFT JOIN`` for an event-time table, an interval ``LEFT JOIN`` for a history
        table. A history table's open version has ``valid_to IS NULL``, as the history write
        stores it; a version whose ``valid_to`` were ``infinity`` would never match.
    """
    table, keys = quote_table(feature.table), _key_match("s", alias, feature.key)
    if feature.time is not None:
        return (
            f"ASOF LEFT JOIN {table} AS {alias}\n"
            f"  ON {keys} AND {at} >= {_epoch(alias, feature.time)}"
        )
    valid_to = f"{alias}.{quote_identifier(VALID_TO)}"
    return (
        f"LEFT JOIN {table} AS {alias}\n"
        f"  ON {keys} AND {_epoch(alias, VALID_FROM)} <= {at}\n"
        f"  AND ({valid_to} IS NULL OR {at} < {_epoch(alias, VALID_TO)})"
    )


def point_in_time_sql(
    spine: str,
    spine_time: str,
    features: Sequence[FeatureJoin],
    *,
    at: datetime | None = None,
) -> str:
    """Join feature tables to a spine as of each spine row's time, or as of one instant.

    Parameters
    ----------
    spine
        The spine's dotted name.
    spine_time
        The spine's time column; ignored when `at` is given.
    features
        The feature tables, aliased ``f0``, ``f1``, … in this order.
    at
        One instant every spine row is joined as of (a scoring run's time): a UTC timestamp
        literal the spine gets as the column `RUN_TIME_COLUMN`, which the result leaves out;
        `None` joins each row as of its own `spine_time`.

    Returns
    -------
    str
        A read query: every spine column, then each feature table's columns, one row per spine
        row, ``ORDER BY ALL``.

    Raises
    ------
    ValidationError
        If there is no feature table, a feature table has no key column or takes no column, or
        two sources give a column of the same name.
    """
    if not features:
        raise ValidationError(NO_FEATURE_MESSAGE)
    for feature in features:
        _check_key(
            feature.key,
            f"the feature table {shown(feature.table)} has no key column: "
            "name its entity key in `key:`",
        )
        if feature.columns == ():
            raise ValidationError(
                f"the feature table {shown(feature.table)} takes no column: name at least one "
                "column to take, or leave the columns out to take them all"
            )
    _check_columns(spine, spine_time if at is None else "", features)
    source, kept = f"{quote_table(spine)} AS s", "s.*"
    if at is not None:
        spine_time, hidden = RUN_TIME_COLUMN, quote_identifier(RUN_TIME_COLUMN)
        instant_sql, table = _instant(at), quote_table(spine)
        source = f"(SELECT *, {instant_sql} AS {hidden} FROM {table}) AS s"  # nosec B608
        kept = f"s.* EXCLUDE ({hidden})"
    instant = _epoch("s", spine_time)
    aliases = [f"f{index}" for index in range(len(features))]
    taken = ", ".join(_taken(a, f) for a, f in zip(aliases, features, strict=True))
    joins = "\n".join(_join(a, f, instant) for a, f in zip(aliases, features, strict=True))
    return (
        f"SELECT {kept}, {taken}\n"  # nosec B608 -- identifiers quoted
        f"FROM {source}\n"
        f"{joins}\n"
        "ORDER BY ALL"
    )


OUTCOME_MODE_MESSAGE = (
    "an outcome takes `within` or `at`, exactly one: `within` for a window after each spine row's "
    "time, `at` for the outcome at the time a spine column names"
)
"""The refusal of an outcome with both `within` and `at`, or neither."""

SETTLE_MESSAGE = (
    "`settle` must be from zero to 3660 days: set `settle` to zero or more and at most 3660 days"
)
"""The refusal of a wait for late outcomes that is negative or longer than `MAX_WITHIN`."""

OUTCOME_STATES = ("known", "open", "missing")
"""The values of an outcome's state column: an open list (a client keeps a value it does not
know)."""

_OUTCOME = "__lakana_outcome"
"""The struct column the subquery gives each spine row: the first outcome's time and values."""


def _unsafe_name(what: str, name: str) -> None:
    """Refuse a name an identifier may not hold.

    Parameters
    ----------
    what
        What the name is, for the message, such as ``the outcome name``.
    name
        The name.

    Raises
    ------
    ValidationError
        If `name` holds a character an identifier may not hold.
    """
    if unsafe_identifier(name):
        raise ValidationError(
            f"{what} {shown(name)} {IDENTIFIER_MESSAGE}: remove that character from the name"
        )


def _added_columns(
    spine: str, known: Sequence[str], name: str, columns: Sequence[str], *, state: bool
) -> tuple[str, ...]:
    """Name the columns an outcome adds to the spine, refusing a name given twice.

    Parameters
    ----------
    spine
        The spine's dotted name, for the message.
    known
        The spine's columns the builder knows of: its time, its key and an ``at`` column.
    name
        The outcome's name.
    columns
        The outcome's value columns.
    state
        Whether the state column is added.

    Returns
    -------
    tuple of str
        ``<name>_at``, ``<name>_<column>`` per value column and, with `state`,
        ``<name>_state``.

    Raises
    ------
    ValidationError
        If two added names, or an added name and a known spine column, are one name ignoring
        case, as DuckDB binds them.
    """
    added = (
        f"{name}_at",
        *(f"{name}_{column}" for column in columns),
        *((f"{name}_state",) if state else ()),
    )
    seen: dict[str, str] = {}
    for column in added:
        first = seen.get(column.casefold())
        if first is not None:
            raise ValidationError(
                f"the outcome columns {shown(first)} and {shown(column)} have one name (names "
                "are compared ignoring case): give the outcome another name, or take one column "
                "fewer"
            )
        for spine_column in known:
            if spine_column.casefold() == column.casefold():
                raise ValidationError(
                    f"the outcome column {shown(column)} has the name of the spine "
                    f"{shown(spine)}'s column {shown(spine_column)}: give the outcome another name"
                )
        seen[column.casefold()] = column
    return added


def outcome_window_sql(
    spine: str,
    spine_time: str,
    key: Sequence[str],
    outcome: str,
    outcome_time: str,
    *,
    within: timedelta | None = None,
    at: str | None = None,
    name: str,
    columns: Sequence[str] = (),
    settle: timedelta = timedelta(0),
    evaluated_at: datetime | None = None,
) -> str:
    """Find each spine row's outcome: the first one in a window after its time, or one at a time.

    With `within` alone (no value column, no evaluation time) the query is slice 1's: every
    spine column and ``<name>_at``, the first outcome's time in ``(t, t + within]``. Otherwise
    one subquery per spine row takes the first outcome row by ``arg_min`` over its time and then
    its value columns in order (nulls last), so ties resolve the same way on every run, and the
    result adds ``<name>_at``, ``<name>_<column>`` per value column and, with `evaluated_at`,
    ``<name>_state``:

    - ``open`` while `evaluated_at` is before the window's end plus `settle` (in `at` mode, the
      target time plus `settle`): an outcome may still arrive, so "nothing yet" is not "no";
      an outcome after `evaluated_at` is never taken, so an open row shows only what had
      happened by then;
    - ``known`` after it: in `within` mode a null ``<name>_at`` then means nothing happened;
    - ``missing`` for a spine row without a time (or target), and in `at` mode for a known row
      with no outcome row at its target time: not zero, but not there.

    Parameters
    ----------
    spine
        The spine's dotted name.
    spine_time
        The spine's time column; not read in `at` mode (empty there).
    key
        The entity key columns, the same names in the spine and the outcome table.
    outcome
        The outcome table's dotted name.
    outcome_time
        The outcome table's time column.
    within
        How long after the spine time an outcome counts: the window is ``(t, t + within]``.
    at
        The spine column whose time the outcome row must have (``"at the target time"``).
    name
        The outcome's name, the prefix of every added column.
    columns
        The outcome table's value columns to take, in order.
    settle
        How long after the window's end an outcome may still arrive late; zero to `MAX_WITHIN`.
    evaluated_at
        When the outcome is judged (the run's time), written as a UTC literal: a read query may
        not hold a placeholder. `None` adds no state column.

    Returns
    -------
    str
        A read query: every spine column, then the added columns, one row per spine row,
        ``ORDER BY ALL``.

    Raises
    ------
    ValidationError
        If `key` is empty, not exactly one of `within` and `at` is given, `within` is not more
        than zero or exceeds `MAX_WITHIN`, `settle` is negative or exceeds it, `name`, a column
        or `at` has a character an identifier may not hold, or an added column is, ignoring
        case, another added column, the spine time, a key column or `at`.
    """
    _check_key(
        key,
        f"the outcome {shown(outcome)} has no key column: "
        "name the entity key the spine and the outcome table share",
    )
    if (within is None) == (at is None):
        raise ValidationError(OUTCOME_MODE_MESSAGE)
    if within is not None and not timedelta(0) < within <= MAX_WITHIN:
        raise ValidationError(WITHIN_MESSAGE)
    if not timedelta(0) <= settle <= MAX_WITHIN:
        raise ValidationError(SETTLE_MESSAGE)
    _unsafe_name("the outcome name", name)
    for column in columns:
        _unsafe_name("the outcome column", column)
    if at is not None:
        _unsafe_name("the target column", at)
    known = [c for c in (spine_time if at is None else "", *key, at or "") if c]
    added = _added_columns(spine, known, name, columns, state=evaluated_at is not None)
    if within is not None and not columns and evaluated_at is None:
        return _first_outcome_sql(spine, spine_time, key, outcome, outcome_time, within, added[0])
    happened = _epoch("o", outcome_time)
    if within is not None:
        start = _epoch("s", spine_time)
        window = within // _MICROSECOND
        match = f"{happened} > {start} AND {happened} <= {start} + {window}"
        when, end = spine_time, f"{start} + {window} + {settle // _MICROSECOND}"
    else:
        target = cast("str", at)
        match = f"{happened} = {_epoch('s', target)}"
        when, end = target, f"{_epoch('s', target)} + {settle // _MICROSECOND}"
    if evaluated_at is not None:
        # The bound is on the outcome's time column, not on when its row was written: an outcome
        # timed after the run's time stays out, so every attempt reads the same states. A row
        # timed before it but loaded between attempts can still change a retry's values.
        match += f" AND {happened} <= epoch_us({_instant(evaluated_at)})"
    values = [outcome_time, *columns]
    picked = ", ".join(f'"v{i}" := o.{quote_identifier(c)}' for i, c in enumerate(values))
    order = ", ".join(
        f'"k{i}" := ' + (happened if i == 0 else f"o.{quote_identifier(c)}")
        for i, c in enumerate(values)
    )
    first = (
        f"SELECT arg_min(struct_pack({picked}), struct_pack({order}))"  # nosec B608 -- identifiers quoted
        f" FROM {quote_table(outcome)} AS o WHERE {_key_match('o', 's', key)} AND {match}"
    )
    struct = f"s.{quote_identifier(_OUTCOME)}"
    taken = [
        f'{struct}."v{i}" AS {quote_identifier(c)}' for i, c in enumerate(added[: len(values)])
    ]
    if evaluated_at is not None:
        missing = f" WHEN {struct} IS NULL THEN 'missing'" if at is not None else ""
        taken.append(
            f"CASE WHEN s.{quote_identifier(when)} IS NULL THEN 'missing'"
            f" WHEN epoch_us({_instant(evaluated_at)}) < {end} THEN 'open'{missing}"
            f" ELSE 'known' END AS {quote_identifier(added[-1])}"
        )
    return (
        f"SELECT s.* EXCLUDE ({quote_identifier(_OUTCOME)}), {', '.join(taken)}\n"  # nosec B608 -- identifiers quoted
        f"FROM (SELECT s.*, ({first}) AS {quote_identifier(_OUTCOME)}"
        f" FROM {quote_table(spine)} AS s) AS s\n"
        "ORDER BY ALL"
    )


def _first_outcome_sql(
    spine: str,
    spine_time: str,
    key: Sequence[str],
    outcome: str,
    outcome_time: str,
    within: timedelta,
    column: str,
) -> str:
    """Write slice 1's outcome window: the first outcome's time in ``(t, t + within]``.

    Parameters
    ----------
    spine
        The spine's dotted name.
    spine_time
        The spine's time column.
    key
        The entity key columns.
    outcome
        The outcome table's dotted name.
    outcome_time
        The outcome table's time column.
    within
        The window's length.
    column
        The result column, ``<name>_at``.

    Returns
    -------
    str
        The read query.
    """
    at, happened = _epoch("s", spine_time), _epoch("o", outcome_time)
    window = within // _MICROSECOND
    after = f"{happened} > {at} AND {happened} <= {at} + {window}"
    first = (
        f"SELECT min(o.{quote_identifier(outcome_time)}) FROM {quote_table(outcome)} AS o"  # nosec B608 -- identifiers quoted
        f" WHERE {_key_match('o', 's', key)} AND {after}"
    )
    return (
        f"SELECT s.*, ({first}) AS {quote_identifier(column)}"  # nosec B608 -- identifiers quoted
        f" FROM {quote_table(spine)} AS s ORDER BY ALL"
    )
