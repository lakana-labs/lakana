"""`lakana.compare_groups`, against values worked out by hand."""

from __future__ import annotations

import math
from typing import Any, cast

import polars as pl
import pyarrow as pa
import pytest

import lakana
from lakana.ab_compare import MIN_EACH_OUTCOME, MIN_ROWS, OUTPUT_COLUMNS, compare_groups

Z_95 = 1.959963984540054
"""The normal quantile of 0.975, the one a 95 % interval takes."""


def _frame(
    arms: dict[str, list[Any]],
    *,
    states: dict[str, list[str | None]] | None = None,
    extra: dict[str, dict[str, list[Any]]] | None = None,
) -> pa.Table:
    """Build a frame of `ab_group`, `outcome_churned` and `outcome_state`, arm by arm.

    Parameters
    ----------
    arms
        Each arm's outcomes, in row order.
    states
        Each arm's states; every row is ``known`` when an arm is not named.
    extra
        Further columns, per arm.

    Returns
    -------
    pyarrow.Table
        The rows of every arm, in the order given.
    """
    columns: dict[str, list[Any]] = {"ab_group": [], "outcome_churned": [], "outcome_state": []}
    for name in (extra or {}).get(next(iter(arms)), {}):
        columns[name] = []
    for arm, values in arms.items():
        columns["ab_group"] += [arm] * len(values)
        columns["outcome_churned"] += values
        columns["outcome_state"] += (states or {}).get(arm, ["known"] * len(values))
        for name, more in (extra or {}).get(arm, {}).items():
            columns[name] += more
    return pa.table(columns)


def _rows(out: pa.Table) -> dict[str, dict[str, Any]]:
    """Read the answer by arm.

    Parameters
    ----------
    out
        What `compare_groups` returned, without `by`.

    Returns
    -------
    dict
        Each arm's row.
    """
    return {row["ab_group"]: row for row in out.to_pylist()}


def test_the_names_are_exported() -> None:
    assert lakana.compare_groups is compare_groups
    assert (MIN_ROWS, MIN_EACH_OUTCOME) == (30, 5)
    assert OUTPUT_COLUMNS == (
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


def test_a_proportion_difference_matches_newcombe() -> None:
    """The champion: 10 of 40 churned (0.25); the challenger: 20 of 50 (0.4).

    With z = 1.959963984540054, the Wilson score interval of k of n is
    ``(p + z²/2n ± z·sqrt(p(1-p)/n + z²/4n²)) / (1 + z²/n)``:
    challenger (0.27608389730256544, 0.5381856225241063), champion (0.14187118639096305,
    0.4019396142076802). Newcombe's hybrid score interval of the difference d = 0.15 is
    ``d - sqrt((0.4 - 0.27608…)² + (0.40193… - 0.25)²)`` = -0.04606337463509047 and
    ``d + sqrt((0.53818… - 0.4)² + (0.25 - 0.14187…)²)`` = 0.32546255043419564; the relative
    difference is 0.15 / 0.25 = 0.6.
    """
    frame = _frame({"champion": [1] * 10 + [0] * 30, "challenger": [1] * 20 + [0] * 30})

    out = compare_groups(frame, outcome="outcome_churned", kind="proportion")

    assert out.column_names == ["ab_group", *OUTPUT_COLUMNS]
    champion, challenger = out.to_pylist()
    assert champion == {
        "ab_group": "champion",
        "rows": 40,
        "open": 0,
        "missing": 0,
        "value": 0.25,
        "difference": None,
        "lower": None,
        "upper": None,
        "relative": None,
        "state": "ok",
    }
    assert (challenger["ab_group"], challenger["rows"], challenger["state"]) == (
        "challenger",
        50,
        "ok",
    )
    assert challenger["value"] == pytest.approx(0.4, abs=1e-12)
    assert challenger["difference"] == pytest.approx(0.15, abs=1e-9)
    assert challenger["lower"] == pytest.approx(-0.04606337463509047, abs=1e-9)
    assert challenger["upper"] == pytest.approx(0.32546255043419564, abs=1e-9)
    assert challenger["relative"] == pytest.approx(0.6, abs=1e-9)


def test_a_mean_difference_matches_welch() -> None:
    """Two means, from values with a known variance.

    The champion: 1, 2, 3, 4, 5 six times (mean 3, variance 60/29); the challenger: 2, 4, 6 ten
    times (mean 4, variance 80/29). The standard error is sqrt(60/29/30 + 80/29/30) =
    sqrt(140/870) = 0.401147778542877, so the 95 % interval of the difference 1 is
    1 ∓ 1.959963984540054 * 0.401147778542877: (0.21376480157771183,
    1.7862351984222882); the relative difference is 1 / 3.
    """
    frame = _frame({"champion": [1, 2, 3, 4, 5] * 6, "challenger": [2.0, 4.0, 6.0] * 10})

    challenger = _rows(compare_groups(frame, outcome="outcome_churned", kind="mean"))["challenger"]

    assert (challenger["rows"], challenger["state"]) == (30, "ok")
    assert challenger["value"] == pytest.approx(4.0, abs=1e-12)
    assert challenger["difference"] == pytest.approx(1.0, abs=1e-9)
    assert challenger["lower"] == pytest.approx(1 - Z_95 * math.sqrt(140 / 870), abs=1e-9)
    assert challenger["lower"] == pytest.approx(0.21376480157771183, abs=1e-9)
    assert challenger["upper"] == pytest.approx(1.7862351984222882, abs=1e-9)
    assert challenger["relative"] == pytest.approx(1 / 3, abs=1e-9)


def test_the_level_sets_the_width() -> None:
    frame = _frame({"champion": [1, 2, 3, 4, 5] * 6, "challenger": [2.0, 4.0, 6.0] * 10})

    challenger = _rows(compare_groups(frame, outcome="outcome_churned", kind="mean", level=0.9))[
        "challenger"
    ]

    assert challenger["upper"] - 1 == pytest.approx(1.6448536269514722 * 0.401147778542877)


def test_open_and_missing_rows_are_counted_not_compared() -> None:
    """Open rows and rows of state `missing` are counted, not compared."""
    frame = _frame(
        {
            "champion": [1] * 10 + [0] * 30 + [None, 1, None, 0],
            "challenger": [1] * 20 + [0] * 30 + [None],
        },
        states={
            "champion": ["known"] * 40 + ["open", "open", "missing", "missing"],
            "challenger": ["known"] * 50 + ["open"],
        },
    )

    rows = _rows(compare_groups(frame, outcome="outcome_churned", kind="proportion"))

    assert {arm: (r["rows"], r["open"], r["missing"]) for arm, r in rows.items()} == {
        "champion": (40, 2, 2),
        "challenger": (50, 1, 0),
    }
    assert rows["champion"]["value"] == pytest.approx(0.25)
    assert rows["challenger"]["lower"] == pytest.approx(-0.04606337463509047, abs=1e-9)


def test_a_known_row_without_an_event_is_a_0_for_a_proportion() -> None:
    """An outcome table that records only cancellations, like `gold.fact_cancellations`.

    The outcome set gives every customer who did not cancel a known row with a null value: they
    did not churn, so the rates are 10 of 40 and 20 of 50, as if each "no" had been recorded.
    """
    frame = _frame(
        {
            "champion": [True] * 10 + [None] * 30,
            "challenger": [True] * 20 + [None] * 30,
        }
    )

    rows = _rows(compare_groups(frame, outcome="outcome_churned", kind="proportion"))

    assert {arm: (r["rows"], r["missing"]) for arm, r in rows.items()} == {
        "champion": (40, 0),
        "challenger": (50, 0),
    }
    assert rows["champion"]["value"] == pytest.approx(0.25)
    assert rows["challenger"]["state"] == "ok"
    assert rows["challenger"]["lower"] == pytest.approx(-0.04606337463509047, abs=1e-9)
    assert rows["challenger"]["upper"] == pytest.approx(0.32546255043419564, abs=1e-9)


def test_a_known_row_without_a_value_is_missing_for_a_mean() -> None:
    """A mean has nothing to average for a row without an event: it is missing, not 0."""
    frame = _frame(
        {
            "champion": [1, 2, 3, 4, 5] * 6 + [None, float("nan")],
            "challenger": [2.0, 4.0, 6.0] * 10,
        },
    )

    rows = _rows(compare_groups(frame, outcome="outcome_churned", kind="mean"))

    assert (rows["champion"]["rows"], rows["champion"]["missing"]) == (30, 2)
    assert rows["champion"]["value"] == pytest.approx(3.0)


def test_a_state_this_release_does_not_know_is_counted_as_open() -> None:
    """A newer outcome set may add a state (#964); it, or a null state, waits like `open`."""
    frame = _frame(
        {"champion": [1] * 10 + [0] * 30 + [1, 0], "challenger": [1] * 20 + [0] * 30},
        states={"champion": ["known"] * 40 + ["from_a_newer_server", None]},
    )

    champion = _rows(compare_groups(frame, outcome="outcome_churned", kind="proportion"))[
        "champion"
    ]

    assert (champion["rows"], champion["open"], champion["missing"]) == (40, 2, 0)


def test_without_a_state_every_row_is_compared() -> None:
    frame = _frame({"champion": [1] * 10 + [0] * 30, "challenger": [1] * 20 + [0] * 30})
    frame = frame.drop_columns(["outcome_state"])

    rows = _rows(compare_groups(frame, outcome="outcome_churned", kind="proportion", state=None))

    assert (rows["champion"]["rows"], rows["challenger"]["rows"]) == (40, 50)


def test_too_few_rows_give_no_interval() -> None:
    """Three rows against a full control: the numbers there are, no interval."""
    frame = _frame({"champion": [1] * 10 + [0] * 30, "challenger": [1, 0, 0]})

    challenger = _rows(compare_groups(frame, outcome="outcome_churned", kind="proportion"))[
        "challenger"
    ]

    assert challenger["state"] == "too_few"
    assert (challenger["lower"], challenger["upper"]) == (None, None)
    assert challenger["value"] == pytest.approx(1 / 3)
    assert challenger["difference"] == pytest.approx(1 / 3 - 0.25)
    assert challenger["relative"] == pytest.approx((1 / 3 - 0.25) / 0.25)


def test_too_few_in_the_control_leaves_every_arm_without_an_interval() -> None:
    frame = _frame({"champion": [1, 2, 3], "challenger": [2.0, 4.0, 6.0] * 10})

    rows = _rows(compare_groups(frame, outcome="outcome_churned", kind="mean"))

    assert (rows["champion"]["state"], rows["challenger"]["state"]) == ("too_few", "too_few")
    assert rows["challenger"]["lower"] is None
    assert rows["challenger"]["difference"] == pytest.approx(2.0)


def test_all_ones_in_an_arm_is_too_few() -> None:
    """Everyone in the challenger's group churned: fewer than 5 of one outcome, no interval."""
    frame = _frame({"champion": [True] * 10 + [False] * 30, "challenger": [True] * 40})

    challenger = _rows(compare_groups(frame, outcome="outcome_churned", kind="proportion"))[
        "challenger"
    ]

    assert (challenger["state"], challenger["value"], challenger["lower"]) == ("too_few", 1.0, None)
    assert all(
        math.isfinite(v) for k, v in challenger.items() if isinstance(v, float) and k != "state"
    )


def test_a_control_value_of_zero_has_no_relative_difference() -> None:
    frame = _frame({"champion": [0.0] * 30, "challenger": [2.0, 4.0, 6.0] * 10})

    challenger = _rows(compare_groups(frame, outcome="outcome_churned", kind="mean"))["challenger"]

    assert challenger["difference"] == pytest.approx(4.0)
    assert challenger["relative"] is None
    assert challenger["state"] == "ok"


def test_an_arm_without_a_compared_row_has_no_value() -> None:
    frame = _frame(
        {"champion": [1] * 10 + [0] * 30, "challenger": [None]}, states={"challenger": ["open"]}
    )

    challenger = _rows(compare_groups(frame, outcome="outcome_churned", kind="proportion"))[
        "challenger"
    ]

    assert challenger == {
        "ab_group": "challenger",
        "rows": 0,
        "open": 1,
        "missing": 0,
        "value": None,
        "difference": None,
        "lower": None,
        "upper": None,
        "relative": None,
        "state": "too_few",
    }


def test_unit_keeps_each_entitys_first_row() -> None:
    """Customer a is scored 30 times; only its first row by time counts, so it counts once.

    Customer b's first two rows share a time and are in two arms (as a test renamed between two
    rows of one run could give): the arm's name breaks the tie, so `challenger`'s row counts.
    """
    frame = pa.table(
        {
            "ab_group": ["champion"] * 30 + ["champion", "challenger", "champion"],
            "customer_id": ["a"] * 30 + ["b", "b", "c"],
            "scored_at": [*range(30, 0, -1), 5, 5, 7],
            "outcome_churned": [0] * 29 + [1] + [0, 1, 0],
            "outcome_state": ["known"] * 33,
        }
    )

    rows = _rows(
        compare_groups(frame, outcome="outcome_churned", kind="proportion", unit="customer_id")
    )

    assert (rows["champion"]["rows"], rows["champion"]["value"]) == (2, 0.5)
    assert (rows["challenger"]["rows"], rows["challenger"]["value"]) == (1, 1.0)


def test_unit_ties_on_time_and_arm_keep_the_first_row() -> None:
    frame = pa.table(
        {
            "ab_group": ["champion", "champion", "challenger"],
            "customer_id": [1, 1, 2],
            "day": [1, 1, 2],
            "outcome_churned": [1, 0, 0],
        }
    )

    rows = _rows(
        compare_groups(
            frame,
            outcome="outcome_churned",
            kind="mean",
            unit=["customer_id"],
            time="day",
            state=None,
        )
    )

    assert (rows["champion"]["rows"], rows["champion"]["value"]) == (1, 1.0)
    assert rows["challenger"]["rows"] == 1


def test_rows_without_a_group_are_left_out() -> None:
    """Rows of a run when no test stood have no group, and take part in no arm."""
    frame = _frame({"champion": [1] * 10 + [0] * 30, "challenger": [1] * 20 + [0] * 30})
    frame = pa.concat_tables(
        [
            frame,
            pa.table(
                {
                    "ab_group": pa.array([None, None], pa.string()),
                    "outcome_churned": [1, 1],
                    "outcome_state": ["known", "known"],
                }
            ),
        ]
    )

    out = compare_groups(frame, outcome="outcome_churned", kind="proportion")

    assert out.column("ab_group").to_pylist() == ["champion", "challenger"]
    assert out.column("rows").to_pylist() == [40, 50]


def test_by_compares_per_horizon() -> None:
    """A forecast's two horizons are compared each on their own; arms come control first."""
    frame = pa.table(
        {
            "horizon": [2] * 70 + [1] * 70 + [None] * 2,
            "arm": (["b"] * 30 + ["a"] * 40) * 2 + ["a", "b"],
            "sales": [1.0, 2.0, 3.0] * 10 + [2.0] * 40 + [5.0] * 30 + [5.0] * 40 + [1.0, 9.0],
        }
    )

    out = compare_groups(
        frame,
        outcome="sales",
        kind="mean",
        group="arm",
        control="b",
        by="horizon",
        state=None,
    )

    assert out.column_names == ["horizon", "arm", *OUTPUT_COLUMNS]
    assert out.schema.field("horizon").type == pa.int64()
    got = [(r["horizon"], r["arm"], r["rows"], r["value"], r["state"]) for r in out.to_pylist()]
    assert got == [
        (1, "b", 30, 5.0, "ok"),
        (1, "a", 40, 5.0, "too_few"),
        (2, "b", 30, 2.0, "ok"),
        (2, "a", 40, 2.0, "ok"),
        (None, "b", 1, 9.0, "too_few"),
        (None, "a", 1, 1.0, "too_few"),
    ]
    # Both groups of horizon 1 hold one value each: no spread, so no zero-width interval.
    one = out.to_pylist()[1]
    assert (one["difference"], one["lower"], one["upper"]) == (0.0, None, None)
    two = out.to_pylist()[3]
    assert two["lower"] is not None


def test_a_dictionary_group_column_is_compared_by_its_values() -> None:
    frame = pl.DataFrame(
        {
            "ab_group": pl.Series(["champion"] * 30 + ["challenger"] * 30, dtype=pl.Categorical),
            "value": [1.0] * 60,
        }
    )

    out = compare_groups(frame, outcome="value", kind="mean", state=None)

    assert out["ab_group"].to_list() == ["champion", "challenger"]
    assert out.schema["ab_group"] == pl.String


def test_a_missing_control_is_refused() -> None:
    frame = _frame({"current": [1], "challenger": [0]})

    with pytest.raises(ValueError) as caught:
        compare_groups(frame, outcome="outcome_churned", kind="proportion")

    assert str(caught.value) == (
        "the frame has no row in the control group 'champion' of column 'ab_group'; its groups "
        "are 'challenger', 'current': name one of them with control="
    )


def test_a_frame_without_a_group_is_refused() -> None:
    frame = pa.table({"ab_group": pa.array([None], pa.string()), "y": [1]})

    with pytest.raises(ValueError) as caught:
        compare_groups(frame, outcome="y", kind="mean", state=None)

    assert str(caught.value) == (
        "the frame has no row in the control group 'champion' of column 'ab_group'; it has no "
        "row with a group: give it the rows of a run while the A/B test stood"
    )


def test_polars_in_polars_out() -> None:
    frame = _frame({"champion": [1] * 10 + [0] * 30, "challenger": [1] * 20 + [0] * 30})
    polars_frame = pl.from_arrow(frame)
    assert isinstance(polars_frame, pl.DataFrame)

    out = compare_groups(polars_frame, outcome="outcome_churned", kind="proportion")

    assert isinstance(out, pl.DataFrame)
    assert out.columns == ["ab_group", *OUTPUT_COLUMNS]
    assert out.schema["rows"] == pl.Int64
    assert out.schema["lower"] == pl.Float64
    expected = compare_groups(frame, outcome="outcome_churned", kind="proportion")
    assert out.to_dicts() == expected.to_pylist()


def test_an_unknown_kind_is_refused() -> None:
    with pytest.raises(ValueError) as caught:
        compare_groups(_frame({"champion": [1]}), outcome="outcome_churned", kind="median")

    assert str(caught.value) == (
        'kind must be "proportion" or "mean", not \'median\'; a later release may add more'
    )


def test_a_proportion_of_other_values_is_refused_naming_them() -> None:
    frame = _frame({"champion": [0, 1, 2, 3]})

    with pytest.raises(ValueError) as caught:
        compare_groups(frame, outcome="outcome_churned", kind="proportion")

    assert str(caught.value) == (
        "outcome column 'outcome_churned' must hold 0 and 1 or true and false for "
        'kind="proportion", and holds 0, 1, 2, 3; map it to 0 and 1, or use kind="mean"'
    )


def test_an_outcome_that_is_not_a_number_is_refused() -> None:
    frame = _frame({"champion": ["yes"]})

    with pytest.raises(ValueError) as caught:
        compare_groups(frame, outcome="outcome_churned", kind="mean")

    assert str(caught.value) == (
        "outcome column 'outcome_churned' must hold numbers, and holds string values; cast the "
        "column to a number type"
    )


@pytest.mark.parametrize("level", [0.5, 1.0, 0.9991, True, "0.95", float("nan")])
def test_a_level_outside_its_range_is_refused(level: object) -> None:
    with pytest.raises(ValueError) as caught:
        compare_groups(
            _frame({"champion": [1]}),
            outcome="outcome_churned",
            kind="mean",
            level=cast("float", level),
        )

    assert str(caught.value) == "level must be a number above 0.5 and at most 0.999, such as 0.95"


def test_a_level_of_0_999_is_taken() -> None:
    out = compare_groups(
        _frame({"champion": [1]}), outcome="outcome_churned", kind="mean", level=0.999
    )

    assert out.num_rows == 1


def test_a_missing_column_is_refused_naming_those_there_are() -> None:
    with pytest.raises(ValueError) as caught:
        compare_groups(_frame({"champion": [1]}), outcome="churned", kind="mean")

    assert str(caught.value) == (
        "the frame has no column 'churned' (outcome=); it has ab_group, outcome_churned, "
        "outcome_state"
    )


def test_a_missing_state_column_names_state_none() -> None:
    frame = _frame({"champion": [1]}).drop_columns(["outcome_state"])

    with pytest.raises(ValueError) as caught:
        compare_groups(frame, outcome="outcome_churned", kind="mean")

    assert str(caught.value) == (
        "the frame has no column 'outcome_state' (state=); it has ab_group, outcome_churned; "
        "give the outcome set's state column, or state=None to compare every row"
    )


def test_unit_needs_its_time_column() -> None:
    with pytest.raises(ValueError) as caught:
        compare_groups(
            _frame({"champion": [1]}, extra={"champion": {"customer_id": ["a"]}}),
            outcome="outcome_churned",
            kind="mean",
            unit="customer_id",
        )

    assert str(caught.value).startswith("the frame has no column 'scored_at' (time=); it has ")


def test_a_null_unit_is_refused() -> None:
    frame = _frame(
        {"champion": [1, 0]},
        extra={"champion": {"customer_id": ["a", None], "scored_at": [1, 2]}},
    )

    with pytest.raises(ValueError) as caught:
        compare_groups(frame, outcome="outcome_churned", kind="mean", unit="customer_id")

    assert str(caught.value) == (
        "unit column 'customer_id' holds a null in 1 row; with unit= each row needs the key of "
        "its entity, or leave unit= out"
    )


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (
            {"by": ["rows"]},
            "by= names 'rows', which compare_groups writes itself; rename that column first",
        ),
        (
            {"group": "state", "state": None},
            "group= names 'state', which compare_groups writes itself; rename that column first",
        ),
        (
            {"by": ["ab_group"]},
            "'ab_group' is named twice; name the group column once, and each column of by= once",
        ),
        ({"by": [1]}, "by= must be a column name or a list of column names"),
        ({"unit": [None]}, "unit= must be a column name or a list of column names"),
    ],
)
def test_columns_that_would_clash_are_refused(arguments: dict[str, Any], message: str) -> None:
    frame = _frame({"champion": [1]}, extra={"champion": {"rows": [1], "state": ["x"]}})

    with pytest.raises(ValueError) as caught:
        compare_groups(frame, outcome="outcome_churned", kind="mean", **arguments)

    assert str(caught.value) == message


@pytest.mark.parametrize(
    ("argument", "message"),
    [
        ("outcome", "outcome= must be a column name"),
        ("group", "group= must be a column name"),
        ("time", "time= must be a column name"),
        ("state", "state= must be a column name, or None to compare every row"),
        ("control", 'control= must be the name of a group, such as "champion"'),
    ],
)
def test_a_name_that_is_not_text_is_refused(argument: str, message: str) -> None:
    arguments: dict[str, Any] = {"outcome": "outcome_churned", "kind": "mean", argument: 1}

    with pytest.raises(ValueError) as caught:
        compare_groups(_frame({"champion": [1]}), **arguments)

    assert str(caught.value) == message


def test_a_frame_it_cannot_read_is_refused() -> None:
    with pytest.raises(TypeError) as caught:
        compare_groups({"y": [1]}, outcome="y", kind="mean")  # type: ignore[call-overload]

    assert str(caught.value) == "frame must be a pyarrow.Table or a polars.DataFrame, not dict"


def test_a_null_time_with_unit_is_refused() -> None:
    frame = _frame(
        {"champion": [1, 0, 1]},
        extra={"champion": {"customer_id": ["a", "a", "b"], "scored_at": [1, None, None]}},
    )

    with pytest.raises(ValueError) as caught:
        compare_groups(frame, outcome="outcome_churned", kind="mean", unit="customer_id")

    assert str(caught.value) == (
        "time column 'scored_at' holds a null in 2 rows; with unit= each row needs its time, to "
        "find the first one, or leave unit= out"
    )


def test_a_constant_control_beside_a_spread_arm_is_compared() -> None:
    frame = _frame({"champion": [2.0] * 30, "challenger": [2.0, 4.0, 6.0] * 10})

    rows = _rows(compare_groups(frame, outcome="outcome_churned", kind="mean"))

    assert (rows["champion"]["state"], rows["challenger"]["state"]) == ("ok", "ok")
    assert rows["challenger"]["lower"] < 2.0 < rows["challenger"]["upper"]


def test_two_groups_of_one_value_each_are_too_few_even_when_floats_spread_a_little() -> None:
    """30 times 19.99 against 30 times 20.99: float rounding leaves a variance near 1e-28, not 0.

    Each group still holds a single value, so an interval of width about 4e-15 would read as
    certainty; the state is `too_few`.
    """
    frame = _frame({"champion": [19.99] * 30, "challenger": [20.99] * 30})

    challenger = _rows(compare_groups(frame, outcome="outcome_churned", kind="mean"))["challenger"]

    assert challenger["state"] == "too_few"
    assert (challenger["lower"], challenger["upper"]) == (None, None)
    assert challenger["difference"] == pytest.approx(1.0)
