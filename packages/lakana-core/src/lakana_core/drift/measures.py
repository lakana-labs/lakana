"""Judge drift of one column: the population stability index and the null rate.

The population stability index (PSI) compares the shares of two distributions over the same
bins: the sum of ``(new - usual) * ln(new / usual)``. For numbers the bins come from the
reference's deciles, for categories from its top values plus ``other``; every share is floored
at `PSI_FLOOR` so a bin that one side lacks stays finite. A column fires at a PSI of `threshold`
or more (`PSI_THRESHOLD` by default), or when its null rate moved by `NULL_RATE_SHIFT` or more.
"""

from __future__ import annotations

import bisect
import itertools
import math
from collections.abc import Sequence
from dataclasses import dataclass

from lakana_core.drift.profile import MIN_ROWS, ColumnProfile

PSI_THRESHOLD = 0.2
"""The PSI from which a column fires, unless ``threshold:`` says otherwise."""
NULL_RATE_SHIFT = 0.10
"""The change of the null rate (a share) from which a column fires."""
PSI_FLOOR = 1e-4
"""The least share of a bin, so that an empty bin stays finite."""
REFERENCE_BINS = 10
"""The bins of a number column: the reference's deciles."""
THRESHOLD_RANGE = (0.05, 2.0)
"""The thresholds ``threshold:`` may set, ends included."""
_TOLERANCE = 1e-9
"""Room for rounding, so that a shift of exactly ten points fires."""


def _cdf(quantiles: Sequence[float], x: float) -> float:
    """Read the share of values at or below a point from percentiles.

    Linear between percentiles; a run of equal percentiles is a point mass.

    Parameters
    ----------
    quantiles
        The percentiles 0 to 100, ascending.
    x
        The point.

    Returns
    -------
    float
        The share, 0 to 1.
    """
    last = len(quantiles) - 1
    if x < quantiles[0]:
        return 0.0
    if x >= quantiles[last]:
        return 1.0
    i = bisect.bisect_right(quantiles, x) - 1
    low, high = quantiles[i], quantiles[i + 1]
    return (i + (x - low) / (high - low)) / last


def _psi(usual: Sequence[float], new: Sequence[float]) -> float:
    """Sum the PSI over bins.

    Parameters
    ----------
    usual
        The reference's share per bin.
    new
        The new data's share per bin.

    Returns
    -------
    float
        The index, zero or more.
    """
    total = 0.0
    for u, n in zip(usual, new, strict=True):
        u, n = max(u, PSI_FLOOR), max(n, PSI_FLOOR)
        total += (n - u) * math.log(n / u)
    return total


def psi_number(reference: Sequence[float], new: Sequence[float]) -> float:
    """Measure the shift of a number column from its percentiles.

    The bins are cut at the reference's deciles (the first and last open-ended, equal edges
    merged); each side's share per bin is read from its own percentiles.

    Parameters
    ----------
    reference
        The reference's percentiles 0 to 100.
    new
        The new data's percentiles 0 to 100.

    Returns
    -------
    float
        The PSI.
    """
    step = (len(reference) - 1) // REFERENCE_BINS
    edges = sorted({reference[k * step] for k in range(1, REFERENCE_BINS)})
    usual_cdf = [0.0, *(_cdf(reference, e) for e in edges), 1.0]
    new_cdf = [0.0, *(_cdf(new, e) for e in edges), 1.0]
    usual = [b - a for a, b in itertools.pairwise(usual_cdf)]
    shifted = [b - a for a, b in itertools.pairwise(new_cdf)]
    return _psi(usual, shifted)


def psi_category(reference: ColumnProfile, new: ColumnProfile) -> float:
    """Measure the shift of a category column from its top values.

    The bins are the reference's top values plus ``other``. A reference value missing from the
    new top values has a new share of zero; the new ``other`` is what the shared values leave.

    Parameters
    ----------
    reference
        The reference column, with ``top``.
    new
        The new column, with ``top``.

    Returns
    -------
    float
        The PSI.
    """
    usual_top, new_top = reference.top or (), new.top or ()
    usual_total = sum(c for _, c in usual_top) + (reference.other or 0)
    new_total = sum(c for _, c in new_top) + (new.other or 0)
    if usual_total == 0 or new_total == 0:
        return 0.0
    new_counts = dict(new_top)
    usual = [c / usual_total for _, c in usual_top]
    shared = [new_counts.get(value, 0) / new_total for value, _ in usual_top]
    usual.append((reference.other or 0) / usual_total)
    shared.append(max(1.0 - sum(shared), 0.0))
    return _psi(usual, shared)


def middle(column: ColumnProfile) -> tuple[float, float, float] | None:
    """Give the 10th, 50th and 90th percentile of a column.

    Parameters
    ----------
    column
        The column.

    Returns
    -------
    tuple of float or None
        The three values, or `None` without percentiles.
    """
    if column.quantiles is None:
        return None
    step = (len(column.quantiles) - 1) // REFERENCE_BINS
    q = column.quantiles
    return q[step], q[5 * step], q[9 * step]


def most_common(column: ColumnProfile) -> tuple[str, float] | None:
    """Give the most common value of a column and its share.

    Parameters
    ----------
    column
        The column.

    Returns
    -------
    tuple or None
        The value and its share of the sampled non-null rows, or `None` without top values.
    """
    if not column.top:
        return None
    total = sum(c for _, c in column.top) + (column.other or 0)
    value, count = column.top[0]
    return value, count / max(total, 1)


def summary(column: ColumnProfile) -> dict[str, object]:
    """Give the values of a column an alert names, as a signal stores them.

    Parameters
    ----------
    column
        The column.

    Returns
    -------
    dict
        ``kind``; with percentiles also ``median``, ``low`` and ``high`` (the 10th and 90th
        percentile); with top values also ``top`` (the most common) and its ``share`` of the
        sampled non-null rows.
    """
    found: dict[str, object] = {"kind": column.kind}
    if (spread := middle(column)) is not None:
        found["low"], found["median"], found["high"] = spread
    elif (common := most_common(column)) is not None:
        found["top"], found["share"] = common
    return found


def _null_rate(column: ColumnProfile) -> float:
    """Give a column's share of null rows.

    Parameters
    ----------
    column
        The column.

    Returns
    -------
    float
        The share; zero without rows.
    """
    return column.nulls / column.rows if column.rows else 0.0


@dataclass(frozen=True, kw_only=True)
class Judgement:
    """What the comparison of one column with its reference says.

    Parameters
    ----------
    state
        ``ok``, ``fired`` or ``no_metrics`` (health's states).
    measure
        The measure that fired, else ``psi`` when the values were judged and ``null_rate``
        when only the null rate was; `None` with ``no_metrics``.
    psi
        The PSI, or `None` when the values were not judged.
    null_rate
        The new null rate.
    usual_null_rate
        The reference's null rate.
    reason
        Why nothing was judged, with ``no_metrics``: ``too_few_rows``, ``not_finite`` or
        ``retyped``.
    """

    state: str
    measure: str | None
    psi: float | None
    null_rate: float
    usual_null_rate: float
    reason: str | None

    @property
    def nulls_fired(self) -> bool:
        """Say whether the null rate moved far enough to fire.

        Returns
        -------
        bool
            Whether it moved by `NULL_RATE_SHIFT` or more.
        """
        return _shifted(self.null_rate, self.usual_null_rate)

    def observed(self, new: ColumnProfile) -> dict[str, object]:
        """Give the new values, as the health signal stores them.

        Parameters
        ----------
        new
            The new column.

        Returns
        -------
        dict
            The measure, the PSI, the null rate, the counts and, when the values were judged,
            `summary` of the new column.
        """
        found: dict[str, object] = {
            "measure": self.measure,
            "psi": self.psi,
            "null_rate": self.null_rate,
            "rows": new.rows,
            "nulls": new.nulls,
            "not_finite": new.not_finite,
        }
        if self.reason is not None:
            found["reason"] = self.reason
        if self.psi is None:
            found["kind"] = new.kind
            return found
        return found | summary(new)

    def band(self, reference: ColumnProfile, threshold: float) -> dict[str, object]:
        """Give the usual values, as the health signal stores them.

        Parameters
        ----------
        reference
            The reference column.
        threshold
            The PSI from which the column fires.

        Returns
        -------
        dict
            The thresholds, the usual null rate and, when the values were judged, `summary` of
            the reference.
        """
        found: dict[str, object] = {
            "threshold": threshold,
            "null_rate": self.usual_null_rate,
            "null_rate_shift": NULL_RATE_SHIFT,
        }
        if self.psi is None:
            found["kind"] = reference.kind
            return found
        return found | summary(reference)


def _shifted(rate: float, usual_rate: float) -> bool:
    """Say whether a null rate moved far enough to fire.

    Parameters
    ----------
    rate
        The new null rate.
    usual_rate
        The reference's null rate.

    Returns
    -------
    bool
        Whether it moved by `NULL_RATE_SHIFT` or more.
    """
    return abs(rate - usual_rate) >= NULL_RATE_SHIFT - _TOLERANCE


def _finite_rows(column: ColumnProfile) -> int:
    """Count the rows of a column that hold a value a profile can describe.

    Parameters
    ----------
    column
        The column.

    Returns
    -------
    int
        Rows that are neither null nor NaN nor infinite.
    """
    return column.rows - column.nulls - column.not_finite


def _has_values(column: ColumnProfile) -> bool:
    """Say whether a column has enough values for the PSI.

    Parameters
    ----------
    column
        The column.

    Returns
    -------
    bool
        Whether it holds percentiles or top values from at least `MIN_ROWS` finite rows, both
        in all its rows and in the sample they come from.
    """
    if column.quantiles is None and column.top is None:
        return False
    sampled = column.values
    if sampled is None:
        sampled = (
            sum(c for _, c in column.top) + (column.other or 0)
            if column.top is not None
            else _finite_rows(column)
        )
    return min(_finite_rows(column), sampled) >= MIN_ROWS


def _lost_to_not_finite(column: ColumnProfile) -> bool:
    """Say whether NaN or infinite values left a column without enough values.

    Parameters
    ----------
    column
        The column.

    Returns
    -------
    bool
        Whether it has `MIN_ROWS` non-null rows but fewer finite ones.
    """
    return column.rows - column.nulls >= MIN_ROWS and _finite_rows(column) < MIN_ROWS


def judge_column(
    reference: ColumnProfile, new: ColumnProfile, *, threshold: float = PSI_THRESHOLD
) -> Judgement:
    """Judge one column against its reference.

    Parameters
    ----------
    reference
        The reference column (the previous load, the training data, the first run).
    new
        The new column.
    threshold
        The PSI from which the column fires, within `THRESHOLD_RANGE`.

    Returns
    -------
    Judgement
        ``no_metrics`` with fewer than `MIN_ROWS` rows on either side (``too_few_rows``) or a
        changed kind (``retyped``). The PSI needs `MIN_ROWS` finite values on each side, in
        all rows and in the sample; without them, or when a side is counts only, the column is
        judged on its null rate alone, except that a side whose values are lost to NaN or
        infinities gives ``no_metrics`` (``not_finite``) unless the null rate fires.

    Raises
    ------
    ValueError
        When the threshold is outside `THRESHOLD_RANGE`.
    """
    low, high = THRESHOLD_RANGE
    if not low <= threshold <= high:
        raise ValueError(
            f"drift threshold {threshold} is outside {low}\N{EN DASH}{high}; set drift: "
            f"threshold: to a value in that range, or leave it out for {PSI_THRESHOLD}"
        )
    rate, usual_rate = _null_rate(new), _null_rate(reference)

    def unjudged(reason: str) -> Judgement:
        """Say that the column could not be judged.

        Parameters
        ----------
        reason
            Why.

        Returns
        -------
        Judgement
            ``no_metrics`` with the null rates.
        """
        return Judgement(
            state="no_metrics",
            measure=None,
            psi=None,
            null_rate=rate,
            usual_null_rate=usual_rate,
            reason=reason,
        )

    if reference.kind != new.kind:
        return unjudged("retyped")
    if min(reference.rows, new.rows) < MIN_ROWS:
        return unjudged("too_few_rows")
    nulls_fired = _shifted(rate, usual_rate)
    restricted = reference.counts_only or new.counts_only
    psi: float | None = None
    if not restricted and _has_values(reference) and _has_values(new):
        if reference.quantiles is not None and new.quantiles is not None:
            psi = psi_number(reference.quantiles, new.quantiles)
        elif reference.top is not None and new.top is not None:
            psi = psi_category(reference, new)
    lost = any(_lost_to_not_finite(column) for column in (reference, new))
    if psi is None and not restricted and not nulls_fired and lost:
        return unjudged("not_finite")
    psi_fired = psi is not None and psi >= threshold
    measure = "psi" if psi_fired or (psi is not None and not nulls_fired) else "null_rate"
    return Judgement(
        state="fired" if psi_fired or nulls_fired else "ok",
        measure=measure,
        psi=psi,
        null_rate=rate,
        usual_null_rate=usual_rate,
        reason=None,
    )
