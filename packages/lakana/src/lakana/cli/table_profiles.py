"""`lakana table profile *`: a table's drift profiles, one per profiled write (#341)."""

from __future__ import annotations

import shlex
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Annotated

import typer

from lakana._models import ColumnProfile, TableDrift, TableProfile
from lakana.cli import _output
from lakana.cli._paging import CURSOR, PAGE_LIMIT, more_results
from lakana.cli._state import CliError, resolve_environment, state_of

profile_app = typer.Typer(
    help=(
        "List a table's drift profiles, or show one column by column. A table whose header has "
        "drift: is profiled after each write."
    ),
    no_args_is_help=True,
)

_ENV = Annotated[str | None, typer.Option("--env", help="Environment (default: the profile's).")]
_NAME = Annotated[str, typer.Argument(help="The table, as namespace.name: gold.orders.")]
_TOP_SHOWN = 3
"""The most common values `profile show` names per column."""
_EPOCH = date(1970, 1, 1)


def _none_yet(name: str) -> str:
    """Say that a table has no profile yet, and how it gets one.

    Parameters
    ----------
    name
        The table's qualified name.

    Returns
    -------
    str
        The sentence.
    """
    return (
        f"No profiles of {_output.inline(name)} yet. A table is profiled after a write when its "
        "header has drift:."
    )


@profile_app.command("list")
def list_profiles(
    ctx: typer.Context,
    name: _NAME,
    env: _ENV = None,
    limit: PAGE_LIMIT = None,
    cursor: CURSOR = None,
) -> None:
    """List table NAME's drift profiles (namespace.name), newest snapshot first.

    Each line shows the snapshot whose added rows were profiled, when, how many rows, how many
    the values were sampled from (empty when every row was read), and whether drift:
    reference: names the profile. `lakana table profile show NAME SNAPSHOT` shows its columns.
    The last line names the command for the next page when there is one. `--output json`
    prints the page: `{"items": [...], "next_cursor": ...}`.

    Parameters
    ----------
    ctx
        The Typer context.
    name
        The table, as `namespace.name`.
    env
        The environment.
    limit
        `--limit`: the most profiles on the page.
    cursor
        `--cursor`: where to go on from.
    """
    state = state_of(ctx)
    page = state.client().tables.profiles.list(
        resolve_environment(state, env), name, limit=limit, cursor=cursor
    )
    if state.output == "json":
        _output.print_json(page)
    elif not page.items and cursor is None:
        _output.emit(state, _none_yet(name))
    else:
        _output.emit(
            state,
            page.items,
            columns=["snapshot_id", "profiled_at", "rows", "sampled", "reference"],
        )
    more_results(
        state,
        ["lakana", "table", "profile", "list", shlex.quote(_output.inline(name))],
        {"--env": env, "--limit": limit},
        page.next_cursor,
    )


def _value(kind: str, value: float) -> str:
    """Write one value of a profile as a person reads it.

    Parameters
    ----------
    kind
        The column's kind: a date is days since 1970-01-01, a timestamp microseconds UTC.
    value
        The value.

    Returns
    -------
    str
        A date, a time in UTC, or the number in at most six significant digits; the number
        when a date or time is out of range.
    """
    try:
        if kind == "date":
            return (_EPOCH + timedelta(days=int(value))).isoformat()
        if kind == "timestamp":
            moment = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(microseconds=int(value))
            return moment.strftime("%Y-%m-%d %H:%M UTC")
    except OverflowError:
        pass
    return f"{value:g}"


def _values(column: ColumnProfile) -> str:
    """Sum up the values of one column in a few words.

    Parameters
    ----------
    column
        The column as shown to you.

    Returns
    -------
    str
        ``values hidden``, ``counts only``, the median and the 10th to 90th percentile, the
        most common values with their counts, or nothing.
    """
    if column.values_hidden:
        return "values hidden"
    if column.counts_only:
        return "counts only"
    if column.quantiles is not None and len(column.quantiles) == 101:
        q = column.quantiles
        median, low, high = (_value(column.kind, q[p]) for p in (50, 10, 90))
        return f"median {median}, p10\N{EN DASH}p90 {low}\N{EN DASH}{high}"
    if column.top:
        return ", ".join(
            f"{_output.inline(top.value, 40)} {top.count}" for top in column.top[:_TOP_SHOWN]
        )
    return ""


@dataclass(frozen=True)
class _ColumnLine:
    """One line of `lakana table profile show`.

    Parameters
    ----------
    column
        The column's name.
    kind
        Its kind.
    rows
        Its rows.
    nulls
        Its share of nulls, or empty when hidden.
    values
        Its values in a few words.
    """

    column: str
    kind: str
    rows: int
    nulls: str
    values: str


def column_line(column: ColumnProfile) -> _ColumnLine:
    """Turn a profiled column into its line.

    Parameters
    ----------
    column
        The column.

    Returns
    -------
    _ColumnLine
        The line.
    """
    nulls = ""
    if column.nulls is not None and column.rows:
        nulls = f"{column.nulls / column.rows * 100:.1f} %"
    return _ColumnLine(column.name, column.kind, column.rows, nulls, _values(column))


def _heading(profile: TableProfile) -> str:
    """Say which snapshot a profile is of, and what it read.

    Parameters
    ----------
    profile
        The profile.

    Returns
    -------
    str
        The first line of `lakana table profile show`.
    """
    when = profile.profiled_at.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")
    read = "the stored profile cannot be read"
    if profile.rows is not None:
        read = f"{profile.rows} rows, " + (
            "every row read" if profile.sampled is None else f"values from {profile.sampled}"
        )
    reference = " It is the drift: reference." if profile.reference else ""
    return f"Snapshot {profile.snapshot_id}, profiled {when}: {read}.{reference}"


@profile_app.command("show")
def show_profile(
    ctx: typer.Context,
    name: _NAME,
    snapshot: Annotated[
        int | None,
        typer.Argument(help="The snapshot profiled; the newest snapshot's profile when left out."),
    ] = None,
    env: _ENV = None,
) -> None:
    """Show a drift profile of table NAME (namespace.name), one line per column.

    Each line gives the column's kind, rows and share of nulls, and its values: the median and
    the 10th to 90th percentile of a number, date or time, or the three most common values of
    a text. A column under a mask, or every column under a row filter that applies to you,
    shows `values hidden`. `--output json` prints the whole profile, with all 101 percentiles
    and the 20 most common values.

    Parameters
    ----------
    ctx
        The Typer context.
    name
        The table, as `namespace.name`.
    snapshot
        The snapshot; the newest snapshot's profile when `None`.
    env
        The environment.

    Raises
    ------
    CliError
        Exit code 6 when no snapshot is given and the table has no profile yet.
    """
    state = state_of(ctx)
    environment = resolve_environment(state, env)
    profiles = state.client().tables.profiles
    if snapshot is None:
        newest = profiles.list(environment, name, limit=1).items
        if not newest or newest[0].snapshot_id is None:
            raise CliError(_none_yet(name), 6, kind="NotFound")
        snapshot = newest[0].snapshot_id
    found = profiles.get(environment, name, snapshot)
    if state.output == "json":
        _output.emit(state, found)
        return
    _output.emit(state, _heading(found))
    _output.emit(
        state,
        [column_line(column) for column in found.columns or ()],
        flexible=["values"],
    )


def _every(seconds: int) -> str:
    """Write the time between two profiles as `drift: every:` takes it.

    Parameters
    ----------
    seconds
        The time.

    Returns
    -------
    str
        Days, hours or seconds, such as ``1h``.
    """
    for unit, size in (("d", 86_400), ("h", 3_600)):
        if seconds and seconds % size == 0:
            return f"{seconds // size}{unit}"
    return f"{seconds}s"


def drift_line(drift: TableDrift) -> str:
    """Say what a table's `drift:` does, for `lakana table get`.

    Parameters
    ----------
    drift
        The deployed config.

    Returns
    -------
    str
        The line, one line whatever the names hold.
    """
    if drift.columns is None:
        columns = "its columns"
    elif isinstance(drift.columns, str):
        columns = "all columns"
    else:
        columns = ", ".join(drift.columns) or "no columns"
    reference = (
        "the previous profile"
        if drift.reference in {"previous", None}
        else f"the profile at {drift.reference}"
    )
    threshold = "?" if drift.threshold is None else f"{drift.threshold:g}"
    every = "?" if drift.every is None else _every(drift.every)
    return _output.inline(
        f"Drift: {columns} against {reference}, alerts from PSI {threshold}, at most "
        f"every {every}.",
        1000,
    )
