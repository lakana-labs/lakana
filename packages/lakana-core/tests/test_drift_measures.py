"""The drift measure: the population stability index and the judgement of one column."""

from __future__ import annotations

import math
from statistics import NormalDist

import pytest

from lakana_core.drift.measures import (
    PSI_FLOOR,
    Judgement,
    judge_column,
    psi_category,
    psi_number,
    summary,
)
from lakana_core.drift.profile import MIN_ROWS, QUANTILES, ColumnProfile


def _normal(mean: float) -> tuple[float, ...]:
    """Give the percentiles of a normal distribution with standard deviation one.

    Parameters
    ----------
    mean
        Its mean.

    Returns
    -------
    tuple of float
        Percentiles 0 to 100; the ends at four standard deviations.
    """
    inner = [NormalDist(mean, 1).inv_cdf(p / 100) for p in range(1, 100)]
    return (mean - 4.0, *inner, mean + 4.0)


def _number(
    quantiles: tuple[float, ...] | None,
    *,
    rows: int = 1_000,
    nulls: int = 0,
    hidden: bool = False,
    kind: str = "number",
    not_finite: int = 0,
    values: int | None = None,
) -> ColumnProfile:
    """Build a number column.

    Parameters
    ----------
    quantiles
        Its percentiles.
    rows
        Every row.
    nulls
        The null rows.
    hidden
        Whether it is counts only.
    kind
        Its kind.
    not_finite
        The rows holding NaN or an infinity.
    values
        The sampled finite values, or `None` for every finite one.

    Returns
    -------
    ColumnProfile
        The column.
    """
    return ColumnProfile(
        name="amount",
        kind=kind,
        rows=rows,
        nulls=nulls,
        counts_only=hidden,
        quantiles=None if hidden else quantiles,
        not_finite=not_finite,
        values=values,
    )


def _category(top: tuple[tuple[str, int], ...], other: int) -> ColumnProfile:
    """Build a category column.

    Parameters
    ----------
    top
        Its most common values.
    other
        The rest.

    Returns
    -------
    ColumnProfile
        The column.
    """
    total = sum(count for _, count in top) + other
    return ColumnProfile(
        name="country", kind="category", rows=total, nulls=0, counts_only=False, top=top,
        other=other,
    )  # fmt: skip


def test_psi_of_identical_profiles_is_zero() -> None:
    reference = _normal(0.0)
    assert math.isclose(psi_number(reference, reference), 0.0, abs_tol=1e-12)
    country = _category((("DE", 50), ("SE", 30)), 20)
    assert math.isclose(psi_category(country, country), 0.0, abs_tol=1e-12)
    judgement = judge_column(_number(reference), _number(reference))
    assert judgement == Judgement(
        state="ok", measure="psi", psi=judgement.psi, null_rate=0.0, usual_null_rate=0.0,
        reason=None,
    )  # fmt: skip


def test_psi_of_a_shifted_normal_matches_the_hand_value() -> None:
    """The reference is N(0, 1), the new data N(0.5, 1).

    The bins are the reference's deciles e1 ... e9, open at both ends, so each holds a share of
    0.1 of the reference. The new data's share of bin k is Phi(e_k+1 - 0.5) - Phi(e_k - 0.5)
    with the exact normal CDF Phi; PSI is the sum of (new - 0.1) * ln(new / 0.1), about 0.2377.
    """
    standard = NormalDist()
    edges = [-math.inf, *(standard.inv_cdf(k / 10) for k in range(1, 10)), math.inf]
    shifted = NormalDist(0.5, 1)
    shares = [shifted.cdf(edges[k + 1]) - shifted.cdf(edges[k]) for k in range(10)]
    expected = sum((share - 0.1) * math.log(share / 0.1) for share in shares)
    assert math.isclose(expected, 0.2377, abs_tol=1e-4)
    found = psi_number(_normal(0.0), _normal(0.5))
    assert abs(found - expected) < 0.01
    judgement = judge_column(_number(_normal(0.0)), _number(_normal(0.5)))
    assert (judgement.state, judgement.measure) == ("fired", "psi")
    assert judgement.observed(_number(_normal(0.5))) == {
        "measure": "psi",
        "psi": judgement.psi,
        "null_rate": 0.0,
        "rows": 1_000,
        "nulls": 0,
        "not_finite": 0,
        "kind": "number",
        "median": pytest.approx(0.5),
        "low": pytest.approx(0.5 + standard.inv_cdf(0.1)),
        "high": pytest.approx(0.5 + standard.inv_cdf(0.9)),
    }
    assert judgement.band(_number(_normal(0.0)), 0.2) == {
        "threshold": 0.2,
        "null_rate": 0.0,
        "null_rate_shift": 0.1,
        "kind": "number",
        "median": pytest.approx(0.0),
        "low": pytest.approx(standard.inv_cdf(0.1)),
        "high": pytest.approx(standard.inv_cdf(0.9)),
    }


def test_psi_category_counts_a_vanished_value() -> None:
    """The reference holds DE 50 %, SE 30 % and FI 20 %; the new data DE 60 % and SE 40 %.

    FI's new share is 0, floored at 0.0001, and the new ``other`` is 1 - 0.6 - 0.4 - 0 = 0, floored
    too, as is the reference's ``other``, so PSI = 0.1 ln(0.6/0.5) + 0.1 ln(0.4/0.3) +
    (0.0001 - 0.2) ln(0.0001/0.2) + 0.
    """
    reference = _category((("DE", 50), ("SE", 30), ("FI", 20)), 0)
    new = _category((("DE", 60), ("SE", 40)), 0)
    expected = (
        0.1 * math.log(0.6 / 0.5)
        + 0.1 * math.log(0.4 / 0.3)
        + (PSI_FLOOR - 0.2) * math.log(PSI_FLOOR / 0.2)
    )
    assert math.isclose(psi_category(reference, new), expected, rel_tol=1e-9)
    judgement = judge_column(reference, new)
    assert judgement.state == "fired"
    assert judgement.observed(new)["top"] == "DE"
    assert judgement.observed(new)["share"] == pytest.approx(0.6)
    assert judgement.band(reference, 0.2)["share"] == pytest.approx(0.5)


def test_psi_of_a_constant_reference_is_finite() -> None:
    constant = (7.0,) * QUANTILES
    other_constant = (8.0,) * QUANTILES
    assert math.isclose(psi_number(constant, constant), 0.0, abs_tol=1e-12)
    for new in (_normal(7.0), other_constant, tuple(float(i) for i in range(QUANTILES))):
        value = psi_number(constant, new)
        assert math.isfinite(value)
        assert value > 0.2
    assert math.isfinite(psi_number(_normal(0.0), constant))
    lonely = _category((("only", 500),), 0)
    assert math.isclose(psi_category(lonely, lonely), 0.0, abs_tol=1e-12)
    assert math.isfinite(psi_category(lonely, _category((("else", 500),), 0)))


def test_a_null_rate_shift_of_ten_points_fires() -> None:
    reference = _number(_normal(0.0), nulls=20)
    assert judge_column(reference, _number(_normal(0.0), nulls=119)).state == "ok"
    judgement = judge_column(reference, _number(_normal(0.0), nulls=120))
    assert judgement == Judgement(
        state="fired", measure="null_rate", psi=judgement.psi, null_rate=0.12,
        usual_null_rate=0.02, reason=None,
    )  # fmt: skip
    assert judgement.psi is not None
    assert judgement.psi < 0.2
    assert judge_column(
        _number(_normal(0.0), nulls=300), _number(_normal(0.0), nulls=200)
    ).state == ("fired")


def test_counts_only_is_judged_on_nulls_alone() -> None:
    reference = _number(_normal(0.0), nulls=20)
    shifted = _number(_normal(5.0), nulls=30)
    assert judge_column(reference, shifted).state == "fired"
    for left, right in (
        (reference, _number(None, nulls=30, hidden=True)),
        (_number(None, nulls=20, hidden=True), shifted),
    ):
        judgement = judge_column(left, right)
        assert judgement == Judgement(
            state="ok", measure="null_rate", psi=None, null_rate=0.03, usual_null_rate=0.02,
            reason=None,
        )  # fmt: skip
        assert judgement.observed(right) == {
            "measure": "null_rate",
            "psi": None,
            "null_rate": 0.03,
            "rows": 1_000,
            "nulls": 30,
            "not_finite": 0,
            "kind": "number",
        }
    fired = judge_column(_number(None, nulls=0, hidden=True), _number(None, nulls=200, hidden=True))
    assert (fired.state, fired.measure) == ("fired", "null_rate")


def test_too_few_rows_is_no_metrics() -> None:
    enough = _number(_normal(0.0))
    few = _number(_normal(0.0), rows=MIN_ROWS - 1)
    for left, right in ((enough, few), (few, enough), (_number(None, rows=0), enough)):
        judgement = judge_column(left, right)
        assert (judgement.state, judgement.reason, judgement.measure, judgement.psi) == (
            "no_metrics",
            "too_few_rows",
            None,
            None,
        )
    retyped = judge_column(enough, _number(_normal(0.0), kind="date"))
    assert (retyped.state, retyped.reason) == ("no_metrics", "retyped")


def test_a_column_that_goes_entirely_null_fires() -> None:
    judgement = judge_column(_number(_normal(0.0), nulls=20), _number(None, nulls=1_000))
    assert judgement == Judgement(
        state="fired", measure="null_rate", psi=None, null_rate=1.0, usual_null_rate=0.02,
        reason=None,
    )  # fmt: skip
    restricted = judge_column(
        _number(None, rows=100, nulls=95, hidden=True),
        _number(None, rows=100, nulls=0, hidden=True),
    )
    assert (restricted.state, restricted.measure) == ("fired", "null_rate")


def test_too_few_non_null_rows_are_judged_on_the_null_rate() -> None:
    reference = _number(_normal(0.0), nulls=950)
    judgement = judge_column(reference, _number(_normal(3.0), nulls=960))
    assert (judgement.state, judgement.measure, judgement.psi, judgement.reason) == (
        "ok",
        "null_rate",
        None,
        None,
    )
    sparse_sample = _number(_normal(3.0), values=MIN_ROWS - 1)
    judgement = judge_column(_number(_normal(0.0)), sparse_sample)
    assert (judgement.state, judgement.measure, judgement.psi) == ("ok", "null_rate", None)
    assert judge_column(_number(_normal(0.0)), _number(_normal(3.0), values=MIN_ROWS)).psi


def test_a_column_that_turns_entirely_nan_is_not_ok() -> None:
    judgement = judge_column(_number(_normal(0.0)), _number(None, not_finite=1_000))
    assert judgement == Judgement(
        state="no_metrics", measure=None, psi=None, null_rate=0.0, usual_null_rate=0.0,
        reason="not_finite",
    )  # fmt: skip
    mostly_nan = _number(_normal(0.0), not_finite=990, values=10)
    for left, right in ((_number(_normal(0.0)), mostly_nan), (mostly_nan, _number(_normal(0.0)))):
        assert (judge_column(left, right).state, judge_column(left, right).reason) == (
            "no_metrics",
            "not_finite",
        )
    nulls_too = judge_column(_number(_normal(0.0)), _number(None, nulls=500, not_finite=500))
    assert (nulls_too.state, nulls_too.measure, nulls_too.reason) == ("fired", "null_rate", None)


def test_when_both_measures_fire_the_measure_is_psi() -> None:
    judgement = judge_column(_number(_normal(0.0), nulls=20), _number(_normal(3.0), nulls=400))
    assert (judgement.state, judgement.measure, judgement.nulls_fired) == ("fired", "psi", True)
    assert not judge_column(_number(_normal(0.0)), _number(_normal(3.0))).nulls_fired


@pytest.mark.parametrize("threshold", [0.04, 2.01, math.nan, math.inf])
def test_a_threshold_outside_the_range_is_refused(threshold: float) -> None:
    column = _number(_normal(0.0))
    with pytest.raises(ValueError) as error:
        judge_column(column, column, threshold=threshold)
    assert str(error.value) == (
        f"drift threshold {threshold} is outside 0.05\N{EN DASH}2.0; "
        "set drift: threshold: to a value in that range, or leave it out for 0.2"
    )
    for allowed in (0.05, 2.0):
        assert judge_column(column, column, threshold=allowed).state == "ok"


def test_columns_without_values_are_judged_on_nulls() -> None:
    empty = ColumnProfile(
        name="s", kind="category", rows=1_000, nulls=0, counts_only=False, top=(), other=0
    )
    assert math.isclose(psi_category(empty, empty), 0.0, abs_tol=1e-12)
    assert summary(empty) == {"kind": "category"}
    all_nan = _number(None)
    judgement = judge_column(_number(_normal(0.0)), all_nan)
    assert (judgement.state, judgement.measure, judgement.psi) == ("ok", "null_rate", None)
    assert judgement.band(_number(_normal(0.0)), 0.2) == {
        "threshold": 0.2,
        "null_rate": 0.0,
        "null_rate_shift": 0.1,
        "kind": "number",
    }
    few = judge_column(all_nan, _number(None, rows=10))
    assert few.observed(_number(None, rows=10)) == {
        "measure": None,
        "psi": None,
        "null_rate": 0.0,
        "rows": 10,
        "nulls": 0,
        "not_finite": 0,
        "reason": "too_few_rows",
        "kind": "number",
    }


def test_sides_with_different_values_are_judged_on_nulls() -> None:
    ranged = _number(_normal(0.0))
    ranked = ColumnProfile(
        name="amount", kind="number", rows=1_000, nulls=0, counts_only=False,
        top=tuple((str(i), 50) for i in range(20)), other=0,
    )  # fmt: skip
    judgement = judge_column(ranged, ranked)
    assert (judgement.state, judgement.measure, judgement.psi) == ("ok", "null_rate", None)
