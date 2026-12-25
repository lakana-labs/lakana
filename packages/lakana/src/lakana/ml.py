"""Train a model in an asset: `Model`, `log_metrics` and `log_params`.

An asset declared ``@asset(output="model")`` returns ``lakana.Model(model, params={...})``. The
harness stores the model in a safe format as the next version of the model and records, with no
further code, what it was trained on: the training set's input snapshots, the feature list
(names and types), the commit, the run and the params. ``lakana.log_metrics`` and
``lakana.log_params`` add metrics and params to the same version while the task runs.

What `Model` and the two logs check here is what the server refuses as well, so a mistake fails
inside the function, where the traceback points at it.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from lakana import context
from lakana._artifact_manifest import shown
from lakana._model_formats import (
    MAX_FEATURES,
    MAX_METRICS,
    MAX_PARAM_TEXT,
    MAX_PARAMS,
    MODEL_FORMATS,
    NAME_PATTERN,
)

__all__ = ["Feature", "Model", "log_metrics", "log_params"]

FORMAT_UNKNOWN = (
    "format must be one of skops, skops-arrow, lightgbm, xgboost or pickle, not {value}"
)
NAME_REFUSED = (
    "{what} name {name} must be 1 to 128 letters, digits or _ . : / -, starting with a letter, "
    "digit or _"
)
METRIC_NOT_FINITE = "metric {name} is {value}; a metric must be a finite number"
PARAM_VALUE = (
    "param {name} must be a text of at most 1000 characters, a whole number, a finite number or "
    "true/false"
)
TOO_MANY = "The version records {count} {what}; at most {limit} can be stored with one version"
LOG_OUTSIDE = (
    "lakana.log_metrics() and lakana.log_params() are available only while an asset declared with "
    'output="model" runs as a task'
)
LOGGED_TWICE = "{what} {name!r} is given twice; log each {what} once per run"
FEATURES_REFUSED = (
    "features= must be a list of distinct column names of 1 to 255 visible characters, such as "
    '["tenure", "plan"]'
)

_NAME = re.compile(NAME_PATTERN)
_HIDDEN = frozenset({"Cc", "Cf", "Cs", "Co", "Zl", "Zp"})
_SIGNED_64 = 2**63
_MAX_COLUMN = 255


# The copy of `lakana_core.ml.record._visible`: the SDK cannot import lakana_core, and refusing
# here exactly what the server refuses needs the same test.
# jscpd:ignore-start
def _visible(text: str) -> bool:
    """Say whether a text holds no control, format, surrogate, private-use or separator mark.

    Parameters
    ----------
    text
        The text.

    Returns
    -------
    bool
        `True` when every character can be shown as it is.
    """
    return not any(unicodedata.category(char) in _HIDDEN for char in text)
    # jscpd:ignore-end


def _check_name(what: str, name: object) -> str:
    """Refuse a param's or a metric's name the server would refuse.

    Parameters
    ----------
    what
        ``param`` or ``metric``.
    name
        The name.

    Returns
    -------
    str
        The name.

    Raises
    ------
    ValueError
        With `NAME_REFUSED`.
    """
    if not isinstance(name, str) or _NAME.match(name) is None:
        raise ValueError(NAME_REFUSED.format(what=what, name=shown(name)))
    return name


def _check_param(name: object, value: object) -> str | int | float | bool:
    """Check one param.

    Parameters
    ----------
    name
        Its name.
    value
        Its value.

    Returns
    -------
    str, int, float or bool
        The value.

    Raises
    ------
    ValueError
        With `NAME_REFUSED` for the name, `PARAM_VALUE` unless the value is a visible text of at
        most 1,000 characters, a 64-bit whole number, a finite number or a boolean.
    """
    checked = _check_name("param", name)
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and -_SIGNED_64 <= value < _SIGNED_64:
        return value
    if isinstance(value, float) and math.isfinite(value):
        return value
    if isinstance(value, str) and len(value) <= MAX_PARAM_TEXT and _visible(value):
        return value
    raise ValueError(PARAM_VALUE.format(name=checked))


def _check_metric(name: object, value: object) -> float:
    """Check one metric.

    Parameters
    ----------
    name
        Its name.
    value
        Its value.

    Returns
    -------
    float
        The value as a float.

    Raises
    ------
    ValueError
        With `NAME_REFUSED` for the name, `METRIC_NOT_FINITE` unless the value is a finite `int`
        or `float` (not a boolean).
    """
    checked = _check_name("metric", name)
    if isinstance(value, bool):
        said = "true/false"
    elif isinstance(value, int | float):
        try:
            number = float(value)
        except OverflowError:
            number = math.inf
        if math.isfinite(number):
            return number
        said = repr(number)
    elif isinstance(value, str):
        said = "a text"
    else:
        said = shown(value)
    raise ValueError(METRIC_NOT_FINITE.format(name=checked, value=said))


def _bounded(count: int, limit: int, what: str) -> None:
    """Refuse a count over its limit.

    Parameters
    ----------
    count
        How many there are.
    limit
        How many one version may have.
    what
        The plural noun for the message.

    Raises
    ------
    ValueError
        With `TOO_MANY` when `count` is over `limit`.
    """
    if count > limit:
        raise ValueError(TOO_MANY.format(count=count, what=what, limit=limit))


def _merged(
    given: Mapping[str, object] | None, named: Mapping[str, object], what: str
) -> dict[str, object]:
    """Join a mapping and keyword arguments, refusing a name given in both.

    Parameters
    ----------
    given
        The mapping, or `None`.
    named
        The keyword arguments.
    what
        ``param`` or ``metric``.

    Returns
    -------
    dict
        Both, the mapping's first.

    Raises
    ------
    ValueError
        With `LOGGED_TWICE` for a name in both.
    """
    first = dict(given or {})
    for name in named:
        if name in first:
            raise ValueError(LOGGED_TWICE.format(what=what, name=name))
    return {**first, **named}


def _features(features: Sequence[str] | None) -> tuple[str, ...] | None:
    """Check `Model`'s `features`.

    Parameters
    ----------
    features
        The column names, or `None`.

    Returns
    -------
    tuple of str or None
        The names in order; `None` when not given.

    Raises
    ------
    ValueError
        With `FEATURES_REFUSED` for anything but a list or tuple of distinct visible names, and
        `TOO_MANY` for more than 2,000.
    """
    if features is None:
        return None
    if isinstance(features, str) or not isinstance(features, list | tuple):
        raise ValueError(FEATURES_REFUSED)
    _bounded(len(features), MAX_FEATURES, "features")
    names = tuple(features)
    if not all(
        isinstance(name, str) and 0 < len(name) <= _MAX_COLUMN and _visible(name) for name in names
    ) or len(set(names)) != len(names):
        raise ValueError(FEATURES_REFUSED)
    return names


@dataclass(frozen=True)
class Feature:
    """One feature of a model: a column it was trained on.

    Parameters
    ----------
    name
        The column's name.
    type
        Its type as the training data had it (``long``, ``string``, ``double``); `None` when not
        known.
    """

    name: str
    type: str | None


class Model:
    """A trained model, as an asset declared ``@asset(output="model")`` returns it.

    Lakana stores it in a safe format as the next version of the model, and records, without
    further code, what it was trained on: the training set's input snapshots, the feature list
    (names and types), the commit, the run, and its params. A model asset's function ends with
    ``return lakana.Model(model, params={"C": 1.0})``, and may call ``lakana.log_metrics(auc=0.91)``
    before it.

    ``lakana.Model(model, *, params=None, format=None, features=None)``: `model` is the trained
    model; `params` its training settings by name (a text of at most 1,000 characters, a whole
    number, a finite number or `True`/`False` each, at most 256 with those `log_params` adds);
    `format` one of ``skops``, ``skops-arrow``, ``lightgbm``, ``xgboost`` or ``pickle``, chosen by
    the model's type when left out; `features` the columns the model takes, in order, which by
    default are every feature column of the asset's one training set.

    The format follows the model's type: skops for scikit-learn, skops-arrow (skops, with
    the model's pandas data as Arrow) for statsforecast and sktime, LightGBM's text format,
    XGBoost's JSON. Anything else needs ``format="pickle"``, which marks the version as code that
    runs when it is loaded.

    Parameters
    ----------
    model
        The trained model.
    params
        Its params: names of 1 to 128 letters, digits or ``_ . : / -``; values a text of at most
        1,000 characters, a whole number, a finite number or `True`/`False`. At most 256, with
        those `log_params` adds; a name may not be given in both.
    format
        ``skops``, ``skops-arrow``, ``lightgbm``, ``xgboost`` or ``pickle``; `None` chooses by the
        model's type.
    features
        The columns the model takes, in order: a subset of the training set's feature columns.
        `None` takes every feature column of the asset's one training set. An asset without a
        training set names them here, and their types are recorded as unknown.

    A scoring asset that names the model as an input (``inputs={"model": "gold.churn_model"}``)
    receives it loaded, as a `Model` whose `model` is the trained model and whose `features`,
    `version`, `params`, `metrics`, `format` and `runs_code` are those of the version it loaded,
    and whose `pointer` names the pointer it was read by (``"gold.churn_model@champion"``).

    Attributes
    ----------
    features : tuple of Feature
        The columns the model takes, in order: for a loaded model, those it was trained on.
    feature_names : tuple of str
        The names of `features`, in order.
    version : int or None
        The version a loaded model was stored as; `None` before it is stored.
    pointer : str or None
        The pointer a loaded model was read by, such as ``"champion"``; `None` for a model read
        by its version or as the latest, and before it is stored.
    metrics : dict
        A loaded model's metrics; empty before it is stored.
    runs_code : bool
        Whether loading the stored version runs code (format ``pickle``).

    Raises
    ------
    ValueError
        For a format, a param or a feature list the server would refuse.
    """

    def __init__(
        self,
        model: object,
        *,
        params: Mapping[str, str | int | float | bool] | None = None,
        format: str | None = None,
        features: Sequence[str] | None = None,
    ) -> None:
        if format is not None and format not in MODEL_FORMATS:
            raise ValueError(FORMAT_UNKNOWN.format(value=shown(format)))
        given = dict(params or {})
        _bounded(len(given), MAX_PARAMS, "params")
        self.model = model
        self.params: dict[str, str | int | float | bool] = {
            name: _check_param(name, value) for name, value in given.items()
        }
        self.format = format
        self._features_given = _features(features)
        self.features: tuple[Feature, ...] = ()
        self.version: int | None = None
        self.pointer: str | None = None
        self.metrics: dict[str, float] = {}
        self.runs_code = False

    @classmethod
    def _loaded(
        cls,
        model: object,
        *,
        format: str,
        version: int,
        features: tuple[Feature, ...],
        params: Mapping[str, str | int | float | bool],
        metrics: Mapping[str, float],
        runs_code: bool,
        pointer: str | None = None,
    ) -> Model:
        """Build the `Model` a scoring asset's model input receives, from a stored version.

        The record was checked by the server when it was stored, so it is not checked again.

        Parameters
        ----------
        model
            The loaded model.
        format
            The version's format.
        version
            The version's number.
        features
            Its features, in order.
        params
            Its params.
        metrics
            Its metrics.
        runs_code
            Whether loading it ran code it carries (``pickle``).
        pointer
            The pointer it was read by; `None` for none.

        Returns
        -------
        Model
            The model with its record.
        """
        loaded = cls(model)
        loaded.format = format
        loaded.version = version
        loaded.features = features
        loaded.params = dict(params)
        loaded.metrics = dict(metrics)
        loaded.runs_code = runs_code
        loaded.pointer = pointer
        return loaded

    @property
    def feature_names(self) -> tuple[str, ...]:
        """Name the features in order.

        Returns
        -------
        tuple of str
            The names of `features`.
        """
        return tuple(feature.name for feature in self.features)

    def __repr__(self) -> str:
        """Show the model's class, format and version.

        Returns
        -------
        str
            A short description; never the params' values.
        """
        kind = type(self.model).__qualname__
        pointer = "" if self.pointer is None else f", pointer={self.pointer!r}"
        return f"lakana.Model({kind}, format={self.format!r}, version={self.version!r}{pointer})"


def _log() -> context.ModelLog:
    """Return the running model task's log.

    Returns
    -------
    context.ModelLog
        The log.

    Raises
    ------
    RuntimeError
        With `LOG_OUTSIDE` outside a model task.
    """
    log = context.model_log()
    if log is None:
        raise RuntimeError(LOG_OUTSIDE)
    return log


def log_metrics(metrics: Mapping[str, float] | None = None, /, **named: float) -> None:
    """Record metrics of the model this task trains, such as its AUC on a held-out set.

    ``lakana.log_metrics({"auc": 0.91})`` and ``lakana.log_metrics(auc=0.91)`` do the same. The
    metrics are stored with the model version the task stores.

    Parameters
    ----------
    metrics
        Each metric's name to its value: a finite number.
    **named
        More metrics, as keyword arguments.

    Raises
    ------
    RuntimeError
        Outside a task of an asset declared with ``output="model"``.
    ValueError
        For a name or a value the server would refuse, a metric logged twice in the run, or more
        than 256 metrics.
    """
    log = _log()
    given = _merged(metrics, named, "metric")
    checked = {name: _check_metric(name, value) for name, value in given.items()}
    for name in checked:
        if name in log.metrics:
            raise ValueError(LOGGED_TWICE.format(what="metric", name=name))
    _bounded(len(log.metrics) + len(checked), MAX_METRICS, "metrics")
    log.metrics.update(checked)


def log_params(
    params: Mapping[str, str | int | float | bool] | None = None, /, **named: object
) -> None:
    """Record params of the model this task trains, such as a hyperparameter it chose.

    ``lakana.log_params({"C": 1.0})`` and ``lakana.log_params(C=1.0)`` do the same. The params
    are stored with the model version, beside those given to `Model`; a name may be given only
    once.

    Parameters
    ----------
    params
        Each param's name to its value: a text of at most 1,000 characters, a whole number, a
        finite number or `True`/`False`.
    **named
        More params, as keyword arguments.

    Raises
    ------
    RuntimeError
        Outside a task of an asset declared with ``output="model"``.
    ValueError
        For a name or a value the server would refuse, a param logged twice in the run, or more
        than 256 params.
    """
    log = _log()
    given = _merged(params, named, "param")
    checked = {name: _check_param(name, value) for name, value in given.items()}
    for name in checked:
        if name in log.params:
            raise ValueError(LOGGED_TWICE.format(what="param", name=name))
    _bounded(len(log.params) + len(checked), MAX_PARAMS, "params")
    log.params.update(checked)
