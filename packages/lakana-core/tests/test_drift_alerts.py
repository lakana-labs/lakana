"""The drift alerts: new value, usual value, the measure, where, and the next step."""

from __future__ import annotations

from datetime import UTC, datetime

from lakana_core.drift.alerts import DriftSubject, drift_alert, value_free_drift_alert
from lakana_core.drift.measures import judge_column
from lakana_core.drift.profile import QUANTILES, ColumnProfile

_AT = datetime(2026, 11, 3, 6, 0, tzinfo=UTC)
_RUN = "5f2c0d6e-1b7a-4c1e-9d3f-2a6b8c0e4f11"


def _spread(low: float, median: float, high: float) -> tuple[float, ...]:
    """Give percentiles with a chosen 10th, 50th and 90th.

    Parameters
    ----------
    low
        The 10th percentile.
    median
        The 50th.
    high
        The 90th.

    Returns
    -------
    tuple of float
        Percentiles 0 to 100, linear between the three points and the ends.
    """
    points = {0: low - (median - low), 10: low, 50: median, 90: high, 100: high + (high - median)}
    marks = sorted(points)
    values = []
    for p in range(QUANTILES):
        left = max(m for m in marks if m <= p)
        right = min(m for m in marks if m >= p)
        share = 0.0 if left == right else (p - left) / (right - left)
        values.append(points[left] + share * (points[right] - points[left]))
    return tuple(values)


def _number(name: str, low: float, median: float, high: float, nulls: int = 0) -> ColumnProfile:
    """Build a number column.

    Parameters
    ----------
    name
        Its name.
    low
        The 10th percentile.
    median
        The 50th.
    high
        The 90th.
    nulls
        Null rows of 1,000.

    Returns
    -------
    ColumnProfile
        The column.
    """
    return ColumnProfile(
        name=name,
        kind="number",
        rows=1_000,
        nulls=nulls,
        counts_only=False,
        quantiles=_spread(low, median, high),
    )


def _table(reference: str = "previous") -> DriftSubject:
    """Name a table's snapshot.

    Parameters
    ----------
    reference
        What it is compared with.

    Returns
    -------
    DriftSubject
        Snapshot 4711 of ``gold.orders`` against snapshot 4690.
    """
    return DriftSubject(
        table="gold.orders",
        snapshot_id=4711,
        reference_snapshot_id=4690,
        observed_at=_AT,
        reference=reference,
        environment="prod",
    )


def _model(kind: str, segment: dict[str, object] | None = None) -> DriftSubject:
    """Name a model version's run.

    Parameters
    ----------
    kind
        ``feature`` or ``prediction``.
    segment
        The segment, for predictions.

    Returns
    -------
    DriftSubject
        Version 3 of ``gold.churn_model``, the champion.
    """
    return DriftSubject(
        model="gold.churn_model",
        version=3,
        pointer="champion",
        kind=kind,
        segment=segment,
        run_id=_RUN,
        observed_at=_AT,
        reference="training" if kind == "feature" else "first run",
        environment="prod",
    )


def _alert(subject: DriftSubject, reference: ColumnProfile, new: ColumnProfile) -> str | None:
    """Judge a column and write its alert.

    Parameters
    ----------
    subject
        What was judged.
    reference
        The reference column.
    new
        The new column.

    Returns
    -------
    str or None
        The alert.
    """
    judgement = judge_column(reference, new)
    return drift_alert(subject, new.name, judgement, new, reference, threshold=0.2)


def test_a_number_alert_reads_new_usual_and_next_step() -> None:
    reference = _number("amount", 12.0, 18.5, 40.0)
    new = _number("amount", 30.0, 42.1, 80.0)
    assert _alert(_table(), reference, new) == (
        "gold.orders: drift of amount: median 42.1, usually 18.5; middle 80 % 30\N{EN DASH}80, "
        "usually 12\N{EN DASH}40 (PSI 4.02, alerts from 0.20; snapshot 4711 against snapshot "
        "4690, 03 Nov 06:00 UTC); check the source for changed units, meaning or mix of amount; "
        "if the change is expected, the next load is compared with this one"
    )
    assert _alert(_table(), reference, reference) is None


def test_a_category_alert_reads_new_usual_and_next_step() -> None:
    reference = ColumnProfile(
        name="country", kind="category", rows=1_000, nulls=0, counts_only=False,
        top=(("DE", 480), ("SE", 300), ("FI", 220)), other=0,
    )  # fmt: skip
    new = ColumnProfile(
        name="country", kind="category", rows=1_000, nulls=0, counts_only=False,
        top=(("SE", 610), ("DE", 390)), other=0,
    )  # fmt: skip
    assert _alert(_table(), reference, new) == (
        "gold.orders: drift of country: most common SE 61.0 %, usually DE 48.0 % (PSI 1.93, "
        "alerts from 0.20; snapshot 4711 against snapshot 4690, 03 Nov 06:00 UTC); check the "
        "source for changed units, meaning or mix of country; if the change is expected, the "
        "next load is compared with this one"
    )


def test_a_null_rate_alert_reads_new_usual_and_next_step() -> None:
    reference = ColumnProfile(name="email", kind="category", rows=1_000, nulls=20, counts_only=True)
    new = ColumnProfile(name="email", kind="category", rows=1_000, nulls=340, counts_only=True)
    assert _alert(_table(), reference, new) == (
        "gold.orders: drift of email: null rate 34.0 %, usually 2.0 % (a change of 32.0 points, "
        "alerts from 10.0 points; snapshot 4711 against snapshot 4690, 03 Nov 06:00 UTC); "
        "check the source for changed units, meaning or mix of email; if the change is "
        "expected, the next load is compared with this one"
    )


def test_a_feature_alert_reads_new_usual_and_next_step() -> None:
    reference = _number("tenure_days", 30.0, 120.0, 300.0)
    new = _number("tenure_days", 200.0, 410.0, 700.0)
    assert _alert(_model("feature"), reference, new) == (
        "gold.churn_model version 3 (champion): feature tenure_days drifted from its training "
        "data: median 410, at training 120; middle 80 % 200\N{EN DASH}700, at training "
        "30\N{EN DASH}300 (PSI 2.32, alerts from 0.20; run "
        f"{_RUN}, 03 Nov 06:00 UTC); check what fills tenure_days upstream, or train a new "
        "version on recent data and move the pointer to it"
    )


def test_a_prediction_alert_with_a_segment_reads_new_usual_and_next_step() -> None:
    reference = _number("churn_probability", 0.05, 0.12, 0.3)
    new = _number("churn_probability", 0.2, 0.41, 0.7)
    assert _alert(_model("prediction", {"horizon": 3}), reference, new) == (
        "gold.churn_model version 3 (champion): predictions in churn_probability [horizon 3] "
        "drifted from its first run: median 0.41, usually 0.12; middle 80 % 0.2\N{EN DASH}0.7, "
        "usually 0.05\N{EN DASH}0.3 (PSI 2.39, alerts from 0.20; run "
        f"{_RUN}, 03 Nov 06:00 UTC); `lakana model drift list gold.churn_model --env prod "
        f"--run {_RUN} --kind feature` shows which features moved; train a new version if "
        "they did"
    )


def test_a_reference_time_next_step_moves_the_reference() -> None:
    reference = _number("amount", 12.0, 18.5, 40.0)
    new = _number("amount", 30.0, 42.1, 80.0)
    alert = _alert(_table("2026-11-01T00:00:00Z"), reference, new)
    assert alert is not None
    assert alert.endswith(
        "check the source for changed units, meaning or mix of amount; if the change is "
        "expected, move drift: reference: in the asset header to a time after it"
    )


def test_the_value_free_alert_names_no_value() -> None:
    assert value_free_drift_alert(_table(), "amount") == (
        "gold.orders: drift of amount fired at snapshot 4711 (03 Nov 06:00 UTC); `lakana table "
        "health gold.orders --env prod --signals --signal drift` shows the usual and new values "
        "to readers who may see them; check the source for changed units, meaning or mix of "
        "amount"
    )
    assert value_free_drift_alert(_model("feature"), "tenure_days") == (
        "gold.churn_model version 3 (champion): feature tenure_days drifted from its training "
        f"data; seen in run {_RUN} (03 Nov 06:00 UTC); `lakana model drift list "
        f"gold.churn_model --env prod --run {_RUN} --kind feature` shows the usual and new "
        "values to readers who may see them; check what fills tenure_days upstream, or train a "
        "new version on recent data and move the pointer to it"
    )
    assert value_free_drift_alert(_model("prediction", {"horizon": 3}), "q50") == (
        "gold.churn_model version 3 (champion): predictions in q50 drifted from its first run; "
        f"seen in run {_RUN} (03 Nov 06:00 UTC); `lakana model drift list gold.churn_model "
        f"--env prod --run {_RUN} --kind prediction` shows the usual and new values to readers "
        f"who may see them; `lakana model drift list gold.churn_model --env prod --run {_RUN} "
        "--kind feature` shows which features moved; train a new version if they did"
    )


def test_names_are_shown_safely() -> None:
    reference = _number("a\n`b", 12.0, 18.5, 40.0)
    new = _number("a\n`b", 30.0, 42.1, 80.0)
    subject = DriftSubject(
        table="gold.or\nders", snapshot_id=1, observed_at=_AT, environment="pr`od"
    )
    alert = _alert(subject, reference, new)
    assert alert is not None
    assert "\n" not in alert
    assert alert.startswith("gold.or\\nders: drift of a\\n`b: median 42.1")
    assert "(PSI 4.02, alerts from 0.20; snapshot 1, 03 Nov 06:00 UTC)" in alert
    value_free = value_free_drift_alert(subject, "a\n`b")
    assert value_free.startswith("gold.or\\nders: drift of a\\n`b fired at snapshot 1")
    assert "--env 'pr`od' --signals" in value_free
    hostile = ColumnProfile(
        name="c", kind="category", rows=1_000, nulls=0, counts_only=False,
        top=(("x‮y", 900), ("z", 100)), other=0,
    )  # fmt: skip
    usual = ColumnProfile(
        name="c", kind="category", rows=1_000, nulls=0, counts_only=False,
        top=(("z", 900), ("x‮y", 100)), other=0,
    )  # fmt: skip
    category = _alert(subject, usual, hostile)
    assert category is not None
    assert "most common x\\u202ey 90.0 %, usually z 90.0 %" in category


def test_a_prediction_against_the_previous_run_says_so() -> None:
    subject = DriftSubject(
        model="gold.churn_model", version=4, kind="prediction", run_id=_RUN, observed_at=_AT,
        reference="previous", environment="prod",
    )  # fmt: skip
    assert value_free_drift_alert(subject, "score").startswith(
        f"gold.churn_model version 4: predictions in score drifted from its previous run; seen in "
        f"run {_RUN} ("
    )


def test_when_both_measures_fire_the_alert_gives_both() -> None:
    reference = _number("amount", 12.0, 18.5, 40.0, nulls=20)
    new = _number("amount", 30.0, 42.1, 80.0, nulls=400)
    assert _alert(_table(), reference, new) == (
        "gold.orders: drift of amount: median 42.1, usually 18.5; middle 80 % 30\N{EN DASH}80, "
        "usually 12\N{EN DASH}40; null rate 40.0 %, usually 2.0 % (PSI 4.02, alerts from 0.20; "
        "a change of 38.0 points, alerts from 10.0 points; snapshot 4711 against snapshot 4690, "
        "03 Nov 06:00 UTC); check the source for changed units, meaning or mix of amount; if the "
        "change is expected, the next load is compared with this one"
    )
