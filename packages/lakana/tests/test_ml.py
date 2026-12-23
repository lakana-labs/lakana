"""`lakana.Model`, `lakana.log_metrics` and `lakana.log_params`."""

from __future__ import annotations

import math
from collections.abc import Callable, Iterator

import pytest

import lakana
from lakana import context
from lakana.ml import LOG_OUTSIDE, Feature, Model, log_metrics, log_params


@pytest.fixture
def model_task() -> Iterator[context.ModelLog]:
    """Open the log of a model task, as the harness does while the function runs.

    Yields
    ------
    context.ModelLog
        The log.
    """
    log = context.ModelLog()
    context._set_model_log(log)
    try:
        yield log
    finally:
        context._set_model_log(None)


class _Estimator:
    """A stand-in model."""


def test_the_names_are_exported() -> None:
    assert lakana.Model is Model
    assert lakana.Feature is Feature
    assert lakana.log_metrics is log_metrics
    assert lakana.log_params is log_params


def test_a_model_keeps_what_it_was_given() -> None:
    estimator = _Estimator()
    model = Model(estimator, params={"C": 1.0, "kernel": "rbf", "depth": 3, "scaled": True})
    assert model.model is estimator
    assert model.params == {"C": 1.0, "kernel": "rbf", "depth": 3, "scaled": True}
    assert model.format is None
    assert model.features == ()
    assert model.feature_names == ()
    assert (model.version, model.metrics, model.runs_code) == (None, {}, False)
    assert repr(model) == "lakana.Model(_Estimator, format=None, version=None)"
    narrowed = Model(estimator, format="pickle", features=["tenure", "plan"])
    assert narrowed.format == "pickle"
    assert narrowed._features_given == ("tenure", "plan")
    narrowed.features = (Feature("tenure", "long"), Feature("plan", None))
    assert narrowed.feature_names == ("tenure", "plan")
    assert Model(estimator, features=("a",))._features_given == ("a",)
    assert Model(estimator)._features_given is None
    assert model.pointer is None


def test_a_loaded_model_names_the_pointer_it_was_read_by() -> None:
    loaded = Model._loaded(
        _Estimator(),
        format="skops",
        version=3,
        features=(),
        params={},
        metrics={},
        runs_code=False,
        pointer="champion",
    )
    assert (loaded.version, loaded.pointer) == (3, "champion")
    assert repr(loaded) == "lakana.Model(_Estimator, format='skops', version=3, pointer='champion')"


_NAME = (
    "param name {name} must be 1 to 128 letters, digits or _ . : / -, starting with a letter, "
    "digit or _"
)
_VALUE = (
    "param {name} must be a text of at most 1000 characters, a whole number, a finite number or "
    "true/false"
)


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (
            {"format": "onnx"},
            "format must be one of skops, skops-arrow, lightgbm, xgboost or pickle, not onnx",
        ),
        (
            {"format": 3},
            "format must be one of skops, skops-arrow, lightgbm, xgboost or pickle, not int",
        ),
        ({"params": {"a b": 1}}, _NAME.format(name="a b")),
        ({"params": {"x;drop": 1}}, _NAME.format(name="x;drop")),
        ({"params": {"x" * 129: 1}}, _NAME.format(name="x" * 129)),
        ({"params": {"‮": 1}}, _NAME.format(name="\\u202e")),
        ({"params": {1: 1}}, _NAME.format(name="int")),
        ({"params": {"a": "x" * 1001}}, _VALUE.format(name="a")),
        ({"params": {"a": "a‮b"}}, _VALUE.format(name="a")),
        ({"params": {"a": math.nan}}, _VALUE.format(name="a")),
        ({"params": {"a": 2**63}}, _VALUE.format(name="a")),
        ({"params": {"a": [1]}}, _VALUE.format(name="a")),
        (
            {"params": {f"p{i}": i for i in range(257)}},
            "The version records 257 params; at most 256 can be stored with one version",
        ),
        (
            {"features": "tenure"},
            "features= must be a list of distinct column names of 1 to 255 visible characters, "
            'such as ["tenure", "plan"]',
        ),
        ({"features": ["a", "a"]}, "features= must be a list of distinct column names"),
        ({"features": [""]}, "features= must be a list of distinct column names"),
        ({"features": ["a\nb"]}, "features= must be a list of distinct column names"),
        ({"features": [3]}, "features= must be a list of distinct column names"),
        (
            {"features": [f"c{i}" for i in range(2001)]},
            "The version records 2001 features; at most 2000 can be stored with one version",
        ),
    ],
)
def test_model_refuses_what_the_server_refuses(arguments: dict[str, object], message: str) -> None:
    with pytest.raises(ValueError) as refused:
        Model(_Estimator(), **arguments)  # ty: ignore[invalid-argument-type]
    assert str(refused.value).startswith(message)


def test_log_outside_a_task_raises() -> None:
    for log in (log_metrics, log_params):
        with pytest.raises(RuntimeError) as refused:
            log({"a": 1})
        assert str(refused.value) == LOG_OUTSIDE
    assert LOG_OUTSIDE == (
        "lakana.log_metrics() and lakana.log_params() are available only while an asset declared "
        'with output="model" runs as a task'
    )


def test_logs_collect_metrics_and_params(model_task: context.ModelLog) -> None:
    log_metrics({"auc": 0.91}, rows=1200)
    log_metrics(f1=0.5)
    log_params({"C": 1.0}, kernel="rbf", scaled=False)
    assert model_task.metrics == {"auc": 0.91, "rows": 1200.0, "f1": 0.5}
    assert isinstance(model_task.metrics["rows"], float)
    assert model_task.params == {"C": 1.0, "kernel": "rbf", "scaled": False}


@pytest.mark.parametrize(
    ("first", "second", "message"),
    [
        (
            lambda: log_metrics(auc=0.9),
            lambda: log_metrics({"auc": 0.8}),
            "metric 'auc' is given twice; log each metric once per run",
        ),
        (
            lambda: log_params(C=1),
            lambda: log_params(C=2),
            "param 'C' is given twice; log each param once per run",
        ),
        (
            lambda: None,
            lambda: log_params({"C": 1}, C=2),
            "param 'C' is given twice; log each param once per run",
        ),
        (
            lambda: None,
            lambda: log_metrics({"auc": 1}, auc=2),
            "metric 'auc' is given twice; log each metric once per run",
        ),
    ],
)
def test_a_name_logged_twice_is_refused(
    model_task: context.ModelLog,
    first: Callable[[], object],
    second: Callable[[], object],
    message: str,
) -> None:
    first()
    with pytest.raises(ValueError) as refused:
        second()
    assert str(refused.value) == message


@pytest.mark.parametrize(
    ("value", "said"),
    [
        (math.nan, "nan"),
        (math.inf, "inf"),
        ("0.9", "a text"),
        (True, "true/false"),
        (10**400, "inf"),
        (None, "NoneType"),
    ],
)
def test_a_metric_that_is_not_finite_is_refused(
    model_task: context.ModelLog, value: object, said: str
) -> None:
    with pytest.raises(ValueError) as refused:
        log_metrics({"auc": value})  # ty: ignore[invalid-argument-type]
    assert str(refused.value) == f"metric auc is {said}; a metric must be a finite number"
    assert model_task.metrics == {}


def test_too_many_logged_metrics_or_params_are_refused(model_task: context.ModelLog) -> None:
    log_metrics({f"m{i}": i for i in range(256)})
    with pytest.raises(ValueError, match="The version records 257 metrics; at most 256"):
        log_metrics(extra=1)
    log_params({f"p{i}": i for i in range(256)})
    with pytest.raises(ValueError, match="The version records 257 params; at most 256"):
        log_params(extra=1)
    with pytest.raises(ValueError, match="metric name a b must be"):
        log_metrics({"a b": 1})
