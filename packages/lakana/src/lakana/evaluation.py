"""Judge a model's predictions against the truth: `evaluate` and `compare`.

`evaluate` computes the usual metrics of one set of predictions, as a dict that
``lakana.log_metrics`` takes, for a training asset that judges its model on held-out rows.
`compare` computes the same per model version (or any other columns) of a frame of scored rows,
as a long frame a comparison asset writes to a table, so a champion and a challenger are judged
on the same rows with SQL.

Both are pure pyarrow and need no model library. The metric names and the columns `compare`
returns do not change without a major release.
"""

from __future__ import annotations

import math
import sys
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, cast, overload

import pyarrow as pa
import pyarrow.compute as _compute

if TYPE_CHECKING:
    import polars as pl

CLASSIFICATION_METRICS = (
    "auc",
    "log_loss",
    "brier",
    "accuracy",
    "precision",
    "recall",
    "f1",
    "positive_rate",
)
"""The metrics of ``task="classification"``, in the order they are returned."""

REGRESSION_METRICS = ("mae", "rmse", "r2", "bias")
"""The metrics of ``task="regression"``, in the order they are returned."""

TASKS = ("classification", "regression")
"""The tasks `evaluate` and `compare` know; an open list that a later release may extend."""

OUTPUT_COLUMNS = ("prediction", "metric", "value", "rows")
"""The columns `compare` adds after the columns it groups by."""

# pyarrow.compute makes its functions when it is imported, so a type checker sees none of them.
pc: Any = _compute
_EPS = sys.float_info.epsilon
_SHOWN_VALUES = 8


def _task(task: object) -> str:
    """Check the task.

    Parameters
    ----------
    task
        What the caller gave.

    Returns
    -------
    str
        The task.

    Raises
    ------
    ValueError
        For a task that is not one of `TASKS`.
    """
    if isinstance(task, str) and task in TASKS:
        return task
    raise ValueError(
        f'task must be "classification" or "regression", not {task!r}; a later release may add more'
    )


def _threshold(threshold: object) -> float:
    """Check the threshold.

    Parameters
    ----------
    threshold
        What the caller gave.

    Returns
    -------
    float
        The threshold.

    Raises
    ------
    ValueError
        Unless it is a finite `int` or `float` (not a boolean).
    """
    if (
        isinstance(threshold, int | float)
        and not isinstance(threshold, bool)
        and math.isfinite(threshold)
    ):
        return float(threshold)
    raise ValueError("threshold must be a finite number, such as 0.5")


def _array(values: object) -> pa.Array:
    """Read one column of values as an Arrow array.

    Parameters
    ----------
    values
        A pyarrow array or chunked array, a polars Series, a NumPy array or a list.

    Returns
    -------
    pyarrow.Array
        The values.
    """
    to_arrow = getattr(values, "to_arrow", None)
    if callable(to_arrow):
        values = to_arrow()
    if isinstance(values, pa.ChunkedArray):
        return values.combine_chunks()
    if isinstance(values, pa.Array):
        return values
    return pa.array(values)


def _numbers(values: pa.Array, what: str) -> pa.Array:
    """Turn a column into 64-bit floats.

    Parameters
    ----------
    values
        The column.
    what
        How a message names it.

    Returns
    -------
    pyarrow.Array
        The values as float64; nulls stay null.

    Raises
    ------
    ValueError
        For a column that does not hold numbers or booleans, and for an infinite value.
    """
    kind = values.type
    if not (
        pa.types.is_integer(kind)
        or pa.types.is_floating(kind)
        or pa.types.is_boolean(kind)
        or pa.types.is_decimal(kind)
        or pa.types.is_null(kind)
    ):
        raise ValueError(
            f"{what} must hold numbers, and holds {kind} values; cast the column to a number type"
        )
    floats = pc.cast(values, pa.float64())
    if pc.any(pc.is_inf(floats)).as_py():
        raise ValueError(
            f"{what} holds an infinite value; leave it out, or make it null to have it left out"
        )
    return floats


def _binary(values: pa.Array, what: str) -> None:
    """Check that a classification label holds only 0 and 1 (or false and true).

    Parameters
    ----------
    values
        The label, nulls and NaN left out.
    what
        How a message names it.

    Raises
    ------
    ValueError
        Naming the values found when any is not 0 or 1.
    """
    if pa.types.is_boolean(values.type) or pa.types.is_null(values.type):
        return
    if pa.types.is_decimal(values.type):
        values = pc.cast(values, pa.float64())
    found = pc.unique(values)
    if len(found) == 0:
        return
    numeric = pa.types.is_integer(found.type) or pa.types.is_floating(found.type)
    if numeric and pc.all(pc.is_in(found, pa.array([0, 1], found.type))).as_py():
        return
    raise ValueError(
        f"{what} must hold 0 and 1 or true and false for a classification, and holds "
        f'{found_text(found)}; map it to 0 and 1, or use task="regression"'
    )


def found_text(found: pa.Array) -> str:
    """Write the distinct values of a column for a message, the first eight in order.

    Parameters
    ----------
    found
        The distinct values, none of them null.

    Returns
    -------
    str
        The values, strings quoted and floats short, then how many more there are.
    """
    shown = sorted(found.to_pylist(), key=lambda v: (str(type(v)), v))
    text = ", ".join(
        repr(v) if isinstance(v, str) else f"{v:g}" if isinstance(v, float) else str(v)
        for v in shown[:_SHOWN_VALUES]
    )
    if len(shown) > _SHOWN_VALUES:
        text += f" and {len(shown) - _SHOWN_VALUES} more"
    return text


def _usable(label: pa.Array, prediction: pa.Array) -> pa.Array:
    """Find the rows where both values are there.

    Parameters
    ----------
    label
        The label.
    prediction
        The prediction.

    Returns
    -------
    pyarrow.Array
        True for each row with neither a null nor a NaN.
    """
    keep = pc.and_(pc.is_valid(label), pc.is_valid(prediction))
    for values in (label, prediction):
        if pa.types.is_floating(values.type):
            keep = pc.and_(keep, pc.invert(pc.fill_null(pc.is_nan(values), False)))
    return keep


def _mean(values: pa.Array) -> float:
    """Average a non-empty float column.

    Parameters
    ----------
    values
        The values.

    Returns
    -------
    float
        Their mean.
    """
    return pc.sum(values).as_py() / len(values)


def _auc(label: pa.Array, prediction: pa.Array, positives: float) -> float | None:
    """Compute the area under the ROC curve from the ranks of the predictions.

    Parameters
    ----------
    label
        The label as 0.0 and 1.0.
    prediction
        The prediction.
    positives
        How many labels are 1.

    Returns
    -------
    float or None
        The AUC, a tie counted as half; `None` when the label has one class only.
    """
    negatives = len(label) - positives
    if positives == 0 or negatives == 0:
        return None
    low = pc.rank(prediction, sort_keys="ascending", tiebreaker="min")
    high = pc.rank(prediction, sort_keys="ascending", tiebreaker="max")
    ranks = pc.divide(pc.add(pc.cast(low, pa.float64()), pc.cast(high, pa.float64())), 2.0)
    ranked = pc.sum(pc.multiply(ranks, label)).as_py()
    return (ranked - positives * (positives + 1) / 2) / (positives * negatives)


def _classification(label: pa.Array, prediction: pa.Array, threshold: float) -> dict[str, float]:
    """Compute the classification metrics of rows that all have both values.

    Parameters
    ----------
    label
        The label as 0.0 and 1.0.
    prediction
        The predicted probability or score.
    threshold
        The prediction from which a row counts as positive.

    Returns
    -------
    dict
        Each defined metric, in the order of `CLASSIFICATION_METRICS`.
    """
    rows = len(label)
    positives = pc.sum(label).as_py()
    got: dict[str, float | None] = {"auc": _auc(label, prediction, positives)}
    if pc.min_max(prediction)["min"].as_py() >= 0 and pc.min_max(prediction)["max"].as_py() <= 1:
        clipped = pc.max_element_wise(pc.min_element_wise(prediction, 1 - _EPS), _EPS)
        losses = pc.add(
            pc.multiply(label, pc.ln(clipped)),
            pc.multiply(pc.subtract(1.0, label), pc.ln(pc.subtract(1.0, clipped))),
        )
        got["log_loss"] = -_mean(losses)
        got["brier"] = _mean(pc.power(pc.subtract(prediction, label), 2))
    called = pc.cast(pc.greater_equal(prediction, threshold), pa.float64())
    true_positive = pc.sum(pc.multiply(called, label)).as_py()
    called_positive = pc.sum(called).as_py()
    false_positive = called_positive - true_positive
    false_negative = positives - true_positive
    correct = pc.sum(pc.cast(pc.equal(called, label), pa.float64())).as_py()
    got["accuracy"] = correct / rows
    got["precision"] = true_positive / called_positive if called_positive else None
    got["recall"] = true_positive / positives if positives else None
    f1_base = 2 * true_positive + false_positive + false_negative
    got["f1"] = 2 * true_positive / f1_base if f1_base else None
    got["positive_rate"] = called_positive / rows
    return {name: v for name in CLASSIFICATION_METRICS if (v := got.get(name)) is not None}


def _regression(label: pa.Array, prediction: pa.Array) -> dict[str, float]:
    """Compute the regression metrics of rows that all have both values.

    Parameters
    ----------
    label
        The true values.
    prediction
        The predicted values.

    Returns
    -------
    dict
        Each defined metric, in the order of `REGRESSION_METRICS`.
    """
    errors = pc.subtract(prediction, label)
    squared = _mean(pc.power(errors, 2))
    got = {"mae": _mean(pc.abs(errors)), "rmse": math.sqrt(squared)}
    # A constant label is told by its range: the spread around a float mean need not be 0.
    bounds = pc.min_max(label)
    if bounds["min"].as_py() != bounds["max"].as_py():
        spread = pc.sum(pc.power(pc.subtract(label, _mean(label)), 2)).as_py()
        got["r2"] = 1 - squared * len(label) / spread
    got["bias"] = _mean(errors)
    return got


def _judge(
    label: pa.Array,
    prediction: pa.Array,
    *,
    task: str,
    threshold: float,
    names: tuple[str, str],
) -> tuple[dict[str, float], int]:
    """Compute the metrics of one set of predictions.

    Parameters
    ----------
    label
        The label.
    prediction
        The prediction, as long as the label.
    task
        A checked task.
    threshold
        A checked threshold.
    names
        How messages name the label and the prediction.

    Returns
    -------
    tuple
        The defined metrics, and the number of rows they were computed from.
    """
    keep = _usable(label, prediction)
    label, prediction = pc.filter(label, keep), pc.filter(prediction, keep)
    if task == "classification":
        _binary(label, names[0])
    label, prediction = _numbers(label, names[0]), _numbers(prediction, names[1])
    if len(label) == 0:
        return {}, 0
    if task == "classification":
        return _classification(label, prediction, threshold), len(label)
    return _regression(label, prediction), len(label)


def evaluate(
    label: object, prediction: object, *, task: str, threshold: float = 0.5
) -> dict[str, float]:
    """Compute the usual metrics of a model's predictions against the true values.

    Use it in a training asset on held-out rows, and log what it returns:
    ``lakana.log_metrics(lakana.evaluate(holdout["churned"], scores, task="classification"))``.
    The metrics are then stored with the model version and are rows of the model's
    ``<model>__metrics`` table, comparable across versions in SQL.

    A row whose label or prediction is null (or NaN) is left out. A metric that is undefined
    for the rows given is left out rather than returned as NaN: the AUC of a label with one
    class, the precision when no row is called positive, the log loss and Brier score of
    scores outside 0 and 1, and the R² of a constant label.

    ``task="classification"`` (binary) returns ``auc``, ``log_loss``, ``brier``, ``accuracy``,
    ``precision``, ``recall``, ``f1`` and ``positive_rate``; the last five count a row as
    positive when its prediction is at least `threshold`. The log loss clips each probability
    to the range from the float's epsilon to one minus it, as scikit-learn does, so a
    probability of exactly 0 or 1 gives a large, finite loss. ``task="regression"`` returns
    ``mae``, ``rmse``, ``r2`` and ``bias`` (the mean of prediction minus label). The tasks are
    an open list: a later release may add more, such as quantile or multi-class tasks, and may
    add metrics to a task, so code that reads the result keeps a metric it does not know.

    Parameters
    ----------
    label
        The true values: a pyarrow array, a polars Series, or anything `pyarrow.array` takes,
        such as a list or a NumPy array. For a classification, 0 and 1 (as integers, floats or
        decimals) or false and true.
    prediction
        The predictions, one per label: for a classification, the probability (or score) of
        the positive class.
    task
        ``"classification"`` or ``"regression"``.
    threshold
        For a classification, the prediction from which a row counts as positive.

    Returns
    -------
    dict
        Each defined metric's name to its value, in the order above.

    Raises
    ------
    ValueError
        For an unknown task, a threshold that is not a finite number, a label and a prediction
        of other lengths, values that are not numbers, an infinite value, and a classification
        label that holds anything but 0 and 1 (naming the values found).
    """
    checked_task, checked_threshold = _task(task), _threshold(threshold)
    labels, predictions = _array(label), _array(prediction)
    if len(labels) != len(predictions):
        raise ValueError(
            f"label has {len(labels)} values and prediction {len(predictions)}; "
            "give one prediction per label"
        )
    metrics, _ = _judge(
        labels,
        predictions,
        task=checked_task,
        threshold=checked_threshold,
        names=("label", "prediction"),
    )
    return metrics


def _table(frame: object) -> tuple[pa.Table, bool]:
    """Read the frame as an Arrow table.

    Parameters
    ----------
    frame
        A pyarrow Table or a polars DataFrame.

    Returns
    -------
    tuple
        The table, and whether the frame was a polars DataFrame.

    Raises
    ------
    TypeError
        For anything else.
    """
    if isinstance(frame, pa.Table):
        return frame, False
    if type(frame).__module__.partition(".")[0] == "polars" and type(frame).__name__ == (
        "DataFrame"
    ):
        return cast("pl.DataFrame", frame).to_arrow(), True
    raise TypeError(
        f"frame must be a pyarrow.Table or a polars.DataFrame, not {type(frame).__name__}"
    )


def _names(value: str | Sequence[str], argument: str) -> list[str]:
    """Read a column name or a list of them.

    Parameters
    ----------
    value
        What the caller gave.
    argument
        The argument's name, for a message.

    Returns
    -------
    list of str
        The names.

    Raises
    ------
    ValueError
        For anything but a string or a list of strings.
    """
    names = [value] if isinstance(value, str) else list(value)
    if not all(isinstance(name, str) for name in names):
        raise ValueError(f"{argument}= must be a column name or a list of column names")
    return names


def _check_columns(table: pa.Table, label: str, predictions: list[str], by: list[str]) -> None:
    """Check the columns `compare` was asked to read.

    Parameters
    ----------
    table
        The frame.
    label
        The label column.
    predictions
        The prediction columns.
    by
        The columns to group by.

    Raises
    ------
    ValueError
        For a missing column, no prediction, a column named twice or as both the label and a
        prediction or a group, and a group column with a name of `OUTPUT_COLUMNS`.
    """
    if not predictions:
        raise ValueError("prediction= must name at least one column")
    for argument, names in (("label", [label]), ("prediction", predictions), ("by", by)):
        for name in names:
            if name not in table.column_names:
                raise ValueError(
                    f"the frame has no column {name!r} ({argument}=); it has "
                    + ", ".join(table.column_names)
                )
    for name in by:
        if name in OUTPUT_COLUMNS:
            raise ValueError(
                f"by= names {name!r}, which compare writes itself; rename that column first"
            )
    seen: set[str] = set()
    for name in [label, *predictions, *by]:
        if name in seen:
            both = name == label and name in predictions
            said = "is both the label and a prediction" if both else "is named twice"
            raise ValueError(
                f"{name!r} {said}; name the label once, and each prediction column once, "
                "outside by="
            )
        seen.add(name)


def _decoded(column: pa.ChunkedArray) -> pa.ChunkedArray:
    """Decode a dictionary column, such as a polars Categorical or Enum, to its values.

    Parameters
    ----------
    column
        A column to group by.

    Returns
    -------
    pyarrow.ChunkedArray
        The column, with its values' type when it was a dictionary.
    """
    if pa.types.is_dictionary(column.type):
        return pc.cast(column, column.type.value_type)
    return column


def _plain(column: pa.ChunkedArray) -> pa.ChunkedArray:
    """Cast a view column to its plain type, which grouping takes.

    Parameters
    ----------
    column
        A decoded column to group by.

    Returns
    -------
    pyarrow.ChunkedArray
        The column, as a string or binary column when it was a view.
    """
    if pa.types.is_string_view(column.type):
        return pc.cast(column, pa.large_string())
    if pa.types.is_binary_view(column.type):
        return pc.cast(column, pa.large_binary())
    return column


@overload
def compare(
    frame: pa.Table,
    *,
    label: str,
    prediction: str | Sequence[str],
    task: str,
    by: str | Sequence[str] = ...,
    threshold: float = ...,
) -> pa.Table: ...


@overload
def compare(
    frame: pl.DataFrame,
    *,
    label: str,
    prediction: str | Sequence[str],
    task: str,
    by: str | Sequence[str] = ...,
    threshold: float = ...,
) -> pl.DataFrame: ...


def compare(
    frame: pa.Table | pl.DataFrame,
    *,
    label: str,
    prediction: str | Sequence[str],
    task: str,
    by: str | Sequence[str] = "model_version",
    threshold: float = 0.5,
) -> pa.Table | pl.DataFrame:
    """Compute the metrics of `evaluate` per model version, for a comparison table.

    Give it the rows a champion and a challenger scored in one run, with the true values: the
    shadow-scored table joined to the outcome, or scored rows of a labelled holdout. It returns
    one row per group, prediction column and metric, which a comparison asset writes to a
    table, so the versions are compared in SQL on exactly the same rows:
    ``lakana.compare(scores, label="churned", prediction="churn_score",
    by=["model_version", "model_pointer"], task="classification")``.

    The answer has the columns of `by` (with their types), then ``prediction`` (the prediction
    column's name), ``metric``, ``value`` (a float) and ``rows`` (how many rows had both the
    label and that prediction). Groups come in the order of their values, nulls last;
    within a group the prediction columns come in the order given and the metrics in the order
    of `evaluate`. A metric `evaluate` leaves out has no row, and nulls are left out per
    prediction column. Several prediction columns, such as a forecast's quantiles, are each
    judged against the label.

    Parameters
    ----------
    frame
        The scored rows, a pyarrow Table or a polars DataFrame; the answer is of the same type.
    label
        The column of true values.
    prediction
        The prediction column, or several.
    task
        ``"classification"`` or ``"regression"``, as for `evaluate`.
    by
        The column or columns to group by; ``model_version`` by default. An empty list judges
        the whole frame as one group.
    threshold
        For a classification, the prediction from which a row counts as positive.

    Returns
    -------
    pyarrow.Table or polars.DataFrame
        The metrics, one row per group, prediction column and metric.

    Raises
    ------
    TypeError
        For a frame that is neither a pyarrow Table nor a polars DataFrame.
    ValueError
        For what `evaluate` refuses, a column the frame does not have, no prediction column, a
        column named twice or as both the label and a prediction, and a column of `by` named
        ``prediction``, ``metric``, ``value`` or ``rows``.
    """
    checked_task, checked_threshold = _task(task), _threshold(threshold)
    table, polars_in = _table(frame)
    predictions = _names(prediction, "prediction")
    groups = _names(by, "by")
    _check_columns(table, label, predictions, groups)
    decoded = {name: _decoded(table.column(name)) for name in groups}
    index = "__lakana_row"
    while index in groups:
        index += "_"
    keyed = pa.table(
        {
            **{name: _plain(column) for name, column in decoded.items()},
            index: pa.array(range(table.num_rows), pa.int64()),
        }
    )
    if groups:
        found = keyed.group_by(groups, use_threads=False).aggregate([(index, "list")])
        found = found.sort_by([(name, "ascending") for name in groups])
        members = found.column(f"{index}_list").to_pylist()
        keys = found.select(groups).to_pylist()
    else:
        members, keys = [list(range(table.num_rows))], [{}]
    out: dict[str, list[object]] = {name: [] for name in [*groups, *OUTPUT_COLUMNS]}
    labels = table.column(label)
    for key, rows in zip(keys, members, strict=True):
        taken = pa.array(rows, pa.int64())
        group_labels = labels.take(taken).combine_chunks()
        for name in predictions:
            values = table.column(name).take(taken).combine_chunks()
            metrics, used = _judge(
                group_labels,
                values,
                task=checked_task,
                threshold=checked_threshold,
                names=(f"label column {label!r}", f"prediction column {name!r}"),
            )
            for metric, value in metrics.items():
                for group in groups:
                    out[group].append(key[group])
                out["prediction"].append(name)
                out["metric"].append(metric)
                out["value"].append(value)
                out["rows"].append(used)
    schema = pa.schema(
        [
            *(pa.field(name, column.type) for name, column in decoded.items()),
            pa.field("prediction", pa.string()),
            pa.field("metric", pa.string()),
            pa.field("value", pa.float64()),
            pa.field("rows", pa.int64()),
        ]
    )
    result = pa.Table.from_pydict(out, schema=schema)
    if polars_in:
        import polars as pl  # lazy: the SDK works without the assets extra

        return cast("pl.DataFrame", pl.from_arrow(result))
    return result
