"""Compare the outcomes of an A/B test's groups: `compare_groups`.

`compare_groups` takes the rows of a prediction table with the outcome joined (usually what an
input ``lakana.outcome_set(...)`` gives) and returns, per group, the outcome's rate or mean, the
difference from the control group with a confidence interval, and the counts it rests on. It
gives intervals, not verdicts: a person decides. Pure pyarrow, like `lakana.evaluation`; the
columns it returns do not change without a major release.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from statistics import NormalDist
from typing import TYPE_CHECKING, Any, cast, overload

import pyarrow as pa
import pyarrow.compute as _compute

from lakana.evaluation import _decoded, _names, _numbers, _plain, _table, found_text

if TYPE_CHECKING:
    import polars as pl

KINDS = ("proportion", "mean")
"""The kinds of outcome `compare_groups` knows; an open list that a later release may extend."""

STATES = ("ok", "too_few")
"""The values of the answer's ``state``; an open list that a later release may extend."""

OUTPUT_COLUMNS = (
    "rows",
    "open",
    "missing",
    "value",
    "difference",
    "lower",
    "upper",
    "relative",
    "state",
)
"""The columns `compare_groups` adds after the columns of `by` and the group column."""

MIN_ROWS = 30
"""The fewest compared rows a group needs for an interval."""

MIN_EACH_OUTCOME = 5
"""For a proportion, the fewest rows of each outcome (0 and 1) a group needs for an interval."""

_LEVEL_RANGE = "level must be a number above 0.5 and at most 0.999, such as 0.95"
_WAITING_STATES = ("known", "missing")
"""The states of an outcome set that do not wait; any other value is counted as ``open``."""

# pyarrow.compute makes its functions when it is imported, so a type checker sees none of them.
pc: Any = _compute


@dataclass(frozen=True)
class _Counts:
    """What one group of one comparison rests on.

    Parameters
    ----------
    rows
        The compared rows.
    open
        The rows whose outcome may still come.
    missing
        The rows without an outcome that will not come.
    total
        The sum of the compared outcomes.
    variance
        Their sample variance; `None` for fewer than two rows.
    spread
        Whether the compared outcomes hold more than one value.
    """

    rows: int = 0
    open: int = 0
    missing: int = 0
    total: float = 0.0
    variance: float | None = None
    spread: bool = False

    @property
    def value(self) -> float | None:
        """The rate or the mean; `None` without a compared row."""
        return self.total / self.rows if self.rows else None

    def enough(self, kind: str) -> bool:
        """Tell whether the group has enough rows for an interval.

        Parameters
        ----------
        kind
            ``proportion`` or ``mean``.

        Returns
        -------
        bool
            At least `MIN_ROWS` rows, and for a proportion at least `MIN_EACH_OUTCOME` of each
            outcome.
        """
        if self.rows < MIN_ROWS:
            return False
        return kind == "mean" or min(self.total, self.rows - self.total) >= MIN_EACH_OUTCOME


def _kind(kind: object) -> str:
    """Check the kind.

    Parameters
    ----------
    kind
        What the caller gave.

    Returns
    -------
    str
        The kind.

    Raises
    ------
    ValueError
        For a kind that is not one of `KINDS`.
    """
    if isinstance(kind, str) and kind in KINDS:
        return kind
    raise ValueError(
        f'kind must be "proportion" or "mean", not {kind!r}; a later release may add more'
    )


def _quantile(level: object) -> float:
    """Check the level and find its normal quantile.

    Parameters
    ----------
    level
        What the caller gave.

    Returns
    -------
    float
        The quantile of ``(1 + level) / 2`` of the standard normal distribution.

    Raises
    ------
    ValueError
        Unless it is a number (not a boolean) above 0.5 and at most 0.999.
    """
    if isinstance(level, int | float) and not isinstance(level, bool) and 0.5 < level <= 0.999:
        return NormalDist().inv_cdf((1 + level) / 2)
    raise ValueError(_LEVEL_RANGE)


def _text(value: object, argument: str, extra: str = "") -> None:
    """Check that a column name is text.

    Parameters
    ----------
    value
        What the caller gave.
    argument
        The argument's name, for a message.
    extra
        What the message adds.

    Raises
    ------
    ValueError
        For anything but a string.
    """
    if not isinstance(value, str):
        raise ValueError(f"{argument}= must be a column name{extra}")


def _check_columns(
    table: pa.Table, wanted: list[tuple[str, str]], state: str | None, group: str, by: list[str]
) -> None:
    """Check the columns `compare_groups` was asked to read.

    Parameters
    ----------
    table
        The frame.
    wanted
        Each column to read, with the argument that names it.
    state
        The state column, if any.
    group
        The group column.
    by
        The columns to compare by.

    Raises
    ------
    ValueError
        For a missing column, a group or `by` column with a name of `OUTPUT_COLUMNS`, and a
        column named twice among the group and `by`.
    """
    for argument, name in [*wanted, *(("state", state),) * (state is not None)]:
        if name not in table.column_names:
            hint = (
                "; give the outcome set's state column, or state=None to compare every row"
                if argument == "state"
                else ""
            )
            raise ValueError(
                f"the frame has no column {name!r} ({argument}=); it has "
                + ", ".join(table.column_names)
                + hint
            )
    for argument, names in (("group", [group]), ("by", by)):
        for name in names:
            if name in OUTPUT_COLUMNS:
                raise ValueError(
                    f"{argument}= names {name!r}, which compare_groups writes itself; "
                    "rename that column first"
                )
    seen: set[str] = set()
    for name in [group, *by]:
        if name in seen:
            raise ValueError(
                f"{name!r} is named twice; name the group column once, and each column of by= once"
            )
        seen.add(name)


def _outcomes(table: pa.Table, outcome: str, kind: str) -> pa.Array:
    """Read the outcome as floats, NaN as null.

    Parameters
    ----------
    table
        The frame.
    outcome
        The outcome column.
    kind
        ``proportion`` or ``mean``.

    Returns
    -------
    pyarrow.Array
        The outcomes as float64.

    Raises
    ------
    ValueError
        For values that are not numbers, an infinite value, and for a proportion any value but
        0 and 1, naming the values found.
    """
    what = f"outcome column {outcome!r}"
    floats = _numbers(table.column(outcome).combine_chunks(), what)
    floats = pc.if_else(pc.is_nan(floats), None, floats)
    if kind == "proportion":
        found = pc.drop_null(pc.unique(floats))
        if not pc.all(pc.is_in(found, pa.array([0.0, 1.0]))).as_py():
            original = pc.drop_null(pc.unique(table.column(outcome).combine_chunks()))
            raise ValueError(
                f'{what} must hold 0 and 1 or true and false for kind="proportion", and holds '
                f'{found_text(original)}; map it to 0 and 1, or use kind="mean"'
            )
    return floats


def _first_rows(
    table: pa.Table, keep: pa.Array, keys: list[str], unit: list[str], time: str, group: str
) -> pa.Array:
    """Keep each unit's earliest row by time.

    Parameters
    ----------
    table
        The frame.
    keep
        The rows that have a group.
    keys
        The columns of `by`, within which each unit counts once.
    unit
        The entity key columns.
    time
        The time column.
    group
        The group column.

    Returns
    -------
    pyarrow.Array
        True on each unit's earliest row; ties go to the arm first in order, then to the
        earlier row.

    Raises
    ------
    ValueError
        For a null unit or a null time.
    """
    for name in [*unit, time]:
        nulls = table.column(name).null_count
        if nulls:
            noun = "row" if nulls == 1 else "rows"
            need = "the key of its entity" if name in unit else "its time, to find the first one"
            raise ValueError(
                f"{'unit' if name in unit else 'time'} column {name!r} holds a null in {nulls} "
                f"{noun}; with unit= each row needs {need}, or leave unit= out"
            )
    index = "row"  # the other columns are c0, c1, …, so it cannot clash
    names = [*keys, *unit, time, group]
    columns = {f"c{i}": _plain(_decoded(table.column(name))) for i, name in enumerate(names)}
    rows = pa.table({**columns, index: pa.array(range(table.num_rows), pa.int64())}).filter(keep)
    order = [(f"c{len(names) - 2}", "ascending"), (f"c{len(names) - 1}", "ascending")]
    rows = rows.sort_by([*order, (index, "ascending")])
    first = rows.group_by(
        [f"c{i}" for i in range(len(keys) + len(unit))], use_threads=False
    ).aggregate([(index, "first")])
    return pc.is_in(pa.array(range(table.num_rows), pa.int64()), first.column(f"{index}_first"))


def _interval(kind: str, arm: _Counts, control: _Counts, z: float) -> tuple[float, float]:
    """Find the interval of the difference of two groups that have enough rows.

    Parameters
    ----------
    kind
        ``proportion`` (Newcombe's hybrid score interval) or ``mean`` (Welch's, with the
        normal quantile).
    arm
        The arm's counts.
    control
        The control's counts.
    z
        The normal quantile of the level.

    Returns
    -------
    tuple of float
        The lower and the upper bound.
    """
    p1, p2 = cast("float", arm.value), cast("float", control.value)
    difference = p1 - p2
    if kind == "mean":
        error = math.sqrt(
            cast("float", arm.variance) / arm.rows + cast("float", control.variance) / control.rows
        )
        return difference - z * error, difference + z * error
    low1, high1 = _wilson(p1, arm.rows, z)
    low2, high2 = _wilson(p2, control.rows, z)
    return (
        difference - math.hypot(p1 - low1, high2 - p2),
        difference + math.hypot(high1 - p1, p2 - low2),
    )


def _wilson(p: float, n: int, z: float) -> tuple[float, float]:
    """Find the Wilson score interval of a proportion.

    Parameters
    ----------
    p
        The proportion.
    n
        The rows it was counted on.
    z
        The normal quantile of the level.

    Returns
    -------
    tuple of float
        The lower and the upper bound.
    """
    scale = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / scale
    half = z / scale * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return centre - half, centre + half


def _counts(
    table: pa.Table,
    outcomes: pa.Array,
    states: pa.Array | None,
    keep: pa.Array,
    keys: list[str],
    group: str,
) -> tuple[dict[tuple[object, ...], dict[object, _Counts]], list[object], list[tuple[object, ...]]]:
    """Count each group's rows per combination of `by`.

    Parameters
    ----------
    table
        The frame.
    outcomes
        The outcome as floats.
    states
        The outcome state as text; `None` to compare every row.
    keep
        The rows that take part.
    keys
        The columns of `by`.
    group
        The group column.

    Returns
    -------
    tuple
        The counts by `by` value and group, the groups found, and the `by` values found in
        order, nulls last.
    """
    known = (
        pa.repeat(pa.scalar(True), len(outcomes)) if states is None else pc.equal(states, "known")
    )
    known = pc.fill_null(known, False)
    compared = pc.and_(known, pc.is_valid(outcomes))
    waiting = (
        pa.repeat(pa.scalar(False), len(outcomes))
        if states is None
        else pc.invert(pc.fill_null(pc.is_in(states, pa.array(_WAITING_STATES)), False))
    )
    missing = pc.and_(pc.invert(compared), pc.invert(waiting))
    names = [*keys, group]
    rows = pa.table(
        {
            **{f"c{i}": _plain(_decoded(table.column(n))) for i, n in enumerate(names)},
            "value": pc.if_else(compared, outcomes, None),
            "open": pc.cast(waiting, pa.int64()),
            "missing": pc.cast(missing, pa.int64()),
        }
    ).filter(keep)
    found = rows.group_by([f"c{i}" for i in range(len(names))], use_threads=False).aggregate(
        [
            ("value", "count"),
            ("value", "sum"),
            ("value", "variance", pc.VarianceOptions(ddof=1)),
            ("value", "min"),
            ("value", "max"),
            ("open", "sum"),
            ("missing", "sum"),
        ]
    )
    counts: dict[tuple[object, ...], dict[object, _Counts]] = {}
    for item in found.to_pylist():
        key = tuple(item[f"c{i}"] for i in range(len(keys)))
        counts.setdefault(key, {})[item[f"c{len(keys)}"]] = _Counts(
            rows=item["value_count"],
            open=item["open_sum"],
            missing=item["missing_sum"],
            total=item["value_sum"] or 0.0,
            variance=item["value_variance"],
            spread=item["value_min"] != item["value_max"],
        )
    arms = sorted(
        rows.column(f"c{len(keys)}").unique().to_pylist(), key=lambda v: (str(type(v)), v)
    )
    if not keys:
        return counts, arms, [()]
    columns = [f"c{i}" for i in range(len(keys))]
    order = (
        rows.select(columns)
        .group_by(columns, use_threads=False)
        .aggregate([])
        .sort_by([(c, "ascending") for c in columns])
    )
    return counts, arms, [tuple(r[c] for c in columns) for r in order.to_pylist()]


# jscpd:ignore-start -- the two overloads differ only in the frame's type, which they must name
@overload
def compare_groups(
    frame: pa.Table,
    *,
    outcome: str,
    kind: str,
    group: str = ...,
    control: str = ...,
    unit: str | Sequence[str] | None = ...,
    time: str = ...,
    by: str | Sequence[str] = ...,
    state: str | None = ...,
    level: float = ...,
) -> pa.Table: ...


@overload
def compare_groups(
    frame: pl.DataFrame,
    *,
    outcome: str,
    kind: str,
    group: str = ...,
    control: str = ...,
    unit: str | Sequence[str] | None = ...,
    time: str = ...,
    by: str | Sequence[str] = ...,
    state: str | None = ...,
    level: float = ...,
) -> pl.DataFrame: ...


# jscpd:ignore-end


def compare_groups(
    frame: pa.Table | pl.DataFrame,
    *,
    outcome: str,
    kind: str,
    group: str = "ab_group",
    control: str = "champion",
    unit: str | Sequence[str] | None = None,
    time: str = "scored_at",
    by: str | Sequence[str] = (),
    state: str | None = "outcome_state",
    level: float = 0.95,
) -> pa.Table | pl.DataFrame:
    """Compare the outcome of each group of an A/B test with the control group's.

    Give it the rows of a prediction table with the outcome joined, usually an input
    ``lakana.outcome_set(spine="gold.churn_scores", outcome="gold.fact_churn_outcome",
    within="30d", columns=["churned"])``, and write what it returns to a table:
    ``lakana.compare_groups(rows.filter(pl.col("act")), outcome="outcome_churned",
    kind="proportion", unit="customer_id")``. Give it the rows acted on (``act``), or each
    entity's rows count once per version that scored them.

    Only rows whose `state` is ``known`` are compared. A row whose state is ``missing`` is
    counted in ``missing``. Every other row, ``open`` or of a state this release does not know
    (or null), is counted in ``open``: its outcome may still come, and is not a "no". A known
    row without a value (null or NaN) is what an outcome set gives when nothing happened in the
    window, as with a table that records only cancellations: for a proportion it counts as 0
    ("did not happen"); for a mean there is no value to average, so it is counted in
    ``missing`` (fill it first, such as with 0 for "no purchase, no revenue", when that is what
    it means). With `state` `None` every row is known. Rows without a group (scored when no
    test stood) take part in nothing. With `unit`, each entity counts once, by its earliest row
    by `time` (its first exposure); without it every row counts, and an entity scored many
    times makes the interval too narrow.

    The answer has one row per combination of `by` and group: the columns of `by` and the group
    column (with their types), then ``rows`` (the compared rows), ``open``, ``missing``,
    ``value`` (the rate of 1 for a proportion, the mean for a mean), and for every group but the
    control ``difference`` (its value minus the control's), ``lower`` and ``upper`` (the
    interval of the difference at `level`: Newcombe's hybrid score interval for a proportion,
    Welch's with the normal quantile, slightly narrower than the t interval for small groups,
    for a mean) and ``relative`` (the difference over the control's value; null when that is
    0). ``state`` is ``ok``, or ``too_few`` when the group or the control has fewer than 30
    compared rows, for a proportion fewer than 5 rows of either outcome, and for a mean when
    both groups hold a single value each (no spread to judge); then ``lower`` and ``upper`` are
    null. The states are an open list. Combinations
    come in the order of the values of `by`, nulls last; within one, the control first and then
    the other groups in order. A group without a row in one combination has a row with
    ``rows`` 0.

    There are no p-values: looking every day and stopping at the first good interval makes a
    false "win" far more likely than `level` says. Decide the length of the test first.

    Parameters
    ----------
    frame
        The rows, a pyarrow Table or a polars DataFrame; the answer is of the same type.
    outcome
        The outcome column, such as ``outcome_churned``.
    kind
        ``"proportion"`` (an outcome of 0 and 1, or false and true) or ``"mean"`` (any
        number).
    group
        The column that holds each row's group; ``ab_group`` by default.
    control
        The group the others are compared with; ``champion`` by default.
    unit
        The column or columns that key an entity, such as ``customer_id``, to count each entity
        once; `None` counts every row.
    time
        With `unit`, the column whose earliest value picks each entity's row; ties go to the
        group first in order, then to the earlier row. A null time is refused.
    by
        The column or columns to compare by, such as a forecast's horizon; each combination is
        compared on its own.
    state
        The outcome set's state column. With `None` every row counts as known: for a
        proportion a null counts as 0, for a mean it is counted in ``missing``.
    level
        The confidence level of the intervals, above 0.5 and at most 0.999.

    Returns
    -------
    pyarrow.Table or polars.DataFrame
        One row per combination of `by` and group.

    Raises
    ------
    TypeError
        For a frame that is neither a pyarrow Table nor a polars DataFrame.
    ValueError
        For a kind that is not ``proportion`` or ``mean``, a level out of its range, a column
        name that is not text or a column the frame does not have, a group or `by` column named
        like an output column or named twice, an outcome that is not a number, a proportion
        with a value but 0 and 1 (naming the values found), a null unit or (with `unit`) a null
        time, and a frame without a
        row in the control group (naming the groups found).
    """
    checked_kind, z = _kind(kind), _quantile(level)
    for argument, value in (("outcome", outcome), ("group", group), ("time", time)):
        _text(value, argument)
    if state is not None:
        _text(state, "state", ", or None to compare every row")
    if not isinstance(control, str):
        raise ValueError('control= must be the name of a group, such as "champion"')
    table, polars_in = _table(frame)
    keys = _names(by, "by")
    units = [] if unit is None else _names(unit, "unit")
    wanted = [("outcome", outcome), ("group", group), *(("by", n) for n in keys)]
    wanted += [*(("unit", n) for n in units), *(("time", time),) * bool(units)]
    _check_columns(table, wanted, state, group, keys)
    outcomes = _outcomes(table, outcome, checked_kind)
    if checked_kind == "proportion":
        # A known row without a value did not happen (an outcome set's `within` gives no event a
        # null): for a rate that is a 0, not a missing value.
        outcomes = pc.fill_null(outcomes, 0.0)
    states = None if state is None else pc.cast(_decoded(table.column(state)), pa.string())
    keep = pc.is_valid(table.column(group).combine_chunks())
    if units:
        keep = pc.and_(keep, _first_rows(table, keep, keys, units, time, group))
    counts, arms, combinations = _counts(
        table, outcomes, None if states is None else states.combine_chunks(), keep, keys, group
    )
    if control not in arms:
        found = ", ".join(repr(arm) for arm in arms)
        where = (
            f"its groups are {found}: name one of them with control="
            if arms
            else "it has no row with a group: give it the rows of a run while the A/B test stood"
        )
        raise ValueError(
            f"the frame has no row in the control group {control!r} of column {group!r}; {where}"
        )
    out: dict[str, list[object]] = {name: [] for name in [*keys, group, *OUTPUT_COLUMNS]}
    for combination in combinations:
        found_counts = counts.get(combination, {})
        base = found_counts.get(control, _Counts())
        for arm in [control, *(a for a in arms if a != control)]:
            got = found_counts.get(arm, _Counts())
            enough = got.enough(checked_kind) and base.enough(checked_kind)
            if arm != control and checked_kind == "mean" and not (got.spread or base.spread):
                # Both groups hold one value each (their variance may still be a rounding error
                # above 0): a zero-width interval would read as certainty.
                enough = False
            difference = lower = upper = relative = None
            if arm != control and got.value is not None and base.value is not None:
                difference = got.value - base.value
                relative = difference / base.value if base.value else None
                if enough:
                    lower, upper = _interval(checked_kind, got, base, z)
            for name, value in zip(keys, combination, strict=True):
                out[name].append(value)
            row = (got.rows, got.open, got.missing, got.value, difference, lower, upper, relative)
            for name, value in zip(OUTPUT_COLUMNS, row, strict=False):
                out[name].append(value)
            out[group].append(arm)
            out["state"].append("ok" if enough else "too_few")
    schema = pa.schema(
        [
            *(pa.field(n, _plain(_decoded(table.column(n))).type) for n in [*keys, group]),
            *(pa.field(n, pa.int64()) for n in ("rows", "open", "missing")),
            *(pa.field(n, pa.float64()) for n in ("value", "difference", "lower", "upper")),
            pa.field("relative", pa.float64()),
            pa.field("state", pa.string()),
        ]
    )
    result = pa.Table.from_pydict(out, schema=schema)
    if polars_in:
        import polars as pl  # lazy: the SDK works without the assets extra

        return cast("pl.DataFrame", pl.from_arrow(result))
    return result
