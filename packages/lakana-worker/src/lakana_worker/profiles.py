"""Profile a read for drift in one aggregate query.

The worker builds the read (a table's new rows, a training set, a scoring set, a run's
predictions) and `profile_sql` wraps it: rows and nulls are counted over every row, and the
percentiles, means, top values and distinct counts come from a seeded reservoir sample of at
most `MAX_SAMPLE_ROWS` rows, so the same data gives the same profile. Every identifier is
quoted and no value is ever written into the SQL; a filter's values are bound as parameters.

This module imports no DuckDB: `read_profile` takes any connection with DuckDB's ``execute``,
so the query can run where the worker runs its other queries.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from lakana_core.drift.profile import (
    KINDS,
    MAX_PROFILE_COLUMNS,
    MAX_SAMPLE_ROWS,
    MAX_VALUE_TEXT,
    QUANTILES,
    TOP_VALUES,
    ColumnProfile,
    Profile,
    build_column,
)
from lakana_core.projects.sql_names import quote_identifier

MAX_SEGMENTS = 100
"""The most segments one read is profiled in."""
SAMPLE_SEED = 42
"""The seed of the reservoir sample, so the same data gives the same profile."""
_RANGED = frozenset({"number", "date", "timestamp"})
_POINTS = "[" + ", ".join(repr(p / 100) for p in range(QUANTILES)) + "]"


class TooManySegments(ValueError):
    """The read has more than `MAX_SEGMENTS` segments."""


class _Result(Protocol):
    """What DuckDB's ``execute`` returns, as far as the profiler reads it."""

    def fetchall(self) -> list[tuple[Any, ...]]:
        """Fetch every row.

        Returns
        -------
        list of tuple
            The rows.
        """
        ...


class Connection(Protocol):
    """A DuckDB connection, as far as the profiler uses it."""

    def execute(self, query: str, parameters: object = None) -> _Result:
        """Run one statement.

        Parameters
        ----------
        query
            The SQL.
        parameters
            The values bound to its ``?`` placeholders.

        Returns
        -------
        object
            The result.
        """
        ...


@dataclass(frozen=True, kw_only=True)
class ProfileRead:
    """A read to profile.

    Parameters
    ----------
    sql
        A ``SELECT`` the worker built.
    columns
        The columns to profile, as (name, kind) in order; at most `MAX_PROFILE_COLUMNS`.
    counts_only
        Names of the columns that get counts only (compared ignoring case).
    segment_by
        Columns whose values split the read into segments, each profiled on its own.
    where
        A condition on the read's rows with ``?`` placeholders, or `None`.
    params
        The values bound to the placeholders of ``where``.
    """

    sql: str
    columns: Sequence[tuple[str, str]]
    counts_only: frozenset[str] = frozenset()
    segment_by: Sequence[str] = ()
    where: str | None = None
    params: Sequence[object] = field(default=())

    def hidden(self, name: str) -> bool:
        """Say whether a column gets counts only.

        Parameters
        ----------
        name
            The column.

        Returns
        -------
        bool
            Whether its name is in ``counts_only``, ignoring case.
        """
        return name.casefold() in {n.casefold() for n in self.counts_only}


def _value(column: str, kind: str) -> str:
    """Write a column's values as numbers.

    Parameters
    ----------
    column
        The quoted column.
    kind
        ``number``, ``date`` or ``timestamp``.

    Returns
    -------
    str
        A ``DOUBLE``: dates as days since 1970-01-01, timestamps as microseconds.
    """
    if kind == "date":
        return f"CAST(date_diff('day', DATE '1970-01-01', {column}) AS DOUBLE)"
    if kind == "timestamp":
        return f"CAST(epoch_us({column}) AS DOUBLE)"
    return f"CAST({column} AS DOUBLE)"


def _finite(column: str, kind: str) -> str:
    """Write the test of a finite value.

    Parameters
    ----------
    column
        The quoted column.
    kind
        ``number``, ``date`` or ``timestamp``.

    Returns
    -------
    str
        A condition, true for a finite value.
    """
    return f"isfinite({column if kind in {'date', 'timestamp'} else _value(column, kind)})"


def _check(read: ProfileRead) -> None:
    """Refuse a read the profiler cannot describe.

    Parameters
    ----------
    read
        The read.

    Raises
    ------
    ValueError
        For more than `MAX_PROFILE_COLUMNS` columns or an unknown kind.
    """
    if len(read.columns) > MAX_PROFILE_COLUMNS:
        raise ValueError(
            f"a profile holds at most {MAX_PROFILE_COLUMNS} columns, not {len(read.columns)}"
        )
    for name, kind in read.columns:
        if kind not in KINDS:
            raise ValueError(f"column {name} has kind {kind!r}, not one of {', '.join(KINDS)}")


def profile_sql(read: ProfileRead, *, sample_rows: int | None = None) -> tuple[str, list[object]]:
    """Write the query that profiles a read.

    One row per segment (one row without segments): the segment's values ``g0`` …,
    ``row_count``, ``sampled``, and per column ``i`` its nulls ``n<i>``; a ranged column also
    its non-finite rows ``f<i>``, percentiles ``q<i>``, mean ``m<i>`` and sampled finite values
    ``v<i>``; a category column its sampled non-null rows ``k<i>``, distinct count ``d<i>`` and
    top values ``t<i>``. At most
    `MAX_SEGMENTS` + 1 rows come back.

    Parameters
    ----------
    read
        The read.
    sample_rows
        The most rows the values come from; `MAX_SAMPLE_ROWS` by default.

    Returns
    -------
    tuple
        The SQL and the values bound to its placeholders.
    """
    # Every name in the SQL below is quoted by `quote_identifier`, every number is an int this
    # module formats, the read and its filter are SQL the worker built, and values are bound.
    _check(read)
    size = int(MAX_SAMPLE_ROWS if sample_rows is None else sample_rows)
    segments = [quote_identifier(name) for name in read.segment_by]
    keys = [f"g{i}" for i in range(len(segments))]
    picked = "".join(f"{name} AS {key}, " for name, key in zip(segments, keys, strict=True))
    where = "" if read.where is None else f" WHERE ({read.where})"
    source = f"SELECT * FROM ({read.sql}) AS profiled_read{where}"  # nosec B608
    by = f" GROUP BY {', '.join(segments)}" if segments else ""
    top_by = f" GROUP BY {', '.join(keys)}" if keys else ""
    counts = ["count(*) AS row_count"]
    stats = ["count(*) AS sampled"]
    tops: list[str] = []
    out = [*(f"c.{k}" for k in keys), "c.row_count", "st.sampled"]
    for i, (name, kind) in enumerate(read.columns):
        column = quote_identifier(name)
        counts.append(f"count(*) - count({column}) AS n{i}")
        out.append(f"c.n{i}")
        if read.hidden(name) or kind == "other":
            continue
        if kind in _RANGED:
            finite = _finite(column, kind)
            counts.append(f"count(*) FILTER (WHERE {column} IS NOT NULL AND NOT {finite}) AS f{i}")
            stats.append(
                f"quantile_cont({_value(column, kind)}, {_POINTS}) FILTER (WHERE {finite}) AS q{i}"
            )
            stats.append(f"avg({_value(column, kind)}) FILTER (WHERE {finite}) AS m{i}")
            stats.append(f"count(*) FILTER (WHERE {finite}) AS v{i}")
            out.extend([f"c.f{i}", f"st.q{i}", f"st.m{i}", f"st.v{i}"])
            continue
        stats.append(f"count({column}) AS k{i}")
        stats.append(f"approx_count_distinct({column}) AS d{i}")
        partition = f"PARTITION BY {', '.join(keys)} " if keys else ""
        tops.append(
            f"t{i} AS (SELECT {''.join(k + ', ' for k in keys)}"  # nosec B608
            f"list(struct_pack(v := v, n := n) ORDER BY n DESC, v) AS t FROM ("
            f"SELECT *, row_number() OVER ({partition}ORDER BY n DESC, v) AS r FROM ("
            f"SELECT {picked}left(CAST({column} AS VARCHAR), {MAX_VALUE_TEXT}) AS v, "
            f"count(*) AS n FROM s WHERE {column} IS NOT NULL GROUP BY ALL)) "
            f"WHERE r <= {TOP_VALUES}{top_by})"
        )
        out.extend([f"st.k{i}", f"st.d{i}", f"t{i}.t"])

    def joined(alias: str) -> str:
        """Join one part on the segment.

        Parameters
        ----------
        alias
            The part.

        Returns
        -------
        str
            The join.
        """
        on = " AND ".join(f"c.{k} IS NOT DISTINCT FROM {alias}.{k}" for k in keys) or "TRUE"
        return f" LEFT JOIN {alias} ON {on}"

    parts = [
        f"src AS ({source})",
        f"c AS (SELECT {picked}{', '.join(counts)} FROM src{by})",  # nosec B608
        f"s AS MATERIALIZED (SELECT * FROM src USING SAMPLE {size} ROWS "  # nosec B608
        f"(reservoir, {SAMPLE_SEED}))",
        f"st AS (SELECT {picked}{', '.join(stats)} FROM s{by})",  # nosec B608
        *tops,
    ]
    sql = (
        f"WITH {', '.join(parts)} SELECT {', '.join(out)} FROM c"  # nosec B608
        f"{joined('st')}{''.join(joined(top.split(' ', 1)[0]) for top in tops)}"
        f" LIMIT {MAX_SEGMENTS + 1}"
    )
    return sql, list(read.params)


def _column(
    read: ProfileRead, name: str, kind: str, rows: int, values: Iterable[Any]
) -> ColumnProfile:
    """Build one column from its fields of the result row.

    Parameters
    ----------
    read
        The read.
    name
        The column.
    kind
        Its kind.
    rows
        The segment's rows.
    values
        The column's fields, in the order `profile_sql` writes them.

    Returns
    -------
    ColumnProfile
        The column.
    """
    fields = iter(values)
    nulls = int(next(fields) or 0)
    if read.hidden(name) or kind == "other":
        return build_column(name, kind, rows=rows, nulls=nulls, counts_only=read.hidden(name))
    if kind in _RANGED:
        not_finite, quantiles, mean, finite = (next(fields) for _ in range(4))
        return build_column(
            name, kind, rows=rows, nulls=nulls, not_finite=int(not_finite or 0),
            quantiles=quantiles, mean=mean, values=int(finite or 0),
        )  # fmt: skip
    sampled, distinct, top = next(fields), next(fields), next(fields) or []
    pairs = [(entry["v"], int(entry["n"])) for entry in top]
    return build_column(
        name, kind, rows=rows, nulls=nulls, top=pairs,
        other=int(sampled or 0) - sum(n for _, n in pairs), distinct=int(distinct or 0),
        values=int(sampled or 0),
    )  # fmt: skip


def _widths(read: ProfileRead) -> list[int]:
    """Count each column's fields in the result row.

    Parameters
    ----------
    read
        The read.

    Returns
    -------
    list of int
        One width per column.
    """
    return [
        1 if read.hidden(name) or kind == "other" else 5 if kind in _RANGED else 4
        for name, kind in read.columns
    ]


def profiles_from_rows(
    read: ProfileRead, rows: Sequence[Sequence[Any]], *, sample_rows: int | None = None
) -> dict[tuple[Any, ...], Profile]:
    """Build the profiles from the rows `profile_sql`'s query returned.

    Parameters
    ----------
    read
        The read.
    rows
        The result rows.
    sample_rows
        The sample size the query was written with; `MAX_SAMPLE_ROWS` by default.

    Returns
    -------
    dict
        The profile per segment, keyed by the segment's values; ``()`` without segments.

    Raises
    ------
    TooManySegments
        When the read has more than `MAX_SEGMENTS` segments.
    """
    if len(rows) > MAX_SEGMENTS:
        raise TooManySegments(f"the read has more than {MAX_SEGMENTS} segments")
    size = MAX_SAMPLE_ROWS if sample_rows is None else sample_rows
    keys = len(read.segment_by)
    total = sum(int(row[keys]) for row in rows)
    found: dict[tuple[Any, ...], Profile] = {}
    for row in rows:
        segment, count, sampled = tuple(row[:keys]), int(row[keys]), row[keys + 1]
        place = keys + 2
        columns = []
        for (name, kind), width in zip(read.columns, _widths(read), strict=True):
            columns.append(_column(read, name, kind, count, row[place : place + width]))
            place += width
        found[segment] = Profile(
            rows=count,
            sampled=int(sampled or 0) if total > size else None,
            columns=tuple(columns),
        )
    return found


def read_profile(connection: Connection, read: ProfileRead) -> dict[tuple[Any, ...], Profile]:
    """Profile a read.

    Parameters
    ----------
    connection
        Where to run the query: a DuckDB connection that can read the read's tables.
    read
        The read.

    Returns
    -------
    dict
        The profile per segment, keyed by the segment's values; ``()`` without segments.
    """
    size = MAX_SAMPLE_ROWS
    sql, params = profile_sql(read, sample_rows=size)
    rows = connection.execute(sql, params).fetchall()
    return profiles_from_rows(read, rows, sample_rows=size)
