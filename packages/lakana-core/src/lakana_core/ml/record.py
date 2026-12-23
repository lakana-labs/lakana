"""The record of a model version, as a model task sends it with its commit.

Everything in it is untrusted input: the task's code made it. `parse_model_record` reads a JSON
document of exactly the fields of `ModelRecord` (an unknown key is refused, every field but
`format` may be left out) and bounds every value, so the route and the service share one reader
and nothing unbounded reaches the catalog. What the record says about the data it read is only a
list of query run ids; the server checks each one belongs to the committing attempt and takes
the snapshots from the runs themselves (`lakana_core.ml.service`). Whether loading the version
runs code is the server's word, from the format (`RUNS_CODE_FORMATS`), never the record's.
"""

from __future__ import annotations

import math
import re
import unicodedata
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field

from lakana_core.catalog.writes import MAX_SOURCE_NAME
from lakana_core.errors import ValidationError
from lakana_core.identifiers import shown
from lakana_core.ml.formats import (
    MAX_FEATURES,
    MAX_KEY_COLUMNS,
    MAX_METRICS,
    MAX_PARAM_TEXT,
    MAX_PARAMS,
    MAX_READS,
    MAX_TRAINING_SETS,
    MAX_TRAINING_TABLES,
    MODEL_FORMATS,
    NAME_PATTERN,
    XGBOOST_CLASSES,
)

FORMAT_UNKNOWN = (
    "format must be one of skops, skops-arrow, lightgbm, xgboost or pickle, not {value}."
)
NAME_REFUSED = (
    "{what} name {name} must be 1 to 128 letters, digits or _ . : / -, starting with a letter, "
    "digit or _."
)
METRIC_NOT_FINITE = "metric {name} is {value}; a metric must be a finite number."
PARAM_VALUE = (
    "param {name} must be a text of at most 1000 characters, a whole number, a finite number or "
    "true/false."
)
TOO_MANY = "The version records {count} {what}; at most {limit} can be stored with one version."
MODEL_CLASS_UNKNOWN = (
    "model_class {value} is not one Lakana restores for format xgboost; it restores {classes}."
)
RECORD_INVALID = "model_record_invalid"
"""The `code` of every refusal of a training record."""
_NOT_AN_OBJECT = "A model record must be a JSON object with a format."
_UNKNOWN_FIELD = (
    "A model record has no field {name}; it has format, library, library_version, model_class, "
    "features, training_sets, reads, params and metrics."
)
_TEXT = "{what} must be a text of 1 to {limit} visible characters, or null."
_FEATURES = 'features must be a list of {"name": text, "type": text or null}.'
_FEATURE = 'Each feature is an object of exactly "name" and "type".'
_FEATURE_NAME = "A feature name must be a text of 1 to 255 characters without control characters."
_FEATURE_TYPE = "A feature's type must be a text of 1 to 255 characters, or null."
_FEATURE_TWICE = "Feature {name} is named twice; name each feature once."
_READS = "reads must map each parameter to a list of query run ids."
_TRAINING_SETS = "training_sets must be a list of training sets."
_TRAINING_SET = (
    'Each training set is an object of exactly "parameter", "spine", "time" and "tables", with '
    "texts of 1 to 1280 characters and a list of tables."
)
_TRAINING_TABLE = (
    'Each table of a training set is an object of exactly "table", "key", "time" and '
    '"columns": a table name, one or more key columns, a time column or null, and its columns.'
)
_TRAINING_SET_TWICE = "Training set {name} is recorded twice; record each training set once."
_TRAINING_TABLE_TWICE = (
    "Training set {name} names feature table {table} twice; name each feature table once."
)
_MAPPING = "{what} must be an object of names to values."
_MAX_TEXT = {"library": 128, "library_version": 64, "model_class": 255}
_MAX_COLUMN = 255
_SIGNED_64 = 2**63
_FIELDS = frozenset(
    {
        "format",
        "library",
        "library_version",
        "model_class",
        "features",
        "training_sets",
        "reads",
        "params",
        "metrics",
    }
)
_TRAINING_SET_FIELDS = frozenset({"parameter", "spine", "time", "tables"})
_TRAINING_TABLE_FIELDS = frozenset({"table", "key", "time", "columns"})
_HIDDEN = frozenset({"Cc", "Cf", "Cs", "Co", "Zl", "Zp"})
_NAME = re.compile(NAME_PATTERN)


@dataclass(frozen=True)
class FeatureColumn:
    """One feature of a model: a column the model was trained on.

    Parameters
    ----------
    name
        The column's name.
    type
        Its type as the training data had it (``BIGINT``, ``VARCHAR``); `None` when not known.
    """

    name: str
    type: str | None


@dataclass(frozen=True)
class TrainingTable:
    """A feature table of a training set.

    Parameters
    ----------
    table
        Its dotted name.
    key
        The entity key columns it was joined on.
    time
        Its event-time column; `None` for a table that keeps history.
    columns
        The columns taken from it, in order.
    """

    table: str
    key: tuple[str, ...]
    time: str | None
    columns: tuple[str, ...]


@dataclass(frozen=True)
class TrainingRecord:
    """A training set a model version was trained on.

    Parameters
    ----------
    parameter
        The function parameter that received it.
    spine
        The spine's dotted name.
    time
        The spine's time column.
    tables
        Its feature tables.
    """

    parameter: str
    spine: str
    time: str
    tables: tuple[TrainingTable, ...] = ()


@dataclass(frozen=True)
class ModelRecord:
    """What a model task says about the version it stores.

    Parameters
    ----------
    format
        One of `MODEL_FORMATS`.
    library
        The library that made the model (``scikit-learn``); `None` when not known.
    library_version
        Its version.
    model_class
        The model's class (``sklearn.pipeline.Pipeline``); for format ``xgboost`` one of
        `XGBOOST_CLASSES`.
    features
        The columns it was trained on, in order.
    training_sets
        The training sets it was trained on.
    reads
        Each parameter of the asset to the query runs that read it, in this attempt.
    params
        Its params.
    metrics
        Its metrics.
    """

    format: str
    library: str | None = None
    library_version: str | None = None
    model_class: str | None = None
    features: tuple[FeatureColumn, ...] = ()
    training_sets: tuple[TrainingRecord, ...] = ()
    reads: Mapping[str, tuple[uuid.UUID, ...]] = field(default_factory=dict)
    params: Mapping[str, str | int | float | bool] = field(default_factory=dict)
    metrics: Mapping[str, float] = field(default_factory=dict)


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


def _text(value: object, limit: int) -> bool:
    """Say whether a value is a visible text of 1 to `limit` characters.

    Parameters
    ----------
    value
        The value; of any type.
    limit
        The most characters.

    Returns
    -------
    bool
        The answer.
    """
    return isinstance(value, str) and 0 < len(value) <= limit and _visible(value)


def _bounded(count: int, limit: int, what: str) -> None:
    """Refuse a count over its limit.

    Parameters
    ----------
    count
        How many the record has.
    limit
        How many one version may have.
    what
        The plural noun for the message.

    Raises
    ------
    ValidationError
        With `TOO_MANY` when `count` is over `limit`.
    """
    if count > limit:
        raise ValidationError(
            TOO_MANY.format(count=count, what=what, limit=limit), code=RECORD_INVALID
        )


def _optional_text(document: Mapping[str, object], name: str) -> str | None:
    """Read one optional text field.

    Parameters
    ----------
    document
        The record.
    name
        The field.

    Returns
    -------
    str or None
        The text, or `None` when absent or null.

    Raises
    ------
    ValidationError
        If the value is neither null nor a visible text of its length.
    """
    value = document.get(name)
    if value is None:
        return None
    limit = _MAX_TEXT[name]
    if not _text(value, limit):
        raise ValidationError(_TEXT.format(what=name, limit=limit), code=RECORD_INVALID)
    return str(value)


def _format(value: object) -> str:
    """Read the format.

    Parameters
    ----------
    value
        The record's `format`.

    Returns
    -------
    str
        One of `MODEL_FORMATS`.

    Raises
    ------
    ValidationError
        With `FORMAT_UNKNOWN` otherwise.
    """
    if value not in MODEL_FORMATS:
        raise ValidationError(FORMAT_UNKNOWN.format(value=shown(value)), code=RECORD_INVALID)
    return str(value)


def _features(value: object) -> tuple[FeatureColumn, ...]:
    """Read the features.

    Parameters
    ----------
    value
        The record's `features`.

    Returns
    -------
    tuple of FeatureColumn
        The features, in order.

    Raises
    ------
    ValidationError
        If it is not a list of at most `MAX_FEATURES` objects of a visible name (at most 255
        characters, each once) and a type (the same, or null).
    """
    if not isinstance(value, list):
        raise ValidationError(_FEATURES, code=RECORD_INVALID)
    _bounded(len(value), MAX_FEATURES, "features")
    features: list[FeatureColumn] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, dict) or item.keys() != {"name", "type"}:
            raise ValidationError(_FEATURE, code=RECORD_INVALID)
        name, kind = item["name"], item["type"]
        if not _text(name, _MAX_COLUMN):
            raise ValidationError(_FEATURE_NAME, code=RECORD_INVALID)
        if kind is not None and not _text(kind, _MAX_COLUMN):
            raise ValidationError(_FEATURE_TYPE, code=RECORD_INVALID)
        if name in seen:
            raise ValidationError(_FEATURE_TWICE.format(name=shown(name)), code=RECORD_INVALID)
        seen.add(name)
        features.append(FeatureColumn(name, kind))
    return tuple(features)


def _columns(value: object, *, empty: bool) -> tuple[str, ...] | None:
    """Read a list of column names.

    Parameters
    ----------
    value
        The list; of any type.
    empty
        Whether an empty list is allowed.

    Returns
    -------
    tuple of str or None
        The names; `None` unless it is a list of visible texts of at most 255 characters.
    """
    if not isinstance(value, list) or (not value and not empty):
        return None
    if not all(_text(column, _MAX_COLUMN) for column in value):
        return None
    return tuple(value)


def _training_table(value: object) -> TrainingTable:
    """Read one feature table of a training set.

    Parameters
    ----------
    value
        The table's object.

    Returns
    -------
    TrainingTable
        The table.

    Raises
    ------
    ValidationError
        With `_TRAINING_TABLE` unless it has exactly its four fields, well formed.
    """
    if not isinstance(value, dict) or value.keys() != _TRAINING_TABLE_FIELDS:
        raise ValidationError(_TRAINING_TABLE, code=RECORD_INVALID)
    table, time = value["table"], value["time"]
    key = _columns(value["key"], empty=False)
    columns = _columns(value["columns"], empty=True)
    if key is not None:
        _bounded(len(key), MAX_KEY_COLUMNS, "key columns of a feature table")
    if columns is not None:
        _bounded(len(columns), MAX_FEATURES, "columns of a feature table")
    if (
        not _text(table, MAX_SOURCE_NAME)
        or key is None
        or columns is None
        or (time is not None and not _text(time, _MAX_COLUMN))
    ):
        raise ValidationError(_TRAINING_TABLE, code=RECORD_INVALID)
    return TrainingTable(str(table), key, time, columns)


def _training_sets(value: object) -> tuple[TrainingRecord, ...]:
    """Read the training sets.

    Parameters
    ----------
    value
        The record's `training_sets`.

    Returns
    -------
    tuple of TrainingRecord
        The training sets, in order.

    Raises
    ------
    ValidationError
        If it is not a list of at most `MAX_TRAINING_SETS` training sets, each with at most
        `MAX_TRAINING_TABLES` tables and a parameter of its own.
    """
    if not isinstance(value, list):
        raise ValidationError(_TRAINING_SETS, code=RECORD_INVALID)
    _bounded(len(value), MAX_TRAINING_SETS, "training sets")
    records: list[TrainingRecord] = []
    for item in value:
        if not isinstance(item, dict) or item.keys() != _TRAINING_SET_FIELDS:
            raise ValidationError(_TRAINING_SET, code=RECORD_INVALID)
        parameter, spine, time, tables = (
            item["parameter"],
            item["spine"],
            item["time"],
            item["tables"],
        )
        if not all(
            _text(text, MAX_SOURCE_NAME) for text in (parameter, spine, time)
        ) or not isinstance(tables, list):
            raise ValidationError(_TRAINING_SET, code=RECORD_INVALID)
        _bounded(len(tables), MAX_TRAINING_TABLES, "feature tables")
        if any(record.parameter == parameter for record in records):
            raise ValidationError(
                _TRAINING_SET_TWICE.format(name=shown(parameter)), code=RECORD_INVALID
            )
        read = tuple(_training_table(t) for t in tables)
        names = [table.table for table in read]
        twice = sorted({name for name in names if names.count(name) > 1})
        if twice:
            raise ValidationError(
                _TRAINING_TABLE_TWICE.format(name=shown(parameter), table=shown(twice[0])),
                code=RECORD_INVALID,
            )
        records.append(TrainingRecord(str(parameter), str(spine), str(time), read))
    return tuple(records)


def _reads(value: object) -> dict[str, tuple[uuid.UUID, ...]]:
    """Read the query runs of each parameter.

    Parameters
    ----------
    value
        The record's `reads`.

    Returns
    -------
    dict
        Parameter to its query runs.

    Raises
    ------
    ValidationError
        If it is not an object of visible parameter names to lists of UUID texts, or names more
        than `MAX_READS` runs in all.
    """
    if not isinstance(value, dict):
        raise ValidationError(_READS, code=RECORD_INVALID)
    reads: dict[str, tuple[uuid.UUID, ...]] = {}
    count = 0
    for parameter, ids in value.items():
        if not _text(parameter, _MAX_COLUMN) or not isinstance(ids, list):
            raise ValidationError(_READS, code=RECORD_INVALID)
        count += len(ids)
        _bounded(count, MAX_READS, "reads")
        try:
            reads[parameter] = tuple(uuid.UUID(text) for text in ids)
        except (TypeError, ValueError, AttributeError):
            raise ValidationError(_READS, code=RECORD_INVALID) from None
    return reads


def _mapping(value: object, what: str, limit: int) -> dict[str, object]:
    """Read the params or the metrics as names to values, checking the names.

    Parameters
    ----------
    value
        The record's field.
    what
        ``params`` or ``metrics``.
    limit
        Most entries.

    Returns
    -------
    dict
        The names to their values, unchecked.

    Raises
    ------
    ValidationError
        If it is not an object, has more than `limit` entries, or a name is not of
        `NAME_PATTERN`.
    """
    if not isinstance(value, dict):
        raise ValidationError(_MAPPING.format(what=what), code=RECORD_INVALID)
    _bounded(len(value), limit, what)
    for name in value:
        if not isinstance(name, str) or _NAME.match(name) is None:
            raise ValidationError(
                NAME_REFUSED.format(what=what[:-1], name=shown(name)), code=RECORD_INVALID
            )
    return value


def _param(name: str, value: object) -> str | int | float | bool:
    """Check one param's value.

    Parameters
    ----------
    name
        Its name, already checked.
    value
        Its value.

    Returns
    -------
    str, int, float or bool
        The value.

    Raises
    ------
    ValidationError
        With `PARAM_VALUE` unless it is a visible text of at most `MAX_PARAM_TEXT` characters, a
        64-bit whole number, a finite number or a boolean.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and -_SIGNED_64 <= value < _SIGNED_64:
        return value
    if isinstance(value, float) and math.isfinite(value):
        return value
    if isinstance(value, str) and len(value) <= MAX_PARAM_TEXT and _visible(value):
        return value
    raise ValidationError(PARAM_VALUE.format(name=name), code=RECORD_INVALID)


def _metric(name: str, value: object) -> float:
    """Check one metric's value.

    Parameters
    ----------
    name
        Its name, already checked.
    value
        Its value.

    Returns
    -------
    float
        The value as a float.

    Raises
    ------
    ValidationError
        With `METRIC_NOT_FINITE` unless it is a finite `int` or `float` (not a boolean).
    """
    if isinstance(value, bool):
        said = "true/false"
    elif isinstance(value, int | float):
        number = float(value)
        if math.isfinite(number):
            return number
        said = repr(number)
    elif isinstance(value, str):
        said = "a text"
    else:
        said = shown(value)
    raise ValidationError(METRIC_NOT_FINITE.format(name=name, value=said), code=RECORD_INVALID)


def parse_model_record(document: object) -> ModelRecord:
    """Read and bound a model version's record, as a model task sent it.

    Parameters
    ----------
    document
        The decoded JSON; untrusted.

    Returns
    -------
    ModelRecord
        The record. Metrics are floats.

    Raises
    ------
    ValidationError
        If it is not an object with a known `format`, has a field `ModelRecord` does not have,
        or any value is malformed or over its limit (`TOO_MANY`, `NAME_REFUSED`,
        `METRIC_NOT_FINITE`, `PARAM_VALUE`, `MODEL_CLASS_UNKNOWN`). No message echoes a value
        except through `shown`.
    """
    if not isinstance(document, dict) or "format" not in document:
        raise ValidationError(_NOT_AN_OBJECT, code=RECORD_INVALID)
    for name in document:
        if name not in _FIELDS:
            raise ValidationError(_UNKNOWN_FIELD.format(name=shown(name)), code=RECORD_INVALID)
    model_format = _format(document["format"])
    model_class = _optional_text(document, "model_class")
    if model_format == "xgboost" and model_class not in XGBOOST_CLASSES:
        raise ValidationError(
            MODEL_CLASS_UNKNOWN.format(
                value="null" if model_class is None else shown(model_class),
                classes=f"{', '.join(XGBOOST_CLASSES[:-1])} and {XGBOOST_CLASSES[-1]}",
            ),
            code=RECORD_INVALID,
        )
    params = _mapping(document.get("params", {}), "params", MAX_PARAMS)
    metrics = _mapping(document.get("metrics", {}), "metrics", MAX_METRICS)
    return ModelRecord(
        format=model_format,
        library=_optional_text(document, "library"),
        library_version=_optional_text(document, "library_version"),
        model_class=model_class,
        features=_features(document.get("features", [])),
        training_sets=_training_sets(document.get("training_sets", [])),
        reads=_reads(document.get("reads", {})),
        params={name: _param(name, value) for name, value in params.items()},
        metrics={name: _metric(name, value) for name, value in metrics.items()},
    )
