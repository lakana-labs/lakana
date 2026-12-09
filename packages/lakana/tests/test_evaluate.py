"""`lakana.evaluate` and `lakana.compare`, against values computed by hand."""

from __future__ import annotations

import math
import sys
from decimal import Decimal
from typing import Any

import polars as pl
import pyarrow as pa
import pytest

import lakana
from lakana.evaluation import CLASSIFICATION_METRICS, REGRESSION_METRICS, compare, evaluate

# Six customers: three churned. At 0.5 the model calls customers 0 and 2 churned, misses 3.
LABELS = [1, 0, 1, 1, 0, 0]
SCORES = [0.9, 0.3, 0.6, 0.4, 0.4, 0.1]
CLASSIFICATION = {
    # Of the nine (churned, stayed) pairs, 8 rank the churned one higher, and one is a tie.
    "auc": 8.5 / 9,
    "log_loss": -(
        math.log(0.9)
        + math.log(0.7)
        + math.log(0.6)
        + math.log(0.4)
        + math.log(0.6)
        + math.log(0.9)
    )
    / 6,
    "brier": (0.01 + 0.09 + 0.16 + 0.36 + 0.16 + 0.01) / 6,
    "accuracy": 5 / 6,
    "precision": 1.0,
    "recall": 2 / 3,
    "f1": 0.8,
    "positive_rate": 2 / 6,
}
# scikit-learn's own example for r2_score.
TRUE = [3.0, -0.5, 2.0, 7.0]
PREDICTED = [2.5, 0.0, 2.0, 8.0]
REGRESSION = {
    "mae": 0.5,
    "rmse": math.sqrt(0.375),
    "r2": 1 - 1.5 / 29.1875,
    "bias": 0.25,
}


def _close(got: dict[str, float], expected: dict[str, float]) -> None:
    assert list(got) == list(expected)
    for name, value in expected.items():
        assert math.isclose(got[name], value, rel_tol=1e-12, abs_tol=1e-12), (name, got[name])


def test_the_names_are_exported() -> None:
    assert lakana.evaluate is evaluate
    assert lakana.compare is compare
    assert CLASSIFICATION_METRICS == (
        "auc",
        "log_loss",
        "brier",
        "accuracy",
        "precision",
        "recall",
        "f1",
        "positive_rate",
    )
    assert REGRESSION_METRICS == ("mae", "rmse", "r2", "bias")


def test_classification_metrics_are_the_hand_computed_ones() -> None:
    _close(evaluate(LABELS, SCORES, task="classification"), CLASSIFICATION)


def test_a_boolean_label_and_arrow_or_polars_columns_give_the_same() -> None:
    as_bool = [bool(y) for y in LABELS]
    for label, prediction in [
        (as_bool, SCORES),
        (pa.array(as_bool), pa.chunked_array([SCORES[:2], SCORES[2:]])),
        (pl.Series(as_bool), pl.Series(SCORES)),
        ([float(y) for y in LABELS], SCORES),
    ]:
        _close(evaluate(label, prediction, task="classification"), CLASSIFICATION)


def test_the_threshold_decides_the_counted_metrics_only() -> None:
    got = evaluate(LABELS, SCORES, task="classification", threshold=0.4)
    # At 0.4 customers 0, 2, 3 and 4 count as churned: tp 3, fp 1, fn 0.
    assert got["accuracy"] == pytest.approx(5 / 6)
    assert got["precision"] == pytest.approx(3 / 4)
    assert got["recall"] == pytest.approx(1.0)
    assert got["f1"] == pytest.approx(6 / 7)
    assert got["positive_rate"] == pytest.approx(4 / 6)
    assert got["auc"] == pytest.approx(CLASSIFICATION["auc"])


def test_regression_metrics_are_the_hand_computed_ones() -> None:
    _close(evaluate(TRUE, PREDICTED, task="regression"), REGRESSION)


def test_nulls_are_left_out_and_counted() -> None:
    labels = [*LABELS, None, 1, 0]
    scores = [*SCORES, 0.5, None, float("nan")]
    _close(evaluate(labels, scores, task="classification"), CLASSIFICATION)

    frame = pa.table({"model_version": [1] * 9, "label": labels, "score": scores})
    out = compare(frame, label="label", prediction="score", task="classification")
    assert out.column("rows").to_pylist() == [6] * len(CLASSIFICATION)
    _close(
        dict(zip(out["metric"].to_pylist(), out["value"].to_pylist(), strict=True)), CLASSIFICATION
    )


def test_auc_of_one_class_is_left_out() -> None:
    got = evaluate([1, 1, 1], [0.9, 0.2, 0.7], task="classification")
    assert "auc" not in got
    assert got["recall"] == pytest.approx(2 / 3)
    assert math.isfinite(got["log_loss"])


def test_undefined_metrics_are_left_out_not_nan() -> None:
    # Nobody is called churned at 0.95, so precision has nothing to divide by.
    got = evaluate(LABELS, SCORES, task="classification", threshold=0.95)
    assert "precision" not in got
    assert got["recall"] == pytest.approx(0.0)
    assert got["f1"] == pytest.approx(0.0)
    # A constant label leaves r2 undefined.
    assert "r2" not in evaluate([2.0, 2.0], [1.0, 3.0], task="regression")
    # No row with both values leaves every metric out.
    assert evaluate([None, 1], [0.3, None], task="classification") == {}
    assert evaluate([], [], task="regression") == {}


def test_scores_outside_zero_and_one_have_no_log_loss_or_brier() -> None:
    got = evaluate(LABELS, [2.0, -1.0, 1.5, 0.2, 0.1, -3.0], task="classification")
    assert "log_loss" not in got
    assert "brier" not in got
    assert got["auc"] == pytest.approx(1.0)


def test_a_probability_of_exactly_zero_or_one_has_a_finite_log_loss() -> None:
    got = evaluate([1, 0], [0.0, 1.0], task="classification")
    eps = sys.float_info.epsilon
    assert got["log_loss"] == pytest.approx(-math.log(eps))


def test_an_unknown_task_is_refused() -> None:
    with pytest.raises(ValueError) as caught:
        evaluate(LABELS, SCORES, task="ranking")
    assert str(caught.value) == (
        'task must be "classification" or "regression", not \'ranking\'; '
        "a later release may add more"
    )
    with pytest.raises(ValueError) as caught:
        compare(
            pa.table({"model_version": [1], "y": [1], "p": [0.5]}),
            label="y",
            prediction="p",
            task="Classification",
        )
    assert str(caught.value).startswith('task must be "classification" or "regression", not')


def test_a_classification_label_outside_zero_and_one_is_refused_naming_its_values() -> None:
    with pytest.raises(ValueError) as caught:
        evaluate([0, 1, 2, 5, 2], [0.1, 0.2, 0.3, 0.4, 0.5], task="classification")
    assert str(caught.value) == (
        "label must hold 0 and 1 or true and false for a classification, and holds 0, 1, 2, 5; "
        'map it to 0 and 1, or use task="regression"'
    )
    with pytest.raises(ValueError) as caught:
        evaluate(["yes", "no"], [0.1, 0.2], task="classification")
    assert str(caught.value) == (
        "label must hold 0 and 1 or true and false for a classification, and holds 'no', 'yes'; "
        'map it to 0 and 1, or use task="regression"'
    )


def test_values_that_are_not_numbers_are_refused() -> None:
    with pytest.raises(ValueError) as caught:
        evaluate([1.0, 2.0], ["a", "b"], task="regression")
    assert str(caught.value) == (
        "prediction must hold numbers, and holds string values; cast the column to a number type"
    )
    with pytest.raises(ValueError) as caught:
        evaluate([1.0, float("inf")], [1.0, 2.0], task="regression")
    assert str(caught.value) == (
        "label holds an infinite value; leave it out, or make it null to have it left out"
    )


def test_label_and_prediction_of_other_lengths_are_refused() -> None:
    with pytest.raises(ValueError) as caught:
        evaluate([1, 0, 1], [0.2, 0.4], task="classification")
    assert str(caught.value) == (
        "label has 3 values and prediction 2; give one prediction per label"
    )


def test_a_threshold_that_is_not_a_number_is_refused() -> None:
    given: list[object] = [float("nan"), "0.5", True]
    for threshold in given:
        with pytest.raises(ValueError) as caught:
            evaluate(LABELS, SCORES, task="classification", threshold=threshold)  # ty: ignore[invalid-argument-type]
        assert str(caught.value) == "threshold must be a finite number, such as 0.5"


def _scores_frame() -> pa.Table:
    return pa.table(
        {
            "customer_id": [f"C-{i}" for i in range(12)],
            "churned": LABELS + LABELS,
            "churn_score": SCORES + [1 - s if i == 3 else s for i, s in enumerate(SCORES)],
            "model_version": pa.array([5] * 6 + [6] * 6, pa.int32()),
            "model_pointer": ["champion"] * 6 + ["challenger"] * 6,
        }
    )


def test_compare_groups_by_version_and_pointer() -> None:
    out = compare(
        _scores_frame(),
        label="churned",
        prediction="churn_score",
        by=["model_version", "model_pointer"],
        task="classification",
    )
    assert out.column_names == [
        "model_version",
        "model_pointer",
        "prediction",
        "metric",
        "value",
        "rows",
    ]
    assert out.schema.field("model_version").type == pa.int32()
    assert out.schema.field("value").type == pa.float64()
    assert out.schema.field("rows").type == pa.int64()
    rows = out.to_pylist()
    assert [(r["model_version"], r["model_pointer"]) for r in rows] == (
        [(5, "champion")] * 8 + [(6, "challenger")] * 8
    )
    assert {r["prediction"] for r in rows} == {"churn_score"}
    assert [r["metric"] for r in rows] == list(CLASSIFICATION_METRICS) * 2
    assert {r["rows"] for r in rows} == {6}
    champion = {r["metric"]: r["value"] for r in rows if r["model_version"] == 5}
    _close(champion, CLASSIFICATION)
    challenger = {r["metric"]: r["value"] for r in rows if r["model_version"] == 6}
    _close(challenger, evaluate(LABELS, [0.9, 0.3, 0.6, 0.6, 0.4, 0.1], task="classification"))
    assert challenger["recall"] == pytest.approx(1.0)


def test_compare_groups_by_model_version_by_default_and_nulls_form_a_group() -> None:
    frame = pa.table(
        {"model_version": [2, 2, None, None], "y": [1.0, 3.0, 2.0, 2.0], "p": [1.0, 2.0, 1.0, 3.0]}
    )
    out = compare(frame, label="y", prediction="p", task="regression")
    assert out.column_names == ["model_version", "prediction", "metric", "value", "rows"]
    assert out["model_version"].to_pylist() == [2] * 4 + [None] * 3
    assert out["metric"].to_pylist() == ["mae", "rmse", "r2", "bias", "mae", "rmse", "bias"]


def test_compare_with_no_columns_to_group_by_judges_the_whole_frame() -> None:
    frame = pa.table({"y": TRUE, "p": PREDICTED})
    out = compare(frame, label="y", prediction="p", by=[], task="regression")
    assert out.column_names == ["prediction", "metric", "value", "rows"]
    _close(dict(zip(out["metric"].to_pylist(), out["value"].to_pylist(), strict=True)), REGRESSION)


def test_several_prediction_columns_are_compared() -> None:
    # A forecast: several rows per store (one per horizon) and one column per quantile.
    frame = pa.table(
        {
            "store": ["a", "a", "b", "b"],
            "horizon": [1, 2, 1, 2],
            "sales": TRUE,
            "p10": [2.0, -1.0, 1.0, 6.0],
            "p50": PREDICTED,
            "p90": [4.0, 1.0, None, 9.0],
            "model_version": [3, 3, 3, 3],
        }
    )
    out = compare(frame, label="sales", prediction=["p50", "p10", "p90"], task="regression")
    rows = out.to_pylist()
    assert [r["prediction"] for r in rows] == ["p50"] * 4 + ["p10"] * 4 + ["p90"] * 4
    _close({r["metric"]: r["value"] for r in rows if r["prediction"] == "p50"}, REGRESSION)
    p10 = {r["metric"]: r["value"] for r in rows if r["prediction"] == "p10"}
    assert p10["bias"] == pytest.approx(-0.875)
    assert [r["rows"] for r in rows] == [4] * 8 + [3] * 4


def test_polars_in_polars_out() -> None:
    frame = pl.from_arrow(_scores_frame())
    assert isinstance(frame, pl.DataFrame)
    out = compare(
        frame,
        label="churned",
        prediction="churn_score",
        by=["model_version", "model_pointer"],
        task="classification",
    )
    assert isinstance(out, pl.DataFrame)
    assert out.columns == [
        "model_version",
        "model_pointer",
        "prediction",
        "metric",
        "value",
        "rows",
    ]
    assert out.schema["model_version"] == pl.Int32
    assert out.schema["value"] == pl.Float64
    expected = compare(
        _scores_frame(),
        label="churned",
        prediction="churn_score",
        by=["model_version", "model_pointer"],
        task="classification",
    )
    assert out.to_dicts() == expected.to_pylist()


def test_compare_refuses_a_frame_it_cannot_read() -> None:
    with pytest.raises(TypeError) as caught:
        compare({"y": [1]}, label="y", prediction="p", task="regression")
    assert str(caught.value) == "frame must be a pyarrow.Table or a polars.DataFrame, not dict"


def test_compare_refuses_a_missing_column_naming_those_it_has() -> None:
    with pytest.raises(ValueError) as caught:
        compare(_scores_frame(), label="churn", prediction="churn_score", task="classification")
    assert str(caught.value) == (
        "the frame has no column 'churn' (label=); it has customer_id, churned, churn_score, "
        "model_version, model_pointer"
    )
    with pytest.raises(ValueError) as caught:
        compare(
            _scores_frame(),
            label="churned",
            prediction="churn_score",
            by="version",
            task="classification",
        )
    assert str(caught.value).startswith("the frame has no column 'version' (by=); it has ")


def test_compare_refuses_columns_that_would_clash() -> None:
    frame = _scores_frame().append_column("metric", pa.array(["x"] * 12))
    with pytest.raises(ValueError) as caught:
        compare(
            frame, label="churned", prediction="churn_score", by=["metric"], task="classification"
        )
    assert str(caught.value) == (
        "by= names 'metric', which compare writes itself; rename that column first"
    )
    with pytest.raises(ValueError) as caught:
        compare(_scores_frame(), label="churned", prediction="churned", task="classification")
    assert str(caught.value) == (
        "'churned' is both the label and a prediction; name the label once, and each "
        "prediction column once, outside by="
    )
    with pytest.raises(ValueError) as caught:
        compare(
            _scores_frame(),
            label="churned",
            prediction=["churn_score", "churn_score"],
            task="classification",
        )
    assert str(caught.value).startswith("'churn_score' is named twice")
    with pytest.raises(ValueError) as caught:
        compare(_scores_frame(), label="churned", prediction=[], task="classification")
    assert str(caught.value) == "prediction= must name at least one column"


def test_a_label_with_many_values_names_the_first_eight() -> None:
    with pytest.raises(ValueError) as caught:
        evaluate([0.5 * i for i in range(12)], [0.1] * 12, task="classification")
    assert str(caught.value) == (
        "label must hold 0 and 1 or true and false for a classification, and holds "
        "0, 0.5, 1, 1.5, 2, 2.5, 3, 3.5 and 4 more; "
        'map it to 0 and 1, or use task="regression"'
    )


def test_compare_refuses_column_names_that_are_not_text() -> None:
    given: Any = ["churn_score", 3]
    with pytest.raises(ValueError) as caught:
        compare(
            _scores_frame(),
            label="churned",
            prediction=given,
            task="classification",
        )
    assert str(caught.value) == "prediction= must be a column name or a list of column names"


def test_compare_groups_by_view_columns() -> None:
    frame = _scores_frame()
    frame = frame.append_column("pointer_view", frame["model_pointer"].cast(pa.string_view()))
    frame = frame.append_column(
        "pointer_bytes", frame["model_pointer"].cast(pa.binary()).cast(pa.binary_view())
    )
    out = compare(
        frame,
        label="churned",
        prediction="churn_score",
        by=["pointer_view", "pointer_bytes"],
        task="classification",
    )
    assert out.schema.field("pointer_view").type == pa.string_view()
    assert sorted(set(out["pointer_view"].to_pylist())) == ["challenger", "champion"]
    assert set(out["pointer_bytes"].to_pylist()) == {b"challenger", b"champion"}


def test_a_constant_label_has_no_r2_even_when_its_mean_is_not_exact() -> None:
    # The mean of three 0.1 is not exactly 0.1 in floating point, so the spread is not 0.
    got = evaluate([0.1] * 3, [0.2, 0.0, 0.1], task="regression")
    assert "r2" not in got
    assert list(got) == ["mae", "rmse", "bias"]


def test_a_decimal_or_float_label_of_exactly_zero_and_one_is_a_classification_label() -> None:
    # DuckDB types CASE WHEN ... THEN 1.0 ELSE 0.0 END as DECIMAL(2,1).
    decimals = pa.array([Decimal(f"{y}.0") for y in LABELS], pa.decimal128(2, 1))
    _close(evaluate(decimals, SCORES, task="classification"), CLASSIFICATION)
    _close(evaluate([float(y) for y in LABELS], SCORES, task="classification"), CLASSIFICATION)
    with pytest.raises(ValueError) as caught:
        evaluate(
            pa.array([Decimal("0.0"), Decimal("1.0"), Decimal("2.5")], pa.decimal128(2, 1)),
            [0.1, 0.2, 0.3],
            task="classification",
        )
    assert str(caught.value) == (
        "label must hold 0 and 1 or true and false for a classification, and holds 0, 1, 2.5; "
        'map it to 0 and 1, or use task="regression"'
    )


def test_compare_decodes_categorical_columns_to_group_by() -> None:
    frame = pl.from_arrow(_scores_frame())
    assert isinstance(frame, pl.DataFrame)
    for kind in (pl.Categorical, pl.Enum(["champion", "challenger"])):
        out = compare(
            frame.with_columns(pl.col("model_pointer").cast(kind)),
            label="churned",
            prediction="churn_score",
            by=["model_version", "model_pointer"],
            task="classification",
        )
        assert out.schema["model_pointer"] == pl.String
        assert out["model_pointer"].unique(maintain_order=True).to_list() == [
            "champion",
            "challenger",
        ]
    table = _scores_frame()
    encoded = table.set_column(
        table.schema.get_field_index("model_pointer"),
        "model_pointer",
        table["model_pointer"].dictionary_encode(),
    )
    out = compare(
        encoded,
        label="churned",
        prediction="churn_score",
        by="model_pointer",
        task="classification",
    )
    assert out.schema.field("model_pointer").type == pa.string()
    assert out["model_pointer"].unique().to_pylist() == ["challenger", "champion"]


def test_a_column_named_like_the_row_index_is_grouped_by_as_it_is() -> None:
    frame = pa.table({"__lakana_row": [7, 7, 8, 8], "y": TRUE, "p": PREDICTED})
    out = compare(frame, label="y", prediction="p", by="__lakana_row", task="regression")
    assert out["__lakana_row"].to_pylist() == [7] * 4 + [8] * 4
    assert {r["rows"] for r in out.to_pylist()} == {2}
