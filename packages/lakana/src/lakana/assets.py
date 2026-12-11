"""The `@asset` decorator: the contract of a Python asset.

One file under `assets/` holds one decorated function. Deploy reads the
decorator with `ast` and never imports the file; at run time the harness
(`lakana.runner`) imports it, finds the function carrying `AssetSpec` and
calls it with one `polars.DataFrame` per declared input. A parameter named
``ctx`` is not an input: it is reserved for the asset's context. An asset returns a
`polars.DataFrame`; with ``output="artifact"`` it writes files into
`output_dir` and returns a `pathlib.Path` inside that directory instead. An input wrapped in
`batched` arrives as an iterable of DataFrames, one per batch, and a function that yields
DataFrames writes its table in batches, committed once.
"""

from __future__ import annotations

import datetime
import inspect
import math
import re
import unicodedata
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar, cast

F = TypeVar("F", bound=Callable[..., object])

ASSET_ATTRIBUTE = "__lakana_asset__"
"""The attribute `asset` sets on the decorated function."""

MAX_KEEP_VERSIONS = 2**31 - 1
"""The largest `keep_versions`; deploy refuses the same values (a parity test pins both)."""

DECIMALS_MODES = ("float", "exact")
"""The values of `decimals`; deploy accepts the same two (a parity test pins both)."""

CONNECTION_NAME = re.compile(r"\A[a-z][a-z0-9-]{0,62}\Z")
"""A connection's name; deploy checks the same pattern (a parity test pins both)."""

MAX_CONNECTIONS = 16
"""The most connections one asset declares; deploy refuses more (a parity test pins both)."""

WRITE_CHOICES = ("replace", "append", "merge", "history")
"""The values of `write`; deploy accepts the same four (a parity test pins both). The harness
writes `history` through `client.tables.history` (task description version 4)."""

MODEL_KINDS = ("fact", "dimension", "wide", "staging", "feature")
"""The values of `kind`; the same as `lakana_core.projects.asset_model.MODEL_KINDS` (a parity
test pins both)."""

AGGREGATIONS = ("sum", "count", "min", "max", "avg", "count_distinct", "none")
"""A measure's aggregations; the same as `lakana_core.projects.measures.AGGREGATIONS` (a parity
test pins both)."""

ADDITIVITIES = ("additive", "semi", "non")
"""A measure's additivities (a parity test pins them)."""

UNITS = (
    "count",
    "percent",
    "ratio",
    "millisecond",
    "second",
    "minute",
    "hour",
    "day",
    "byte",
    "gram",
    "kilogram",
    "tonne",
    "metre",
    "kilometre",
    "litre",
    "kilowatt_hour",
    "degree_celsius",
)
"""A measure's units (a parity test pins them)."""

# jscpd:ignore-start
# The same two lists as `lakana_core.projects.measures`; the SDK may not import core.
# `test_the_measure_values_are_the_same_in_core_and_the_sdk` pins them.
_CURRENT_TEXT = (
    "AED AFN ALL AMD AOA ARS AUD AWG AZN BAM BBD BDT BHD BIF BMD BND BOB BOV BRL BSD BTN BWP "
    "BYN BZD CAD CDF CHE CHF CHW CLF CLP CNY COP COU CRC CUP CVE CZK DJF DKK DOP DZD EGP ERN "
    "ETB EUR FJD FKP GBP GEL GHS GIP GMD GNF GTQ GYD HKD HNL HTG HUF IDR ILS INR IQD IRR ISK "
    "JMD JOD JPY KES KGS KHR KMF KPW KRW KWD KYD KZT LAK LBP LKR LRD LSL LYD MAD MDL MGA MKD "
    "MMK MNT MOP MRU MUR MVR MWK MXN MXV MYR MZN NAD NGN NIO NOK NPR NZD OMR PAB PEN PGK PHP "
    "PKR PLN PYG QAR RON RSD RUB RWF SAR SBD SCR SDG SEK SGD SHP SLE SOS SRD SSP STN SVC SYP "
    "SZL THB TJS TMT TND TOP TRY TTD TWD TZS UAH UGX USD USN UYI UYU UYW UZS VED VES VND VUV "
    "WST XAF XAG XAU XBA XBB XBC XBD XCD XCG XDR XOF XPD XPF XPT XSU XUA YER ZAR ZMW ZWG"
)
CURRENT_CURRENCIES = frozenset(_CURRENT_TEXT.split())
"""ISO 4217 List One as of 2026, without XTS and XXX (a parity test pins them)."""

_WITHDRAWN_TEXT = (
    "ANG ATS AZM BEF BGN BYR CUC CYP DEM EEK ESP FIM FRF GHC GRD HRK IEP ITL LTL LUF LVL MRO "
    "MTL NLG PTE ROL SIT SKK SLL STD TMM TRL VEB VEF ZMK ZWL"
)
WITHDRAWN_CURRENCIES = frozenset(_WITHDRAWN_TEXT.split())
"""Codes withdrawn since 1999 that historic data still carries (a parity test pins them)."""
# jscpd:ignore-end

CURRENCY_CODES = CURRENT_CURRENCIES | WITHDRAWN_CURRENCIES
"""The currencies a measure may declare, in capitals."""

MAX_MEASURES = 100
"""The most measures one asset declares (a parity test pins the number)."""

MAX_FEATURE_NAMES = 100
"""The most names one training set's `features` lists; deploy refuses more (a parity test pins
both)."""

MAX_FEATURE_TABLES = 16
"""The most distinct feature tables one training set joins. The deploy enforces it, because only
it knows which names are tables and which are columns; it is here for parity (a test pins both)."""

_MEASURE_KEYS = (
    "aggregation",
    "additivity",
    "not_over",
    "unit",
    "currency",
    "label",
    "description",
)
_MAX_LABEL_CHARS = 100
_FREE_TEXT_MESSAGE = (
    "must not contain a surrogate, a control character other than a newline or tab, "
    "a bidirectional control or a line separator"
)
_MAX_DESCRIPTION_CHARS = 4000
_IDENTIFIER_MESSAGE = (
    "must not contain a control, format or surrogate character or a line separator"
)
_IDENTIFIER_CATEGORIES = ("Cc", "Cf", "Cs", "Zl", "Zp")
_MAX_KEY_CHARS = 80
_NOT_A_TEXT = (
    "must be a text; in YAML, quote a value that reads as a number, a date, `yes` or `null`"
)

_CHECK_FAMILIES = ("key", "references", "measures")
_CHECK_MODES = ("block", "keep", "warn")
_HEALTH_SIGNALS = ("freshness", "volume", "null_rate", "range", "schema")
_HEALTH_EFFECTS = ("warn", "block", "off")
_COLUMN_SIGNALS = ("null_rate", "range")
_DRIFT_KEYS = ("columns", "reference", "threshold", "every", "by")
_DRIFT_MAX_COLUMNS = 200
_DRIFT_MAX_BY = 2
_DRIFT_THRESHOLDS = (0.05, 2.0)
_DRIFT_EVERY = (3_600, 2_592_000)
_DRIFT_UNITS = {"s": 1, "m": 60, "h": 3_600, "d": 86_400}
_DRIFT_DURATION = re.compile(r"([1-9][0-9]{0,6})([smhd])")
_MAX_GRAIN_CHARS = 300
_KEY_NONE = "none"

EVOLVE_NEEDS_REPLACE = (
    'evolve_schema=True works with write="replace" (the default) only; remove evolve_schema, '
    "or replace the table instead of appending, merging or keeping its history"
)
"""Why `evolve_schema` is refused with an append, a merge or a history write; deploy says the
same (a parity test pins both)."""
HISTORY_NEEDS_DIMENSION = (
    "`write: history` keeps the versions of a dimension's or a feature table's rows; declare "
    "`kind: dimension` or `kind: feature`, with `grain:` and `key:`"
)
"""Why `write="history"` needs `kind="dimension"` or `kind="feature"`; deploy says the same (a
parity test pins both)."""
_TIME_KINDS = ("fact", "feature")
"""The kinds that may declare `time`; the same as deploy's (a parity test pins both)."""
_HISTORY_KINDS = ("dimension", "feature")
"""The kinds that may keep their rows' versions with ``write="history"``; the same as deploy's (a
parity test pins both)."""
_FEATURE_NEEDS_TIME = (
    'a feature table needs its time: time="<column>" names the column from which each row\'s '
    'values hold, or write="history" keeps versions whose valid_from and valid_to are the time'
)
_FEATURE_KEY_NONE = (
    'a feature table needs a real key=, the columns that name the entity; key="none" is not allowed'
)
_FEATURE_NEEDS_KEY = (
    "a feature table needs key=, the columns that name the entity each value is about "
    '(such as key="customer_id")'
)
_TIME_NEEDS_KIND = (
    'time= is for kind="feature" or kind="fact"; declare one of them, or remove time='
)
_TIME_WITH_HISTORY = (
    'time= is not needed with write="history": the versions\' valid_from and valid_to are the '
    "time; remove time="
)
_TIME_IN_KEY = (
    "time= column {time!r} is also in key=; key= names the entity alone, so remove it from key="
)
_FEATURE_NO_MERGE = (
    'write="merge" would overwrite a feature table\'s earlier values; use write="append" with '
    'watermark="{time}", or write="replace"'
)

_UNSAFE_CATEGORIES = ("Cc", "Cf", "Cs", "Zl", "Zp")
_BIDI_CONTROLS = frozenset("\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e") | frozenset(
    chr(code) for code in range(0x2066, 0x206A)
)
_IDENTIFIER_MESSAGE = (
    "must not contain a control, format or surrogate character or a line separator"
)

_PARENTHESES = "write @asset(...) with parentheses"
_OUTPUTS = ("table", "artifact", "model")
"""What an asset may produce; deploy accepts the same."""
_NO_OUTPUT_DIR = (
    'lakana.output_dir() is available only while an asset declared with output="artifact" '
    "runs as a task"
)
_output_dir: Path | None = None


def output_dir() -> Path:
    """Return the directory an artifact asset writes its files into.

    The function writes a file or a tree here and returns its path: a file
    inside this directory, or the directory itself (or a subdirectory).

    The directory is available from the import of the asset's module until the
    upload has ended, so a call at module level works too; it is meant for the
    asset function.

    Returns
    -------
    pathlib.Path
        An empty, private directory of this task attempt.

    Raises
    ------
    RuntimeError
        Outside a task, and in a task whose asset produces a table.
    """
    if _output_dir is None:
        raise RuntimeError(_NO_OUTPUT_DIR)
    return _output_dir


def _set_output_dir(path: Path | None) -> None:
    """Set what `output_dir` returns; called by the harness only.

    Parameters
    ----------
    path
        The attempt's output directory, or `None` to unset it.
    """
    global _output_dir
    _output_dir = path


_SPINE_TEXT = 'spine= must name a table or view, such as "gold.churn_spine"'
_FEATURES_TEXT = (
    'features= must be a list of feature tables or "table.column" names, such as '
    '["gold.customer_features"]'
)
_TRAINING_TIME_EMPTY = (
    "time= must not be empty; name the spine's column that holds each row's time, or leave time= "
    "out to use the time the spine's asset declares"
)


@dataclass(frozen=True)
class TrainingSet:
    """A training set, as `training_set` returns it: an input of an asset.

    Parameters
    ----------
    spine
        The dotted name of the table or view with one row per example.
    features
        Feature tables (``ns.table``) and feature columns (``ns.table.column``), in the order
        given.
    time
        The spine's column that holds each row's time; `None` for the time the spine's asset
        declares.
    """

    spine: str
    features: tuple[str, ...]
    time: str | None = None


def _dotted(name: object) -> bool:
    """Say whether a name is a dotted name of two or more parts that deploy accepts.

    Parameters
    ----------
    name
        The name as given.

    Returns
    -------
    bool
        True for a string of two or more parts, none of them blank, none holding ``/``, a NUL
        byte or the unit separator, and no character deploy refuses in a name.
    """
    if not isinstance(name, str) or _unsafe(name):
        return False
    parts = name.split(".")
    return len(parts) >= 2 and all(_component_ok(part) for part in parts)


def training_set(
    *, spine: str, features: list[str] | tuple[str, ...], time: str | None = None
) -> TrainingSet:
    """Declare a training set: an input of an asset joined point in time.

    Each row of the spine is joined to the feature tables' values as they were at that row's
    time, so no row sees a value from after it. A feature table is matched by name: the spine
    has a column of the same name for each of its key columns.

    Write it as the value of an input of `asset`, with literals only, since deploy reads it
    without running the file. With
    ``inputs={"train": lakana.training_set(spine="gold.spine", features=["gold.revenue"])}``
    the function's parameter ``train`` receives the joined rows as one ``polars.DataFrame``.

    Parameters
    ----------
    spine
        The table or view with one row per example, such as ``gold.churn_spine``: its entity key
        columns, its time and the label.
    features
        A list or tuple of feature tables (``kind="feature"``), such as
        ``gold.customer_features``, which give every column but their key and time, and of
        single feature columns as ``ns.table.column``. At most 100 names, from at most 16
        tables.
    time
        The spine's column that holds each row's time; leave it out to use the ``time`` the
        spine's asset declares.

    Returns
    -------
    TrainingSet
        What was given, with `features` as a tuple.

    Raises
    ------
    ValueError
        For a `spine` that is not a dotted name of two or more parts; `features` that is a
        string, empty, or holds anything but dotted names of two or more parts; more than 100
        names or a name listed twice; and a `time` that is not a string, is empty or holds a
        character deploy refuses.
    """
    if not _dotted(spine):
        raise ValueError(_SPINE_TEXT)
    if (
        isinstance(features, str)
        or not isinstance(features, (list, tuple))
        or not features
        or not all(_dotted(name) for name in features)
    ):
        raise ValueError(_FEATURES_TEXT)
    if len(features) > MAX_FEATURE_NAMES:
        raise ValueError(
            f"features= lists {len(features)} names; at most {MAX_FEATURE_NAMES} can be joined "
            "in one training set: name whole feature tables instead of their columns, or combine "
            "features in fewer feature assets"
        )
    seen: set[str] = set()
    for name in features:
        if name in seen:
            raise ValueError(f"features= lists `{name}` twice; list it once")
        seen.add(name)
    if time is not None and not isinstance(time, str):
        raise ValueError(
            'time= must be a string: name the spine\'s time column, as in time="as_of"'
        )
    if time == "":
        raise ValueError(_TRAINING_TIME_EMPTY)
    if time is not None and _unsafe(time):
        raise ValueError(f"time= {_IDENTIFIER_MESSAGE}")
    return TrainingSet(spine=spine, features=tuple(features), time=time)


_SCORING_MODEL = (
    'model= names the parameter of the model input, such as model="model"; {value} is not an '
    "input of this asset"
)
"""Why a scoring set's ``model=`` is refused; deploy says the same (a parity test pins both)."""
_SCORING_TIME_EMPTY = (
    "time= must not be empty; name the spine's column that holds each row's time, or leave time= "
    "out to score every row as of the run's time"
)
_SCORING_DRIFT = (
    "drift= must be True or False: False stops comparing the scoring set with the model's "
    "training data"
)
"""Why a scoring set's ``drift=`` is refused; deploy says the same (a parity test pins both)."""
POINTER_PATTERN = re.compile(r"\A[a-z][a-z0-9_]{0,31}\Z")
"""A pointer's name: a lowercase letter, then up to 31 lowercase letters, digits and underscores;
`lakana.yaml` accepts the same (a parity test pins both)."""
RESERVED_POINTERS = frozenset({"current", "latest"})
"""Names no pointer takes; `lakana.yaml` refuses the same."""
MAX_SHADOWS = 15
"""The most pointers one model input shadows: a model has at most 16 pointers, one acted on."""
SELECTOR_REFUSED = (
    'input {parameter!r}: write a model input as "<model>@<number>" for a version or '
    '"<model>@<pointer>" for a pointer, such as "gold.churn_model@7" or '
    '"gold.churn_model@champion"; {value!r} is neither'
)
"""Why an input name with ``@`` is refused; deploy says the same (a parity test pins both)."""
SELECTOR = re.compile(r"\A(?P<name>[^@]+)@(?P<selector>[^@]+)\Z")
"""An input that names a model's version or pointer: ``<dotted name>@<number or pointer>``."""
VERSION_NUMBER = re.compile(r"\A[1-9][0-9]{0,9}\Z")
"""A version number as a selector writes it: ASCII digits, no sign, no leading zero."""
MAX_PIN_VERSION = 2**31 - 1
"""The largest version number a selector may name."""
POINTER_REFUSED = (
    "{argument}= {value} is not a pointer name: use 1 to 32 lowercase letters, digits and "
    "underscores, starting with a letter, such as champion; current and latest are not allowed"
)
"""Why ``act=`` or a pointer of ``shadow=`` is refused; deploy says the same."""
MODEL_INPUT_NAME = (
    'model_input() takes the model\'s dotted name without "@", such as "gold.churn_model"; '
    "choose a pointer with act= or a version with version="
)
ACT_AND_VERSION = (
    "model_input() takes act= or version=, not both: act= names a pointer, version= one version"
)
VERSION_REFUSED = "version= must be a whole number from 1 to 2147483647, got {value}"
SHADOW_SHAPE = 'shadow= must be a list of pointer names, such as ["challenger"]'
SHADOW_NEEDS_ACT = (
    'shadow= needs act=: name the pointer whose rows are acted on, such as act="champion"'
)
POINTER_TWICE = "pointer {name} is named twice; act= and shadow= name each pointer once"
TOO_MANY_SHADOWS = (
    "shadow= names {count} pointers; a model has at most 16 pointers, so at most 15 are shadowed"
)
PREDICTION_NAME = "{argument}= must be a column name or None, got {value}"
PREDICTION_SAME = "prediction_columns() names two columns {name}; give each its own name"
PREDICTION_NONE = "prediction_columns() leaves every column out; remove predictions= instead"
PREDICTION_MODEL = (
    'model= names the parameter of the model input, such as model="model"; {value} is not a '
    "parameter name"
)
PREDICTIONS_SHAPE = "predictions= takes lakana.prediction_columns(...)"
PREDICTIONS_NOT_AN_INPUT = (
    "predictions: model= names {value}, which is not an input of this asset; name the model "
    "input the rows come from"
)
PREDICTIONS_WHICH = (
    "predictions: this asset reads {count} models; name the one its rows come from with "
    "lakana.prediction_columns(model=...)"
)
SHADOW_NEEDS_COLUMNS = (
    "input {parameter!r} shadows {pointers}, so its rows need the columns that tell the "
    "pointers apart: add predictions=lakana.prediction_columns() and keep its version, pointer "
    "and act columns"
)
"""Why a shadowing asset without the identifying columns is refused; deploy says the same."""
SHADOW_NOT_PREDICTED = (
    "input {parameter!r} shadows a pointer, but the rows come from input {model!r}; shadow "
    "only the model input predictions= names"
)
MAX_SPLIT_COLUMNS = 4
"""The most key columns an A/B split reads; deploy checks the same."""
DEFAULT_TEST_COLUMN = "ab_test"
"""The column of the A/B test's name an asset with ``split=`` gets unless it renames it."""
DEFAULT_GROUP_COLUMN = "ab_group"
"""The column of the entity's arm an asset with ``split=`` gets unless it renames it."""
SPLIT_SHAPE = 'split= must be a list of key column names, such as ["customer_id"]'
SPLIT_NEEDS_ACT = (
    "split= needs act=: name the pointer the entities outside the A/B test are acted on with, "
    'such as act="champion"'
)
"""Why ``split=`` without ``act=`` is refused (ab_split_needs_act); deploy says the same."""
TOO_MANY_SPLIT = "split= names {count} columns; an A/B split reads at most 4"
SPLIT_COLUMN = "split= must name columns, got {value}"
SPLIT_TWICE = "split= names column {name} twice; name each key column once"
SPLIT_NEEDS_COLUMNS = (
    "input {parameter!r} splits by {columns}, so its rows need the columns that say which "
    "version scored them and whether to act on them: add predictions=lakana.prediction_columns() "
    "and keep its version, pointer, act and scored_at columns"
)
"""Why a splitting asset without Lakana's columns is refused (ab_split_needs_columns); deploy
says the same."""
SPLIT_NOT_PREDICTED = (
    "input {parameter!r} splits by key, but the rows come from input {model!r}; split only the "
    "model input predictions= names"
)
SPLIT_IS_LAKANAS = (
    "split= names column {name}, which Lakana adds to the rows; split by the entity's own key "
    "column, or rename Lakana's with lakana.prediction_columns({role}=...)"
)


@dataclass(frozen=True)
class ScoringSet:
    """A scoring set, as `scoring_set` returns it: the rows a model scores, with its features.

    Parameters
    ----------
    spine
        The dotted name of the table or view with one row to score per row.
    model
        The parameter of the asset's model input, whose features the rows are joined with.
    time
        The spine's column that holds each row's time; `None` scores every row as of the run's
        time.
    drift
        Whether each run compares the scoring set's features with the model version's training
        data (feature drift).
    """

    spine: str
    model: str
    time: str | None = None
    drift: bool = True


def scoring_set(
    *, spine: str, model: str, time: str | None = None, drift: bool = True
) -> ScoringSet:
    """Declare a scoring set: the rows a model input scores, joined with exactly its features.

    The function's parameter receives the spine's rows joined point in time to the feature
    columns the loaded model was trained on, in the model's feature order: the same join its
    training set used. Lakana reads the features from the model version the task loads, so a
    model trained again on other columns is scored with those.

    Write it as the value of an input of `asset`, with literals only, next to the model input it
    names: ``inputs={"model": "gold.churn_model", "rows": lakana.scoring_set(spine=
    "gold.customers", model="model")}``. It may be wrapped in `batched`.

    Parameters
    ----------
    spine
        The table or view with one row to score per row, such as ``gold.customers``: it has the
        entity key columns of the model's feature tables.
    model
        The parameter of the model input, such as ``"model"``.
    time
        The spine's column that holds each row's time; leave it out to score every row as of the
        run's time (when it was scheduled, else when it started).
    drift
        Whether each run compares the scoring set's features with the training data of the
        model version that scores them, and alerts when a feature drifted (feature drift).
        `False` switches it off for this scoring set.

    Returns
    -------
    ScoringSet
        What was given.

    Raises
    ------
    ValueError
        For a `spine` that is not a dotted name of two or more parts, a `model` that is not a
        parameter name, a `time` that is not a string, is empty or holds a character deploy
        refuses, and a `drift` that is not `True` or `False`.
    """
    if not _dotted(spine):
        raise ValueError(_SPINE_TEXT)
    if not isinstance(model, str) or not model.isidentifier():
        raise ValueError(_SCORING_MODEL.format(value=_said(model)))
    if time is not None and not isinstance(time, str):
        raise ValueError(
            'time= must be a string: name the spine\'s time column, as in time="as_of"'
        )
    if time == "":
        raise ValueError(_SCORING_TIME_EMPTY)
    if time is not None and _unsafe(time):
        raise ValueError(f"time= {_IDENTIFIER_MESSAGE}")
    if not isinstance(drift, bool):
        raise ValueError(_SCORING_DRIFT)
    return ScoringSet(spine=spine, model=model, time=time, drift=drift)


MAX_OUTCOME_COLUMNS = 32
"""The most value columns one outcome set takes; deploy checks the same."""
MAX_OUTCOME_KEY = 8
"""The most key columns one outcome set joins on; deploy checks the same."""
MAX_OUTCOME_SECONDS = 3660 * 86_400
"""The longest outcome window and the longest wait for late outcomes: 3660 days."""
# `lakana_core.projects.outcome_sets` has the same texts and checks: the SDK may not import core,
# and `test_discovery_harness_parity` runs both sides.
# jscpd:ignore-start
OUTCOME_NAME = re.compile(r"\A[A-Za-z][A-Za-z0-9_]{0,31}\Z")
"""An outcome's name: a letter, then up to 31 letters, digits and underscores."""
OUTCOME_DURATION = re.compile(r"\A([0-9]{1,7})([smhd])\Z")
"""A duration as `outcome_set` takes it: a whole number and a unit (``s``, ``m``, ``h``, ``d``)."""
OUTCOME_UNITS = {"s": 1, "m": 60, "h": 3_600, "d": 86_400}
"""Each unit of a duration, in seconds."""
OUTCOME_SPINE = 'spine= must name a table or view, such as "gold.churn_scores"'
OUTCOME_TABLE = 'outcome= must name a table or view, such as "gold.fact_churn_outcome"'
OUTCOME_MODE = (
    'outcome_set() takes within= or at=, exactly one: within="30d" takes the first outcome in a '
    'window after each row\'s time, at="<column>" the outcome at the time a spine column names'
)
OUTCOME_WITHIN = 'within= must be a duration from 1s to 3660d, such as "30d" or "12h", not {value}'
OUTCOME_SETTLE = 'settle= must be a duration from 0d to 3660d, such as "1d" or "0d", not {value}'
OUTCOME_AT = (
    "at= must name the spine's column that holds each row's target time, such as at=\"target_date\""
)
OUTCOME_TIME = (
    "time= must name the spine's column that holds each row's time, such as time=\"scored_at\", "
    "or be left out to use the spine's scored_at column or its declared time"
)
OUTCOME_TIME_WITH_AT = (
    "time= is for within=: at= takes the outcome at the time its spine column names, so remove "
    "time="
)
OUTCOME_COLUMNS = (
    'columns= must be a list of the outcome table\'s column names, such as ["churned"]'
)
OUTCOME_KEY = (
    'key= must be a list of the entity key columns both tables have, such as ["customer_id"], '
    "or be left out to use the spine's split or declared key"
)
OUTCOME_TOO_MANY = "{argument}= names {count} columns; an outcome set takes at most {most}"
OUTCOME_TWICE = "{argument}= names column {name} twice; name each column once"
OUTCOME_NAME_TEXT = (
    "name= must be 1 to 32 letters, digits and underscores, starting with a letter, such as "
    'name="outcome"'
)
OUTCOME_CLASH = (
    "outcome_set() adds the column {column}, which is {other} (names are compared ignoring "
    "case); choose another name=, or take one column fewer"
)
"""Why an outcome set whose added columns clash is refused (outcome_column_clash)."""


def outcome_duration(value: object, *, low: int) -> int | None:
    """Read a duration of `outcome_set` into seconds.

    Parameters
    ----------
    value
        The value given.
    low
        The fewest seconds allowed.

    Returns
    -------
    int or None
        Its seconds; `None` for anything but a string such as ``"30d"`` from `low` seconds to
        3660 days.
    """
    found = OUTCOME_DURATION.fullmatch(value) if isinstance(value, str) else None
    if found is None:
        return None
    seconds = int(found.group(1)) * OUTCOME_UNITS[found.group(2)]
    return seconds if low <= seconds <= MAX_OUTCOME_SECONDS else None


def _outcome_columns(argument: str, value: object, most: int, shape: str) -> str | None:
    """Judge a list of column names given to `outcome_set`.

    Parameters
    ----------
    argument
        ``columns`` or ``key``.
    value
        The value given.
    most
        The most names allowed.
    shape
        The refusal of a value that is not a list of non-empty strings.

    Returns
    -------
    str or None
        The first refusal, or `None`.
    """
    if not isinstance(value, (list, tuple)) or not all(
        isinstance(column, str) and column for column in value
    ):
        return shape
    if len(value) > most:
        return OUTCOME_TOO_MANY.format(argument=argument, count=len(value), most=most)
    seen: set[str] = set()
    for column in value:
        if _unsafe(column):
            return f"{argument}= {_IDENTIFIER_MESSAGE}"
        if column.casefold() in seen:
            return OUTCOME_TWICE.format(argument=argument, name=_said(column))
        seen.add(column.casefold())
    return None


def _outcome_clash(
    name: str, columns: Sequence[str], spine: Sequence[tuple[str, str]]
) -> str | None:
    """Refuse an added column whose name another column of the result already has.

    Parameters
    ----------
    name
        The outcome's name.
    columns
        Its value columns.
    spine
        The spine columns given by name, as ``(argument, column)``: each of ``key``, ``time``
        and ``at``.

    Returns
    -------
    str or None
        `OUTCOME_CLASH`, or `None`.
    """
    taken: dict[str, str] = {}
    for argument, column in spine:
        taken.setdefault(column.casefold(), f"the spine's {argument}= column {_said(column)}")
    for column in (f"{name}_at", *(f"{name}_{c}" for c in columns), f"{name}_state"):
        other = taken.get(column.casefold())
        if other is not None:
            return OUTCOME_CLASH.format(column=_said(column), other=other)
        taken[column.casefold()] = f"another column it adds, {_said(column)}"
    return None


def outcome_set_problem(
    *,
    spine: object,
    outcome: object,
    within: object = None,
    at: object = None,
    columns: object = (),
    name: object = "outcome",
    settle: object = "1d",
    key: object = None,
    time: object = None,
) -> str | None:
    """Apply the checks of `outcome_set`, in its order and with its words.

    Parameters
    ----------
    spine, outcome, within, at, columns, name, settle, key, time
        `outcome_set`'s arguments, as given.

    Returns
    -------
    str or None
        The first refusal, or `None`.
    """
    if not _dotted(spine):
        return OUTCOME_SPINE
    if not _dotted(outcome):
        return OUTCOME_TABLE
    if (within is None) == (at is None):
        return OUTCOME_MODE
    if within is not None and outcome_duration(within, low=1) is None:
        return OUTCOME_WITHIN.format(value=_said(within))
    if at is not None and (not isinstance(at, str) or not at):
        return OUTCOME_AT
    if at is not None and _unsafe(cast("str", at)):
        return f"at= {_IDENTIFIER_MESSAGE}"
    if at is not None and time is not None:
        return OUTCOME_TIME_WITH_AT
    if outcome_duration(settle, low=0) is None:
        return OUTCOME_SETTLE.format(value=_said(settle))
    problem = _outcome_columns("columns", columns, MAX_OUTCOME_COLUMNS, OUTCOME_COLUMNS)
    if problem is not None:
        return problem
    if not isinstance(name, str) or OUTCOME_NAME.fullmatch(name) is None:
        return OUTCOME_NAME_TEXT
    if key is not None:
        problem = _outcome_columns("key", key, MAX_OUTCOME_KEY, OUTCOME_KEY)
        if problem is not None or not key:
            return problem or OUTCOME_KEY
    if time is not None and (not isinstance(time, str) or not time or _unsafe(time)):
        return OUTCOME_TIME
    given = [("key", column) for column in cast("Sequence[str]", key or ())]
    given += [(argument, value) for argument, value in (("time", time), ("at", at)) if value]
    return _outcome_clash(name, cast("Sequence[str]", columns), given)


# jscpd:ignore-end


@dataclass(frozen=True, kw_only=True)
class OutcomeSet:
    """An outcome set, as `outcome_set` returns it: rows of a table with the outcome joined.

    Parameters
    ----------
    spine
        The dotted name of the table or view whose rows get an outcome, such as a prediction
        table.
    outcome
        The dotted name of the table that holds the outcomes, with the entity key and a declared
        ``time``.
    name
        The prefix of the columns the outcome adds.
    within
        The window after each spine row's time in which the first outcome counts, such as
        ``"30d"``; `None` in `at` mode.
    at
        The spine's column whose time an outcome row must have; `None` in `within` mode.
    settle
        How long after a window's end (or the target time) an outcome may still arrive.
    columns
        The outcome table's columns taken, in order.
    key
        The entity key columns both tables have; `None` for the spine's split or declared key.
    time
        The spine's time column; `None` for its ``scored_at`` column or its declared time.
    """

    spine: str
    outcome: str
    name: str = "outcome"
    within: str | None = None
    at: str | None = None
    settle: str = "1d"
    columns: tuple[str, ...] = ()
    key: tuple[str, ...] | None = None
    time: str | None = None


def outcome_set(
    *,
    spine: str,
    outcome: str,
    within: str | None = None,
    at: str | None = None,
    columns: Sequence[str] = (),
    name: str = "outcome",
    settle: str = "1d",
    key: Sequence[str] | None = None,
    time: str | None = None,
) -> OutcomeSet:
    """Declare an outcome set: every row of a time-stamped table, with the outcome that followed.

    Outcomes arrive later through ordinary ingestion, as a table with the entity key and the
    time each outcome happened (its asset declares ``time``). An outcome set joins them to any
    table with a key and a time, such as a prediction table: ``within="30d"`` takes the first
    outcome in the 30 days after each row's time, and ``at="target_date"`` takes the outcome
    whose time equals a spine column, such as the day a forecast row is for. The function's
    parameter receives every spine row plus the added columns, each named after `name`
    (``"outcome"`` by default): ``outcome_at`` (the outcome's time, null for none),
    ``outcome_reason`` for a column ``reason`` in `columns`, and ``outcome_state``:

    - ``open`` while the window (or the target time) plus `settle` has not passed at the run's
      time: an outcome may still come, so "nothing yet" is not "no";
    - ``known`` once it has: in ``within`` mode a null ``outcome_at`` then means it did not
      happen;
    - ``missing`` for a row without a time, and in ``at`` mode for a known row with no outcome
      row at its target time.

    More states may be added; treat a value you do not know like ``open``.

    Write it as the value of an input of `asset`, with literals only, since deploy reads it
    without running the file:
    ``inputs={"rows": lakana.outcome_set(spine="gold.churn_scores",
    outcome="gold.fact_churn_outcome", within="30d", columns=["churned"])}``. It may be wrapped
    in `batched`.

    Parameters
    ----------
    spine
        The table or view whose rows get an outcome. For a table with Lakana's prediction
        columns, `key` defaults to the columns its model input splits by and `time` to its
        ``scored_at`` column.
    outcome
        The table with the outcomes: it has the key columns and declares its ``time``.
    within
        A duration such as ``"30d"`` or ``"12h"`` (``s``, ``m``, ``h``, ``d``), up to
        ``"3660d"``: the first outcome after each row's time and at most this much later counts.
    at
        The spine's column with each row's target time; the outcome row with exactly that time
        counts. Give `within` or `at`, not both.
    columns
        The outcome table's columns to take, each added after `name` (``outcome_reason`` for
        ``reason``); at most 32.
    name
        The prefix of the added columns: 1 to 32 letters, digits and underscores.
    settle
        How long after the window's end an outcome may still arrive late, from ``"0d"`` to
        ``"3660d"``; until then the row is ``open``. Set ``"0d"`` when outcomes land at once.
    key
        The entity key columns both tables have, such as ``["customer_id"]``; leave it out to
        use the spine's split columns, else its declared key.
    time
        The spine's column with each row's time, for `within`; leave it out to use the spine's
        ``scored_at`` column, else its declared time.

    Returns
    -------
    OutcomeSet
        What was given, with `columns` and `key` as tuples.

    Raises
    ------
    ValueError
        For a `spine` or an `outcome` that is not a dotted name of two or more parts, both or
        neither of `within` and `at`, a duration out of range, a column name that is empty,
        repeated or holds a character deploy refuses, too many columns, a `name` that is not
        1 to 32 letters, digits and underscores, `time` together with `at`, and an added column
        whose name another column of the result already has.
    """
    problem = outcome_set_problem(
        spine=spine,
        outcome=outcome,
        within=within,
        at=at,
        columns=columns,
        name=name,
        settle=settle,
        key=key,
        time=time,
    )
    if problem is not None:
        raise ValueError(problem)
    return OutcomeSet(
        spine=spine,
        outcome=outcome,
        name=name,
        within=within,
        at=at,
        settle=settle,
        columns=tuple(columns),
        key=None if key is None else tuple(key),
        time=time,
    )


def _pointer_problem(argument: str, value: object) -> str | None:
    """Judge one pointer name given to `model_input`.

    Parameters
    ----------
    argument
        ``act`` or ``shadow``, for the message.
    value
        The value given.

    Returns
    -------
    str or None
        `POINTER_REFUSED` for anything but a pointer name, else `None`.
    """
    if (
        not isinstance(value, str)
        or POINTER_PATTERN.match(value) is None
        or value in RESERVED_POINTERS
    ):
        return POINTER_REFUSED.format(argument=argument, value=_said(value))
    return None


@dataclass(frozen=True, kw_only=True)
class ModelSelection:
    """A model input, as `model_input` returns it: which versions of a model the asset reads.

    Parameters
    ----------
    name
        The model's dotted name.
    act
        The pointer whose version scores the rows to act on, such as ``"champion"``; `None`
        with no `version` reads the latest version.
    version
        One fixed version; `None` when the input reads a pointer or the latest version.
    shadow
        The pointers also scored, in order: their rows are written beside the acted-on ones and
        marked not to act on.
    split
        The key columns whose values put each entity in an arm of the model's A/B test; empty
        when the asset takes part in no test.
    """

    name: str
    act: str | None = None
    version: int | None = None
    shadow: tuple[str, ...] = ()
    split: tuple[str, ...] = ()


def model_input(
    name: str,
    *,
    act: str | None = None,
    version: int | None = None,
    shadow: Sequence[str] = (),
    split: Sequence[str] = (),
) -> ModelSelection:
    """Declare a model input: the version a scoring asset acts on, and those it shadow-scores.

    The function's parameter receives a loaded `lakana.Model`, and the function is written for
    one model: with `shadow`, Lakana calls it once per pointer, the acted-on one first, each
    time with that pointer's version and the scoring sets joined to that version's features,
    and writes the rows of every call to the asset's one table. The columns of
    `prediction_columns`, which an asset that shadows must keep, tell the rows apart.

    ``"gold.churn_model@champion"`` is short for ``model_input("gold.churn_model",
    act="champion")``, and ``"gold.churn_model@7"`` for ``model_input("gold.churn_model",
    version=7)``. A plain ``"gold.churn_model"`` reads the latest version.

    Write it as the value of an input of `asset`, with literals only.

    Parameters
    ----------
    name
        The model's dotted name, such as ``"gold.churn_model"``, without ``@``.
    act
        The pointer to score with and act on, such as ``"champion"``, set under
        ``environments.<env>.models.pointers`` in the `lakana.yaml` of the repository that trains
        the model. A run fails before it starts when the pointer is not set.
    version
        One fixed version instead, which must exist in the environment the asset is deployed to.
    shadow
        Other pointers scored in the same run, such as ``["challenger"]``; needs `act`. Their
        rows are marked not to act on. A shadow pointer the environment does not set is skipped,
        with a line in the task's log.
    split
        The key columns of the rows the function returns, such as ``["customer_id"]``, by which
        the asset takes part in the model's A/B test (``environments.<env>.models.ab_tests`` in
        the `lakana.yaml` that sets the pointers); needs `act`. Each entity gets an arm from a
        salted hash of these columns' values, the arm's pointer scores it as well, and only the
        rows of its arm are acted on. Without it, a test that stands changes nothing for the
        asset. At most 4 columns, of integers, strings, dates or UUIDs.

    Returns
    -------
    ModelSelection
        What was given.

    Raises
    ------
    ValueError
        For a `name` that is not a dotted name of two or more parts or holds ``@``, both `act`
        and `version`, an `act` or a `shadow` pointer that is not a pointer name (1 to 32
        lowercase letters, digits and underscores, starting with a letter; not ``current`` or
        ``latest``), a `version` that is not a whole number from 1 to 2147483647, a `shadow`
        that is not a list of pointer names, is given without `act` or holds more than 15, a
        pointer named twice, and a `split` that is not a list of 1 to 4 distinct column names
        or is given without `act`.
    """
    problem = model_input_problem(name, act, version, shadow, split)
    if problem is not None:
        raise ValueError(problem)
    return ModelSelection(
        name=name, act=act, version=version, shadow=tuple(shadow), split=tuple(split)
    )


def model_input_problem(
    name: object, act: object, version: object, shadow: object, split: object = ()
) -> str | None:
    """Apply the checks of `model_input`, in its order and with its words.

    Parameters
    ----------
    name
        The model's name, as given.
    act
        ``act=``, as given.
    version
        ``version=``, as given.
    shadow
        ``shadow=``, as given.
    split
        ``split=``, as given.

    Returns
    -------
    str or None
        The first refusal, or `None`.
    """
    if not _dotted(name) or "@" in cast("str", name):
        return MODEL_INPUT_NAME
    if act is not None and version is not None:
        return ACT_AND_VERSION
    if act is not None:
        problem = _pointer_problem("act", act)
        if problem is not None:
            return problem
    if version is not None and (
        isinstance(version, bool)
        or not isinstance(version, int)
        or not 1 <= version <= MAX_PIN_VERSION
    ):
        return VERSION_REFUSED.format(value=_rows_shown(version))
    if not isinstance(shadow, (list, tuple)):
        return SHADOW_SHAPE
    if shadow and act is None:
        return SHADOW_NEEDS_ACT
    if len(shadow) > MAX_SHADOWS:
        return TOO_MANY_SHADOWS.format(count=len(shadow))
    seen = {act}
    for pointer in shadow:
        problem = _pointer_problem("shadow", pointer)
        if problem is not None:
            return problem
        if pointer in seen:
            return POINTER_TWICE.format(name=_said(pointer))
        seen.add(pointer)
    return _split_problem(act, split)


def _split_problem(act: object, split: object) -> str | None:
    """Apply the checks of ``split=``, after those of the pointers.

    Parameters
    ----------
    act
        ``act=``, as given.
    split
        ``split=``, as given.

    Returns
    -------
    str or None
        The first refusal, or `None`.
    """
    if not isinstance(split, (list, tuple)):
        return SPLIT_SHAPE
    if not split:
        return None
    if act is None:
        return SPLIT_NEEDS_ACT
    if len(split) > MAX_SPLIT_COLUMNS:
        return TOO_MANY_SPLIT.format(count=len(split))
    seen: set[str] = set()
    for column in split:
        if not isinstance(column, str) or not column:
            return SPLIT_COLUMN.format(value=_said(column))
        if _unsafe(column):
            return f"split= {_IDENTIFIER_MESSAGE}"
        if column in seen:
            return SPLIT_TWICE.format(name=_said(column))
        seen.add(column)
    return None


def selected(value: str) -> ModelSelection:
    """Read an input name as the model input it selects.

    Parameters
    ----------
    value
        The input's dotted name, perhaps ending in ``@<number>`` or ``@<pointer>``.

    Returns
    -------
    ModelSelection
        The name with `version` (``@7``) or `act` (``@champion``) set; neither for a name
        without ``@``, which reads a table, an artifact, or a model's latest version.

    Raises
    ------
    ValueError
        With the value (`SELECTOR_REFUSED` is the caller's) for an ``@`` followed by neither a
        version number from 1 to 2147483647 nor a pointer name, or after a name that is not
        dotted.
    """
    if "@" not in value:
        return ModelSelection(name=value)
    match = SELECTOR.match(value)
    if match is None or not _dotted(match["name"]):
        raise ValueError(value)
    name, chosen = match["name"], match["selector"]
    if VERSION_NUMBER.match(chosen) and int(chosen) <= MAX_PIN_VERSION:
        return ModelSelection(name=name, version=int(chosen))
    if _pointer_problem("act", chosen) is None:
        return ModelSelection(name=name, act=chosen)
    raise ValueError(value)


@dataclass(frozen=True, kw_only=True)
class PredictionColumns:
    """The columns Lakana adds to a scoring asset's rows, as `prediction_columns` returns them.

    Parameters
    ----------
    version
        The column of the model version that scored the row; `None` leaves it out.
    pointer
        The column of the pointer the version was read by; `None` leaves it out.
    act
        The column that says whether the row is to be acted on; `None` leaves it out.
    scored_at
        The column of the run's time; `None` leaves it out.
    test
        The column of the A/B test's name; `None` adds it only to an asset with ``split=``, as
        ``ab_test``.
    group
        The column of the entity's arm; `None` adds it only to an asset with ``split=``, as
        ``ab_group``.
    model
        The parameter of the model input the rows come from; `None` when the asset reads one
        model.
    """

    version: str | None = "model_version"
    pointer: str | None = "model_pointer"
    act: str | None = "act"
    scored_at: str | None = "scored_at"
    test: str | None = None
    group: str | None = None
    model: str | None = None

    def names(self, *, split: bool = False) -> dict[str, str]:
        """Name the columns Lakana adds.

        Parameters
        ----------
        split
            Whether the model input the rows come from has ``split=``: then ``test`` and
            ``group`` are added under their default names when not renamed.

        Returns
        -------
        dict
            ``version``, ``pointer``, ``act``, ``scored_at``, ``test`` and ``group`` to its
            column, for each added.
        """
        given = {
            "version": self.version,
            "pointer": self.pointer,
            "act": self.act,
            "scored_at": self.scored_at,
            "test": self.test or (DEFAULT_TEST_COLUMN if split else None),
            "group": self.group or (DEFAULT_GROUP_COLUMN if split else None),
        }
        return {role: column for role, column in given.items() if column is not None}


def prediction_columns(
    *,
    version: str | None = "model_version",
    pointer: str | None = "model_pointer",
    act: str | None = "act",
    scored_at: str | None = "scored_at",
    test: str | None = None,
    group: str | None = None,
    model: str | None = None,
) -> PredictionColumns:
    """Ask Lakana to add, to every row a scoring asset writes, which model version scored it.

    Write it as ``predictions=lakana.prediction_columns()`` in `asset`. Lakana adds only these
    columns to the frame the function returns and assumes nothing else about it: several rows
    per entity (a forecast's horizons) and several prediction columns (its quantiles) are kept
    as they are. A frame that already has a column of one of these names is refused when the
    task checks the result. Rename a column with its argument, or leave it out with `None`.

    Parameters
    ----------
    version
        The column of the model version that scored the row (32-bit integer).
    pointer
        The column of the pointer the version was read by (string); null for a fixed version or
        the latest version.
    act
        The column that marks the rows to act on (boolean): true for the acted-on pointer's
        rows, false for a shadow's. Downstream reads the rows where it is true.
    scored_at
        The column of the run's time (timestamp, UTC): when it was scheduled, else when it
        started.
    test
        The column of the A/B test's name (string), null on a run while no test stands. Added
        only when given or when the model input has ``split=`` (then as ``ab_test``), so an
        asset that takes part in no test gains no column.
    group
        The column of the entity's arm (string): the pointer whose rows are acted on for it,
        such as ``champion`` or ``challenger``, null on a run while no test stands. Added as
        `test` is, as ``ab_group``.
    model
        The parameter of the model input the rows come from; only needed when the asset reads
        two or more models.

    Returns
    -------
    PredictionColumns
        What was given.

    Raises
    ------
    ValueError
        For a column name that is not a string, is empty or holds a control, format or surrogate
        character or a line separator; for two columns with one name; when every column is left
        out; and for a `model` that is not a parameter name.
    """
    problem = prediction_columns_problem(
        {
            "version": version,
            "pointer": pointer,
            "act": act,
            "scored_at": scored_at,
            "test": test,
            "group": group,
        },
        model,
    )
    if problem is not None:
        raise ValueError(problem)
    return PredictionColumns(
        version=version,
        pointer=pointer,
        act=act,
        scored_at=scored_at,
        test=test,
        group=group,
        model=model,
    )


def prediction_columns_problem(columns: Mapping[str, object], model: object) -> str | None:
    """Apply the checks of `prediction_columns`, in its order and with its words.

    Parameters
    ----------
    columns
        ``version``, ``pointer``, ``act``, ``scored_at``, ``test`` and ``group`` to the name
        given, in that order.
    model
        ``model=``, as given.

    Returns
    -------
    str or None
        The first refusal, or `None`.
    """
    seen: set[str] = set()
    for argument, name in columns.items():
        if name is None:
            continue
        if not isinstance(name, str) or not name:
            return PREDICTION_NAME.format(argument=argument, value=_said(name))
        if _unsafe(name):
            return f"{argument}= {_IDENTIFIER_MESSAGE}"
        if name in seen:
            return PREDICTION_SAME.format(name=_said(name))
        seen.add(name)
    if not seen:
        return PREDICTION_NONE
    if model is not None and (not isinstance(model, str) or not model.isidentifier()):
        return PREDICTION_MODEL.format(value=_said(model))
    return None


def _said(value: object) -> str:
    """Show a refused value in a message, as deploy does.

    Parameters
    ----------
    value
        The value given.

    Returns
    -------
    str
        A text in quotes, ASCII-escaped and cut to 60 characters; the type's name otherwise.
    """
    return ascii(value[:60]) if isinstance(value, str) else type(value).__name__


def model_inputs(inputs: Mapping[str, object]) -> dict[str, ModelSelection]:
    """Find the inputs that name a model's version or pointer in code.

    Parameters
    ----------
    inputs
        The decorator's `inputs`, checked.

    Returns
    -------
    dict
        Parameter → its model input: every `ModelSelection`, and every name with ``@``.
    """
    found: dict[str, ModelSelection] = {}
    for parameter, value in inputs.items():
        if isinstance(value, ModelSelection):
            found[parameter] = value
        elif isinstance(value, str) and "@" in value:
            found[parameter] = selected(value)
    return found


def _check_inputs(inputs: Mapping[str, object] | None) -> None:
    """Refuse a selector that is neither a version nor a pointer, and a stray scoring set.

    Parameters
    ----------
    inputs
        The decorator's `inputs`.

    Raises
    ------
    ValueError
        With `SELECTOR_REFUSED` for an input name with ``@`` not followed by a version number or
        a pointer name, and `_SCORING_MODEL` for a scoring set whose ``model=`` is not another
        input of the asset that names a model.
    """
    given = dict(inputs or {})
    for parameter, value in given.items():
        if isinstance(value, str):
            try:
                selected(value)
            except ValueError:
                raise ValueError(
                    SELECTOR_REFUSED.format(parameter=parameter, value=value)
                ) from None
    for value in given.values():
        source = value.source if isinstance(value, Batched) else value
        if isinstance(source, ScoringSet) and not isinstance(
            given.get(source.model), (str, ModelSelection)
        ):
            raise ValueError(_SCORING_MODEL.format(value=_said(source.model)))


def predictions_problem(
    predictions: PredictionColumns | None, inputs: Mapping[str, object]
) -> str | None:
    """Judge `predictions` against the model inputs the asset names in code.

    A plain name may read a model too, which only the deploy knows; it checks the rest.

    Parameters
    ----------
    predictions
        The decorator's `predictions`.
    inputs
        The decorator's `inputs`, checked.

    Returns
    -------
    str or None
        The first refusal, or `None`: `PREDICTIONS_NOT_AN_INPUT` for a ``model=`` that is no
        input, `PREDICTIONS_WHICH` when ``model=`` is left out with two or more inputs named by
        version or pointer, `SHADOW_NEEDS_COLUMNS` for a shadow without the version, pointer
        and act columns, `SHADOW_NOT_PREDICTED` for a shadow on another input than the one
        `predictions` names, and `split_problem`'s refusals.
    """
    selectors = model_inputs(inputs)
    model = None if predictions is None else predictions.model
    if predictions is not None and model is not None and model not in inputs:
        return PREDICTIONS_NOT_AN_INPUT.format(value=_said(model))
    if predictions is not None and model is None and len(selectors) > 1:
        return PREDICTIONS_WHICH.format(count=len(selectors))
    for parameter, chosen in selectors.items():
        if not chosen.shadow:
            continue
        if predictions is None or None in (
            predictions.version,
            predictions.pointer,
            predictions.act,
        ):
            return SHADOW_NEEDS_COLUMNS.format(
                parameter=parameter, pointers=", ".join(chosen.shadow)
            )
        if model not in (None, parameter):
            return SHADOW_NOT_PREDICTED.format(parameter=parameter, model=model)
    for parameter, chosen in selectors.items():
        problem = split_problem(predictions, parameter, chosen.split)
        if problem is not None:
            return problem
    return None


def split_problem(
    predictions: PredictionColumns | None, parameter: str, split: Sequence[str]
) -> str | None:
    """Judge one model input's ``split=`` against `predictions`.

    Parameters
    ----------
    predictions
        The decorator's `predictions`.
    parameter
        The model input's parameter.
    split
        Its ``split=``, checked.

    Returns
    -------
    str or None
        `SPLIT_NEEDS_COLUMNS` without the version, pointer, act and scored_at columns,
        `SPLIT_NOT_PREDICTED` for a split on another input than the one `predictions` names,
        `SPLIT_IS_LAKANAS` for a key column named like one of Lakana's columns (case folded, as
        DuckDB reads names), else `None`.
    """
    if not split:
        return None
    if predictions is None or None in (
        predictions.version,
        predictions.pointer,
        predictions.act,
        predictions.scored_at,
    ):
        return SPLIT_NEEDS_COLUMNS.format(parameter=parameter, columns=", ".join(split))
    if predictions.model not in (None, parameter):
        return SPLIT_NOT_PREDICTED.format(parameter=parameter, model=predictions.model)
    lakanas = {column.casefold(): role for role, column in predictions.names(split=True).items()}
    for column in split:
        if column.casefold() in lakanas:
            return SPLIT_IS_LAKANAS.format(name=_said(column), role=lakanas[column.casefold()])
    return None


DEFAULT_BATCH_ROWS = 100_000
"""The rows of one batch when `batched` is not given ``rows=``."""

MIN_BATCH_ROWS = 1_000
"""The fewest rows a batch may be asked to hold. The deploy checks the same limits."""

MAX_BATCH_ROWS = 1_000_000
"""The most rows a batch may be asked to hold."""

_BATCHED_SOURCE = (
    'batched() takes a table or view name, such as "gold.customers", lakana.training_set(...), '
    "lakana.scoring_set(...) or lakana.outcome_set(...)"
)
_TWO_BATCHED = (
    "inputs {first!r} and {second!r} are both batched; only one input can arrive in batches, "
    "read the others whole"
)
_YIELDS_WRITE = (
    'a function that yields batches writes with write="replace" or write="append"; '
    'write="{write}" needs every row at once: return one DataFrame instead'
)
_YIELDS_ARTIFACT = (
    "an artifact asset returns one path; it cannot yield. Return the path, or write a table"
)
_YIELDS_MODEL = (
    "a model asset returns one lakana.Model; it cannot yield. Return the model, or write a table"
)
_YIELDS_CONNECTIONS = (
    "an asset that declares connections returns one DataFrame (the files it read are recorded "
    "with it); it cannot yield"
)


@dataclass(frozen=True)
class Batched:
    """An input that arrives in batches, as `batched` returns it.

    Parameters
    ----------
    source
        The dotted name of the table or view, or the `TrainingSet`, `ScoringSet` or
        `OutcomeSet`, read in batches.
    rows
        The most rows of one batch.
    """

    source: str | TrainingSet | ScoringSet | OutcomeSet
    rows: int = DEFAULT_BATCH_ROWS


def _rows_shown(rows: object) -> str:
    """Show a refused ``rows=`` in a message, without failing on a huge number.

    Parameters
    ----------
    rows
        The value given.

    Returns
    -------
    str
        Its `repr`, or "a number too large to show" for an integer Python will not print.
    """
    if isinstance(rows, int) and rows.bit_length() > 64:
        return "a number too large to show"
    return repr(rows)


def batched(
    source: str | TrainingSet | ScoringSet | OutcomeSet, *, rows: int = DEFAULT_BATCH_ROWS
) -> Batched:
    """Declare an input that arrives in batches: for an input larger than the task's memory.

    By default an input arrives whole, as one ``polars.DataFrame``. Wrapped in `batched`, the
    function's parameter is an iterable instead: a ``for`` loop over it gets one DataFrame of
    at most `rows` rows per batch, read from the server only when the loop asks for it, so
    memory holds one batch at a time. It can be read once. Only one input of an asset can be
    batched; the others arrive whole.

    Write it as the value of an input of `asset`, with literals only, since deploy reads it
    without running the file. With
    ``inputs={"rows": lakana.batched("silver.customers", rows=50_000)}`` the body
    ``for frame in rows: yield frame.select("customer_id", score=...)`` scores a table larger
    than memory: a function that yields writes its table in batches, committed as one new
    version of the table.

    Parameters
    ----------
    source
        The table or view, such as ``"gold.customers"``, a `training_set`, a `scoring_set` or an
        `outcome_set`.
    rows
        The most rows of one batch: from 1,000 to 1,000,000, 100,000 by default. A batch of
        wide rows may hold fewer, so that it stays at most 64 MiB.

    Returns
    -------
    Batched
        What was given.

    Raises
    ------
    ValueError
        For a `source` that is neither a dotted name of two or more parts (without ``@``) nor a
        `TrainingSet`, `ScoringSet` or `OutcomeSet`, and for `rows` that is not an integer from
        1,000 to 1,000,000.
    """
    if not (
        isinstance(source, TrainingSet | ScoringSet | OutcomeSet)
        or (_dotted(source) and "@" not in cast("str", source))
    ):
        raise ValueError(_BATCHED_SOURCE)
    if (
        isinstance(rows, bool)
        or not isinstance(rows, int)
        or not MIN_BATCH_ROWS <= rows <= MAX_BATCH_ROWS
    ):
        raise ValueError(
            f"rows= must be from {MIN_BATCH_ROWS} to {MAX_BATCH_ROWS}, not {_rows_shown(rows)}"
        )
    return Batched(source=source, rows=rows)


def _check_batched(inputs: Mapping[str, object] | None) -> None:
    """Refuse more than one batched input.

    Parameters
    ----------
    inputs
        The decorator's `inputs`.

    Raises
    ------
    ValueError
        When two or more inputs are `Batched`; the message names the first two.
    """
    wrapped = [name for name, value in (inputs or {}).items() if isinstance(value, Batched)]
    if len(wrapped) > 1:
        raise ValueError(_TWO_BATCHED.format(first=wrapped[0], second=wrapped[1]))


def _check_yields(spec: AssetSpec) -> None:
    """Refuse a generator function the asset's other arguments do not allow.

    Parameters
    ----------
    spec
        The asset's checked arguments.

    Raises
    ------
    ValueError
        For an artifact or a model asset, a write other than replace or append, and declared
        connections.
    """
    if spec.output == "model":
        raise ValueError(_YIELDS_MODEL)
    if spec.output == "artifact":
        raise ValueError(_YIELDS_ARTIFACT)
    if spec.write not in ("replace", "append"):
        raise ValueError(_YIELDS_WRITE.format(write=spec.write))
    if spec.connections:
        raise ValueError(_YIELDS_CONNECTIONS)


@dataclass(frozen=True)
class AssetSpec:
    """What `@asset` was given, mirroring SQL front-matter.

    Parameters
    ----------
    inputs
        Parameter name → dotted table name (a model's perhaps with ``@<number>`` or
        ``@<pointer>``), a `ModelSelection`, a `TrainingSet`, a `ScoringSet`, an `OutcomeSet`, or
        a `Batched` wrapping one. Every parameter of the function receives that table, the joined
        training set, scoring set or outcome set, as a `polars.DataFrame` (a batched one as an
        iterable of them, one per batch), an artifact as a path, and a model as a loaded
        `lakana.Model`.
    description
        Human description; deploy falls back to the docstring's first paragraph.
    owner
        Owning team or person.
    tags
        Free-form tags.
    materialize
        Always ``table``.
    columns
        Column name → description, or ``{"label": ..., "description": ...}``.
    retries
        Retries after a failed attempt.
    retry_delay
        First retry delay: seconds, or a duration like ``30s``.
    timeout
        Wall-clock limit of one attempt: seconds, or a duration like ``10m``.
    output
        ``table`` (the function returns a `polars.DataFrame`), ``artifact`` or ``model``.
    keep_versions
        For an artifact or a model asset, how many live versions to keep; `None` keeps all.
    decimals
        ``float`` (the default): a SQL ``DECIMAL`` column of an input arrives as
        ``Float64`` (values beyond 2**53, or with more than about 15 significant digits, are
        rounded). ``exact``: it arrives as ``Decimal``, as stored.
    connections
        Names of connections of the environment the asset reads from; checked at deploy.
    write
        ``replace``, ``append``, ``merge`` or ``history``: what a run does to the table.
    key
        The columns that identify a row (for ``merge`` too), or ``"none"`` for a fact or wide
        table whose rows no columns identify.
    watermark
        The column whose largest value the next run starts after, for ``append`` (and
        optionally ``merge``).
    evolve_schema
        Whether a ``replace`` lets the table take the schema the function returns.
    valid_from
        For ``history``: the column whose value is when a row's values took effect; `None` for
        the run's start time.
    close_missing
        For ``history``: close the open version of a key the function no longer returns.
    kind
        ``fact``, ``dimension``, ``wide``, ``staging`` or ``feature``; `None` when not declared.
    grain
        One line saying what one row is; `None` when not declared.
    time
        For a feature table (or a fact): the column from which each row's values hold; `None`
        when not declared.
    references
        Column of this table → the table it refers to (``ns.table`` or ``ns.table.column``), or
        ``{"to": …, "at": …}`` for a table that keeps history.
    checks
        Generated-check family (``key``, ``references``, ``measures``) → what a failure does
        (``block``, ``keep`` or ``warn``).
    measures
        Column → its measure, as given, with ``not_over`` as a list.
    label
        A short name for the table in the project's main language.
    health
        Table health signal → ``warn``, ``block`` or ``off``, or ``signal.column`` → effect for
        one column, as the manifest stores it.
    drift
        The columns whose distribution is profiled after each write, as the manifest stores
        them (``columns``, ``reference``, ``threshold``, ``every``, ``by``); `None` for none.
    predictions
        The columns Lakana adds to a scoring asset's rows (`prediction_columns`); `None` adds
        none.
    """

    inputs: dict[str, str | ModelSelection | TrainingSet | ScoringSet | OutcomeSet | Batched]
    description: str | None
    owner: str | None
    tags: tuple[str, ...]
    materialize: str
    columns: dict[str, str | dict[str, str]] | None
    retries: int | None
    retry_delay: int | str | None
    timeout: int | str | None
    output: str = "table"
    keep_versions: int | None = None
    decimals: str = "float"
    connections: tuple[str, ...] = ()
    write: str = "replace"
    key: tuple[str, ...] | str = ()
    watermark: str | None = None
    evolve_schema: bool = False
    valid_from: str | None = None
    close_missing: bool = False
    kind: str | None = None
    grain: str | None = None
    time: str | None = None
    references: dict[str, str | dict[str, str]] = field(default_factory=dict)
    checks: dict[str, str] = field(default_factory=dict)
    measures: dict[str, dict[str, object]] = field(default_factory=dict)
    label: str | None = None
    health: dict[str, str] = field(default_factory=dict)
    drift: dict[str, object] | None = None
    predictions: PredictionColumns | None = None


def _unsafe(text: str) -> bool:
    """Say whether a column name has a character deploy refuses.

    Parameters
    ----------
    text
        The name.

    Returns
    -------
    bool
        True for a control, format or surrogate character or a line or paragraph separator.
    """
    return any(unicodedata.category(char) in _UNSAFE_CATEGORIES for char in text)


def _check_write(
    write: object,
    key: object,
    watermark: object,
    valid_from: object = None,
    close_missing: object = None,
) -> tuple[str, tuple[str, ...] | str, str | None]:
    """Read the decorator's write model with the rules deploy applies.

    Parameters
    ----------
    write
        ``replace``, ``append``, ``merge`` or ``history``; `None` means ``replace``.
    key
        The key: a list or tuple of strings, one string (a key of one column), or ``"none"``;
        `None` means none.
    watermark
        The watermark column, or `None`.
    valid_from
        The `valid_from` column, or `None`.
    close_missing
        `True`, `False`, or `None` when not given.

    Returns
    -------
    tuple
        `write`, `key` and `watermark`.

    Raises
    ------
    ValueError
        For a value of the wrong type or with a character deploy refuses, a `write` outside
        `WRITE_CHOICES`, an empty key column, a key column listed twice, a key of more than 8
        columns, ``append``
        without a watermark, ``merge`` without a key or with ``key="none"``, and ``replace``
        with a watermark, a `valid_from` or `close_missing` without ``history``, ``history`` with
        a watermark, and a `valid_from` that is a key column.
    """
    mode = "replace" if write is None else write
    if not isinstance(mode, str):
        raise ValueError("write must be a string")
    if mode not in WRITE_CHOICES:
        shown = ascii(mode)[1:-1][:200]
        raise ValueError(f"write must be one of {', '.join(WRITE_CHOICES)}; got '{shown}'")
    key_none = key == _KEY_NONE
    columns = () if key is None or key_none else (key,) if isinstance(key, str) else key
    if not isinstance(columns, (list, tuple)) or not all(
        isinstance(column, str) for column in columns
    ):
        raise ValueError("key must be a list of strings or one string")
    if watermark is not None and not isinstance(watermark, str):
        raise ValueError("watermark must be a string")
    if valid_from is not None and not isinstance(valid_from, str):
        raise ValueError("valid_from must be a string")
    if close_missing is not None and not isinstance(close_missing, bool):
        raise ValueError("close_missing must be True or False")
    if valid_from == "":
        raise ValueError(
            "valid_from must not be empty; name the column that says when the row's values "
            "took effect, or leave `valid_from:` out to use the run's start time"
        )
    if valid_from is not None and _unsafe(valid_from):
        raise ValueError(f"valid_from {_IDENTIFIER_MESSAGE}")
    if any(_unsafe(column) for column in columns):
        raise ValueError(f"a key column {_IDENTIFIER_MESSAGE}")
    if any(not column for column in columns):
        raise ValueError("a key column must not be empty; write the name of a column of the asset")
    if watermark is not None and _unsafe(watermark):
        raise ValueError(f"watermark {_IDENTIFIER_MESSAGE}")
    seen: set[str] = set()
    for column in columns:
        if column in seen:
            raise ValueError(f"key column `{column}` is listed twice")
        seen.add(column)
    if len(columns) > 8:
        raise ValueError(
            f"a key has at most 8 columns, and `key:` lists {len(columns)}; shorten it to the "
            "columns that identify one row"
        )
    if mode == "append" and watermark is None:
        raise ValueError(
            "`write: append` needs `watermark:` — the column whose largest value the next run "
            "starts after"
        )
    if mode == "merge" and key_none:
        raise ValueError(
            "`write: merge` needs key columns; `key: none` says that no columns identify a row, "
            "so there is nothing to merge on"
        )
    if mode == "merge" and not columns:
        raise ValueError("`write: merge` needs `key:` — the columns that identify a row")
    if mode == "replace" and watermark is not None:
        raise ValueError(
            "`write: replace` takes no `watermark:`; to add only new rows use `write: append`"
        )
    if mode == "history" and watermark is not None:
        raise ValueError(
            "`write: history` takes no `watermark:`; its SELECT returns the current state of "
            "every row, and each run compares it with the open versions"
        )
    if mode == "history" and valid_from is not None and valid_from in columns:
        raise ValueError(
            f"`valid_from: {valid_from}` names a key column; name the column that says when "
            "the row's values took effect, or leave `valid_from:` out to use the run's start "
            "time"
        )
    if mode != "history" and valid_from is not None:
        raise ValueError("`valid_from:` works with `write: history` only")
    if mode != "history" and close_missing is not None:
        raise ValueError("`close_missing:` works with `write: history` only")
    return mode, _KEY_NONE if key_none else tuple(columns), watermark


def _health_effect(where: str, value: object) -> str:
    """Read one effect of `health=`.

    Parameters
    ----------
    where
        The signal, or ``signal: column``, for the message.
    value
        The effect.

    Returns
    -------
    str
        ``warn``, ``block`` or ``off``.

    Raises
    ------
    ValueError
        For anything else; ``False`` means ``off`` and ``True`` is not an effect.
    """
    if value is False:
        return "off"
    if value is True:
        raise ValueError(
            f"health: {where} must be warn, block or off; on, yes and true are not effects "
            "(to turn a signal off, write off)"
        )
    if isinstance(value, str) and value in _HEALTH_EFFECTS:
        return value
    raise ValueError(f"health: {where} must be warn, block or off, not {_loc(value)}")


def _check_health(health: object) -> dict[str, str]:
    """Read `health=` into the flat map deploy stores, refusing what deploy would.

    Parameters
    ----------
    health
        ``"off"``, ``False``, a dict of signal → effect, or signal → {column: effect}; or `None`.

    Returns
    -------
    dict
        ``signal`` or ``signal.column`` → effect, sorted; every signal ``off`` for ``off``.

    Raises
    ------
    ValueError
        With deploy's text for the same value.
    """
    if health is None:
        return {}
    if health is False or health == "off":
        return dict.fromkeys(_HEALTH_SIGNALS, "off")
    if not isinstance(health, Mapping):
        raise ValueError(
            "health takes off, or a mapping of signals to warn, block or off, "
            'such as {"volume": "block"}'
        )
    flat: dict[str, str] = {}
    for signal, given in health.items():
        if signal == "drift":
            raise ValueError("health: drift is set with its own drift: key, not health:")
        if signal not in _HEALTH_SIGNALS:
            raise ValueError(
                f"health: {_loc(signal)} is not a health signal; "
                "use freshness, volume, null_rate, range or schema"
            )
        if not isinstance(given, Mapping):
            flat[signal] = _health_effect(signal, given)
        elif signal not in _COLUMN_SIGNALS:
            raise ValueError(
                f"health: {signal} is about the whole table; "
                "give it warn, block or off, not columns"
            )
        else:
            for column, effect in given.items():
                name = _loc(column)
                if not _component_ok(f"health_{signal}__{name}"):
                    raise ValueError(
                        f"health: column {name} cannot name its check health_{signal}__{name}; "
                        "a name cannot be blank or hold '.', '/' or a control character"
                    )
                flat[f"{signal}.{name}"] = _health_effect(f"{signal}: {name}", effect)
    if flat.get("freshness") == "block":
        raise ValueError(
            "health: freshness cannot block: it fires between runs, when there is no write to "
            "stop; use warn or off"
        )
    return dict(sorted(flat.items()))


def _drift_names(value: object, key: str) -> list[str]:
    """Read a list of column names of `drift=`.

    Parameters
    ----------
    value
        The value.
    key
        ``columns`` or ``by``.

    Returns
    -------
    list of str
        The names, in order.

    Raises
    ------
    ValueError
        With deploy's text for the same value.
    """
    shaped = isinstance(value, (list, tuple)) and all(
        isinstance(name, str) and name.strip() for name in value
    )
    if key == "columns" and (not shaped or not value):
        raise ValueError(f"drift: columns: takes a list of column names or all, not {_loc(value)}")
    if key == "by" and (not shaped or len(value) > _DRIFT_MAX_BY):
        raise ValueError(
            f"drift: by: takes a list of at most {_DRIFT_MAX_BY} column names, such as "
            f"[horizon], not {_loc(value)}"
        )
    names = list(value)  # ty: ignore[invalid-argument-type]
    if key == "columns" and len(names) > _DRIFT_MAX_COLUMNS:
        raise ValueError(
            f"drift: columns: names {len(names)} columns, and drift watches at most "
            f"{_DRIFT_MAX_COLUMNS} per table; name the ones that matter most, or write all for "
            f"the first {_DRIFT_MAX_COLUMNS}"
        )
    for index, name in enumerate(names):
        if name in names[:index]:
            raise ValueError(f"drift: {key}: names {_loc(name)} twice; name each column once")
    return names


def _drift_reference(value: object) -> str:
    """Read ``reference`` of `drift=` into ``previous`` or a UTC time.

    Parameters
    ----------
    value
        ``previous``, a date, a time, or the ISO text of one.

    Returns
    -------
    str
        ``previous`` or ``YYYY-MM-DDTHH:MM:SSZ``.

    Raises
    ------
    ValueError
        With deploy's text for anything else.
    """
    if value == "previous":
        return "previous"
    moment: datetime.datetime | None = None
    if isinstance(value, datetime.datetime):
        moment = value
    elif isinstance(value, datetime.date):
        moment = datetime.datetime.combine(value, datetime.time())
    elif isinstance(value, str) and value.strip():
        try:
            moment = datetime.datetime.fromisoformat(value.strip())
        except ValueError:
            moment = None
    if moment is None:
        raise ValueError(
            "drift: reference: takes previous or a UTC date or time such as "
            f"2026-11-01T00:00:00Z, not {_loc(value)}"
        )
    moment = (
        moment.replace(tzinfo=datetime.UTC)
        if moment.tzinfo is None
        else moment.astimezone(datetime.UTC)
    )
    return f"{moment:%Y-%m-%dT%H:%M:%S}Z"


def _drift_every(value: object) -> int:
    """Read ``every`` of `drift=` into seconds.

    Parameters
    ----------
    value
        Whole seconds, or a number and a unit (``s``, ``m``, ``h``, ``d``).

    Returns
    -------
    int
        Seconds, from one hour to 30 days.

    Raises
    ------
    ValueError
        With deploy's text for anything else.
    """
    seconds: int | None = None
    if isinstance(value, int) and not isinstance(value, bool):
        seconds = value
    elif isinstance(value, str) and (found := _DRIFT_DURATION.fullmatch(value.strip())):
        seconds = int(found.group(1)) * _DRIFT_UNITS[found.group(2)]
    low, high = _DRIFT_EVERY
    if seconds is None or not low <= seconds <= high:
        raise ValueError(
            f"drift: every: must be from 1h to 30d, such as 1h, 6h or 1d, not {_loc(value)}"
        )
    return seconds


def _check_drift(drift: object) -> dict[str, object] | None:
    """Read `drift=` into what the manifest stores, refusing what deploy would.

    Parameters
    ----------
    drift
        ``"off"``, ``False``, `None`, or a dict with ``columns`` (a list or ``"all"``) and
        optionally ``reference``, ``threshold``, ``every`` and ``by``.

    Returns
    -------
    dict or None
        ``columns``, ``reference``, ``threshold``, ``every`` and ``by``; `None` for no drift.

    Raises
    ------
    ValueError
        With deploy's text for the same value.
    """
    if drift is None or drift is False or drift == "off":
        return None
    if drift is True or drift == "on":
        raise ValueError(
            "drift: on, yes and true are not settings; name the columns to watch, such as "
            "{columns: [amount]}, or write off"
        )
    if not isinstance(drift, Mapping):
        raise ValueError(
            "drift: takes off, or a mapping such as {columns: [amount], reference: previous, "
            "threshold: 0.2, every: 1h}"
        )
    for key in drift:
        if key not in _DRIFT_KEYS:
            raise ValueError(
                f"drift: {_loc(key)} is not a key of drift:; use columns, reference, threshold, "
                "every or by"
            )
    if "columns" not in drift:
        raise ValueError(
            "drift: needs columns:, the table's columns to watch or all, such as "
            "{columns: [amount]}"
        )
    columns = drift["columns"]
    reference = _drift_reference(drift.get("reference", "previous"))
    threshold = drift.get("threshold", 0.2)
    low, high = _DRIFT_THRESHOLDS
    if (
        isinstance(threshold, bool)
        or not isinstance(threshold, (int, float))
        or not math.isfinite(threshold)
        or not low <= threshold <= high
    ):
        raise ValueError(
            f"drift: threshold: must be a number from {low} to {high} (the PSI from which a "
            f"column alerts), not {_loc(threshold)}"
        )
    return {
        "columns": "all" if columns == "all" else _drift_names(columns, "columns"),
        "reference": reference,
        "threshold": float(threshold),
        "every": _drift_every(drift.get("every", 3_600)),
        "by": _drift_names(drift["by"], "by") if "by" in drift else [],
    }


def _component_ok(part: str) -> bool:
    """Say whether core's `validate_path_component` would accept one name part.

    Parameters
    ----------
    part
        A namespace or table part, or ``ref_<column>``.

    Returns
    -------
    bool
        False for an empty or blank part, and for one holding a NUL byte, the unit
        separator, ``/`` or ``.``.
    """
    return bool(part.strip()) and not any(c in part for c in ("\x00", "\x1f", "/", "."))


def _unsafe_free_text(text: str) -> bool:
    """Say whether a grain is unsafe to store or render.

    Parameters
    ----------
    text
        The grain.

    Returns
    -------
    bool
        True for a surrogate, a control character other than a newline or tab, a
        bidirectional control or a line or paragraph separator (core's rule).
    """
    for char in text:
        category = unicodedata.category(char)
        if category == "Cc":
            if char not in ("\n", "\t"):
                return True
        elif category in ("Cs", "Zl", "Zp") or char in _BIDI_CONTROLS:
            return True
    return False


def _check_model(
    kind: object,
    grain: object,
    key: tuple[str, ...] | str,
    references: object,
    checks: object,
    time: object = None,
    mode: str = "replace",
) -> tuple[str | None, str | None, dict[str, str | dict[str, str]], dict[str, str]]:
    """Read the decorator's model fields with the rules deploy applies.

    Parameters
    ----------
    kind
        ``fact``, ``dimension``, ``wide``, ``staging`` or ``feature``; `None` for none.
    grain
        One line saying what one row is; `None` for none.
    key
        `_check_write`'s key: its columns, ``"none"`` or empty.
    references
        Column → target table, or ``{"to": …, "at": …}``; `None` for none.
    checks
        Check family → failure mode; `None` for none.
    time
        The column from which a feature table's rows hold; `None` for none.
    mode
        `_check_write`'s write mode.

    Returns
    -------
    tuple
        `kind`, the stripped `grain`, `references` and `checks` as dicts.

    Raises
    ------
    ValueError
        For a value of the wrong type, a `kind` that is not in `MODEL_KINDS`, a `grain` that
        is empty, long, several lines or unsafe, a reference column, target, mapping or `at`
        column deploy refuses,
        a `checks` family or mode that does not exist, a fact, dimension, wide or feature table
        without what its kind needs, ``key="none"`` where the kind does not allow it, a `time`
        that is empty or unsafe or that breaks a feature table's rules, and a `checks` family
        for which the asset declares nothing.
    """
    if kind is not None and not isinstance(kind, str):
        raise ValueError("kind must be a string")
    if grain is not None and not isinstance(grain, str):
        raise ValueError("grain must be a string")
    if time is not None and not isinstance(time, str):
        raise ValueError("time must be a string")
    if time == "":
        raise ValueError(
            "time must not be empty; name the column that says from when each row's values hold"
        )
    if time is not None and _unsafe(time):
        raise ValueError(f"time {_IDENTIFIER_MESSAGE}")
    if checks is not None and (
        not isinstance(checks, Mapping)
        or not all(isinstance(k, str) and isinstance(v, str) for k, v in checks.items())
    ):
        raise ValueError("checks must be a dict of strings")
    if references is not None and (
        not isinstance(references, Mapping)
        or not all(
            isinstance(k, str) and isinstance(v, (str, Mapping)) for k, v in references.items()
        )
    ):
        raise ValueError('references must be a dict of strings, or of {"to": ..., "at": ...} dicts')
    if kind is not None and kind not in MODEL_KINDS:
        shown = ascii(kind)[1:-1][:200]
        raise ValueError(f"kind must be one of {', '.join(MODEL_KINDS)}; got '{shown}'")
    text = None if grain is None else grain.strip()
    if text is not None:
        if not text:
            raise ValueError("grain must not be empty: say in one sentence what one row is")
        if "\n" in text:
            raise ValueError("grain must be one line")
        if len(text) > _MAX_GRAIN_CHARS:
            raise ValueError(f"grain must be at most {_MAX_GRAIN_CHARS} characters")
        if _unsafe_free_text(grain or ""):
            raise ValueError(
                "grain must not contain a surrogate, a control character other than a newline "
                "or tab, a bidirectional control or a line separator"
            )
    refs = dict(references) if isinstance(references, Mapping) else {}
    for column, given in refs.items():
        if not column:
            raise ValueError("a reference column must not be empty")
        if _unsafe(column):
            raise ValueError(f"a reference column {_IDENTIFIER_MESSAGE}")
        target = given
        if isinstance(given, Mapping):
            target = _reference_target(column, given)
            refs[column] = dict(given)
        if _unsafe(target):
            raise ValueError(f"reference `{column}` names a target that {_IDENTIFIER_MESSAGE}")
        if not _component_ok(f"ref_{column}"):
            raise ValueError(
                f"reference column `{column}` cannot name its check `ref_{column}`: a check "
                "name must not contain '.', '/', a NUL byte or the unit separator"
            )
        parts = target.split(".")
        if len(parts) < 2 or not all(_component_ok(part) for part in parts):
            raise ValueError(
                f"reference `{column}: {ascii(target)[1:-1][:200]}` must name a table as "
                "`ns.table` or `ns.table.column`"
            )
    modes = dict(checks) if isinstance(checks, Mapping) else {}
    for family, mode in modes.items():
        if family not in _CHECK_FAMILIES:
            raise ValueError("checks takes only key, references and measures")
        if mode not in _CHECK_MODES:
            raise ValueError(f"checks: {family} must be block, keep or warn")
    _check_kind_rules(kind, text, key, refs, modes, time, mode)
    return kind, text, refs, modes


def _reference_target(column: str, given: Mapping[str, object]) -> str:
    """Read a reference's ``{"to": …, "at": …}`` mapping as deploy reads it.

    Parameters
    ----------
    column
        The referencing column, already found safe.
    given
        The mapping.

    Returns
    -------
    str
        Its target, ``to``.

    Raises
    ------
    ValueError
        For a mapping without ``at``, one that is not exactly ``to`` and ``at`` as strings, or
        an ``at`` column that is empty or unsafe.
    """
    if set(given) == {"to"}:
        raise ValueError(
            f"reference `{column}` is a mapping without `at:`; write the target as a "
            "plain string, or add `at:`"
        )
    to, at = given.get("to"), given.get("at")
    if set(given) != {"to", "at"} or not isinstance(to, str) or not isinstance(at, str):
        raise ValueError(
            f"reference `{column}` takes `to:` (the target) and `at:` (the row's time "
            "column), such as `{to: gold.dim_customer, at: ordered_at}`"
        )
    if not at:
        raise ValueError(
            f"`at:` of reference `{column}` must not be empty; name the column that says when "
            "each row happened"
        )
    if _unsafe(at):
        raise ValueError(f"`at:` of reference `{column}` {_IDENTIFIER_MESSAGE}")
    return to


def _check_kind_rules(
    kind: str | None,
    grain: str | None,
    key: tuple[str, ...] | str,
    references: dict[str, str | dict[str, str]],
    checks: dict[str, str],
    time: str | None = None,
    mode: str = "replace",
) -> None:
    """Apply the rules of each kind to fields that are valid on their own.

    Parameters
    ----------
    kind
        The kind, or `None`.
    grain
        The stripped grain, or `None`.
    key
        The key's columns, ``"none"`` or empty.
    references
        Column → target table or ``{"to": …, "at": …}``; only its emptiness is read.
    checks
        Check family → failure mode.
    time
        The `time` column, already found safe, or `None`.
    mode
        The write mode.

    Raises
    ------
    ValueError
        As `_check_model` says, for the rules between fields, in deploy's order.
    """
    article = {
        "fact": "a fact",
        "wide": "a wide table",
        "dimension": "a dimension",
        "feature": "a feature table",
    }.get(kind or "")
    if article and not grain:
        raise ValueError(f"{article} needs grain=: say in one sentence what one row is")
    if kind == "dimension" and key == _KEY_NONE:
        raise ValueError(
            'a dimension needs a real key=; key="none" is not allowed for a dimension, '
            "because nothing could refer to it"
        )
    if kind == "feature" and not key:
        raise ValueError(_FEATURE_NEEDS_KEY)
    if article and not key:
        raise ValueError(
            f"{article} needs key=: list the columns that identify one row, or write "
            'key="none" and say in grain why no columns are unique'
        )
    if key == _KEY_NONE and kind not in ("fact", "wide", "feature"):
        raise ValueError(
            "`key: none` is for a fact or a wide table whose rows no columns identify; "
            "declare `kind: fact` or `kind: wide`, or remove `key: none`"
        )
    feature = kind == "feature"
    if feature and time is None and mode != "history":
        raise ValueError(_FEATURE_NEEDS_TIME)
    if feature and key == _KEY_NONE:
        raise ValueError(_FEATURE_KEY_NONE)
    if time is not None:
        if kind not in _TIME_KINDS:
            raise ValueError(_TIME_NEEDS_KIND)
        if feature and mode == "history":
            raise ValueError(_TIME_WITH_HISTORY)
        if feature and key != _KEY_NONE and time.casefold() in {c.casefold() for c in key}:
            raise ValueError(_TIME_IN_KEY.format(time=time))
        if feature and mode == "merge":
            raise ValueError(_FEATURE_NO_MERGE.format(time=time))
    if "key" in checks and (not key or key == _KEY_NONE):
        raise ValueError(
            "checks: key sets how the key checks fail, but the asset declares no key; declare "
            "key=, or remove checks: key"
        )
    if "references" in checks and not references:
        raise ValueError(
            "checks: references sets how the reference checks fail, but the asset declares "
            "no references; declare references=, or remove checks: references"
        )


def _check_label(where: str, value: object) -> str:
    """Apply the label rule deploy applies.

    Parameters
    ----------
    where
        The field, for the text (``label``, ``columns.c.label``, ``measures.m.label``).
    value
        The label.

    Returns
    -------
    str
        The stripped label.

    Raises
    ------
    ValueError
        With deploy's text for the first rule it breaks.
    """
    if not isinstance(value, str):
        raise ValueError(f"{where}: {_NOT_A_TEXT}")
    stripped = value.strip()
    if not stripped:
        raise ValueError(f"{where}: must not be empty")
    if "\n" in stripped:
        raise ValueError(f"{where}: must be one line")
    if len(stripped) > _MAX_LABEL_CHARS:
        raise ValueError(f"{where}: must be at most {_MAX_LABEL_CHARS} characters")
    if _unsafe_free_text(value):
        raise ValueError(f"{where}: {_FREE_TEXT_MESSAGE}")
    return stripped


def _shown(name: object) -> str:
    """Escape a name for a message as core's `shown` does.

    Parameters
    ----------
    name
        A column name as given.

    Returns
    -------
    str
        The ASCII-escaped text, at most 200 characters; the type's name for anything that is
        not a string.
    """
    if not isinstance(name, str):
        return type(name).__name__
    return ascii(name)[1:-1][:200]


def _loc(name: object) -> str:
    """Render a name inside a field path as core's `shown_key` does.

    Parameters
    ----------
    name
        A column name as given.

    Returns
    -------
    str
        One line of at most 80 characters: each non-printable character escaped, cut with a
        trailing ``…``, never inside an escape.
    """
    # jscpd:ignore-start
    # The SDK may not import core, so this cut is copied from core's `shown_key`
    # (lakana_core/projects/yaml_loader.py); the cases of
    # test_a_bad_text_gets_the_same_words_from_deploy_and_the_sdk
    # (packages/lakana-worker/tests/test_discovery_harness_parity.py) pin the two.
    pieces: list[str] = []
    length = 0
    for char in str(name):
        piece = char if char.isprintable() else ascii(char)[1:-1]
        pieces.append(piece)
        length += len(piece)
        if length > _MAX_KEY_CHARS:  # cut: drop whole pieces until the ellipsis fits
            while length > _MAX_KEY_CHARS - 1:
                length -= len(pieces.pop())
            return "".join(pieces) + "…"
    return "".join(pieces)
    # jscpd:ignore-end


def _check_columns(columns: object) -> dict[str, str | dict[str, str]] | None:
    """Read the decorator's `columns` with the rules deploy applies to its long form.

    Parameters
    ----------
    columns
        Column → description, or column → ``{"label": ..., "description": ...}``; `None` for none.

    Returns
    -------
    dict or None
        The columns as given, labels stripped.

    Raises
    ------
    ValueError
        With deploy's text for a value of neither form, an empty or unknown-keyed long form, or a
        bad label.
    """
    if columns is None:
        return None
    if not isinstance(columns, Mapping):
        raise ValueError("columns must be a dict of strings or dicts")
    result: dict[str, str | dict[str, str]] = {}
    for name, given in columns.items():
        if not isinstance(given, (str, Mapping)):
            raise ValueError(
                f"columns: `{_shown(name)}` must be a description or a mapping such as "
                "`{label: Store, description: The store that sold.}`"
            )
        if not isinstance(name, str):
            raise ValueError(f"columns.{_loc(name)}: {_NOT_A_TEXT}")
        if isinstance(given, str):
            if _unsafe_free_text(given):
                raise ValueError(f"columns: a column description {_FREE_TEXT_MESSAGE}")
            result[name] = given
            continue
        where = f"columns.{_loc(name)}"
        for key in given:
            if key not in ("label", "description"):
                raise ValueError(f"{where}.{_loc(key)}: Extra inputs are not permitted")
        texts = {key: value for key, value in given.items() if value is not None}  # as core
        if not texts:
            raise ValueError(
                f"{where}: needs `label:` or `description:`; write a description alone "
                "as a plain string"
            )
        description = texts.get("description")
        if description is not None:
            if not isinstance(description, str):
                raise ValueError(f"{where}.description: {_NOT_A_TEXT}")
            if _unsafe_free_text(description):
                raise ValueError(f"{where}.description: {_FREE_TEXT_MESSAGE}")
        if "label" in texts:
            texts["label"] = _check_label(f"{where}.label", texts["label"])
        result[name] = texts
    if any(
        unicodedata.category(char) in _IDENTIFIER_CATEGORIES
        for name in result
        for char in str(name)
    ):
        raise ValueError(f"columns: a column name {_IDENTIFIER_MESSAGE}")
    return result


def _check_measure(column: str, spec: Mapping[object, object]) -> dict[str, Any]:
    """Check one measure with deploy's field rules, in deploy's order and words.

    Parameters
    ----------
    column
        The measure's column.
    spec
        Its mapping.

    Returns
    -------
    dict
        A copy, `not_over` as a list (a string is one column).

    Raises
    ------
    ValueError
        With the text the deploy prints for the same measure.
    """
    where = f"measures.{column}"
    for key in spec:
        if key not in _MEASURE_KEYS:
            raise ValueError(f"{where}.{key}: Extra inputs are not permitted")
    given: dict[str, Any] = {str(key): value for key, value in spec.items() if value is not None}
    for key in ("aggregation", "additivity", "unit", "currency", "label", "description"):
        if key in given and not isinstance(given[key], str):
            raise ValueError(f"{where}.{key}: {_NOT_A_TEXT}")
    aggregation, additivity = given.get("aggregation"), given.get("additivity")
    if aggregation is not None and aggregation not in AGGREGATIONS:
        raise ValueError(
            f"{where}.aggregation: must be one of {', '.join(AGGREGATIONS)}; "
            f"got '{ascii(aggregation)[1:-1][:200]}'"
        )
    if additivity is not None and additivity not in ADDITIVITIES:
        raise ValueError(
            f"{where}.additivity: must be one of {', '.join(ADDITIVITIES)}; "
            f"got '{ascii(additivity)[1:-1][:200]}'"
        )
    raw_not_over = given.get("not_over", [])
    not_over = [raw_not_over] if isinstance(raw_not_over, str) else raw_not_over
    if not isinstance(not_over, list | tuple) or not all(isinstance(c, str) for c in not_over):
        raise ValueError(f"{where}.not_over: must be a column name or a list of column names")
    seen: set[str] = set()
    for other in not_over:
        if not other:
            raise ValueError(
                f"{where}.not_over: a column must not be empty; write the name of a column of "
                "the asset"
            )
        if _unsafe(other):
            raise ValueError(f"{where}.not_over: a column {_IDENTIFIER_MESSAGE}")
        if other in seen:
            raise ValueError(f"{where}.not_over: column `{other}` is listed twice")
        seen.add(other)
    unit, currency = given.get("unit"), given.get("currency")
    if unit is not None and unit not in UNITS:
        raise ValueError(
            f"{where}.unit: must be one of {', '.join(UNITS)}; got '{ascii(unit)[1:-1][:200]}'. "
            "For money use `currency:`; to have a unit added, open an issue"
        )
    if currency is not None and currency not in CURRENCY_CODES:
        raise ValueError(
            f"{where}.currency: must be an ISO 4217 currency code in capitals, such as EUR, USD "
            f"or CHF; got '{ascii(currency)[1:-1][:200]}'"
        )
    if "label" in given:
        _check_label(f"{where}.label", given["label"])
    text = given.get("description")
    if text is not None:
        stripped = text.strip()
        if not stripped:
            raise ValueError(f"{where}.description: must not be empty")
        if len(stripped) > _MAX_DESCRIPTION_CHARS:
            raise ValueError(
                f"{where}.description: must be at most {_MAX_DESCRIPTION_CHARS} characters"
            )
        if _unsafe_free_text(text):
            raise ValueError(f"{where}.description: {_FREE_TEXT_MESSAGE}")
    if aggregation is None:
        raise ValueError(
            f"{where}: needs `aggregation:`: one of sum, count, min, max, avg, count_distinct or "
            "none (none for a value that is never aggregated)"
        )
    sums = aggregation in ("sum", "count")
    if additivity is not None and (additivity == "non") is sums:
        raise ValueError(
            f"{where}: `aggregation: {aggregation}` adds values up, so `additivity` must be "
            "`additive` or `semi`; for a value that is never summed, use `aggregation: avg`, "
            "`min`, `max` or `none`"
            if sums
            else f"{where}: `aggregation: {aggregation}` does not add values up, so `additivity` "
            "must be `non`; leave `additivity:` out, or change `aggregation:`"
        )
    if additivity == "semi" and not not_over:
        raise ValueError(
            f"{where}: `additivity: semi` needs `not_over:`: the columns the measure must not be "
            "summed over, such as the date of a balance"
        )
    if additivity != "semi" and not_over:
        raise ValueError(
            f"{where}: `not_over:` is only for `additivity: semi`; remove `not_over:`, or "
            "declare `additivity: semi`"
        )
    if unit is None and currency is None:
        raise ValueError(
            f"{where}: needs `unit:` or `currency:`: `currency:` for money (an ISO 4217 code "
            "such as EUR), `unit:` for anything else (for a number of things, `unit: count`)"
        )
    if unit is not None and currency is not None:
        raise ValueError(
            f"{where}: takes `unit:` or `currency:`, not both; money has a currency, every other "
            "value a unit"
        )
    return {**given, **({"not_over": list(not_over)} if "not_over" in given else {})}


def _check_measures(
    measures: object, kind: str | None, key: tuple[str, ...] | str, checks: dict[str, str]
) -> dict[str, dict[str, object]]:
    """Read the decorator's `measures` with the rules deploy applies.

    Parameters
    ----------
    measures
        Column → its measure; `None` for none.
    kind
        The checked kind, or `None`.
    key
        The checked key: its columns, ``"none"`` or empty.
    checks
        The checked check families.

    Returns
    -------
    dict
        Column → `_check_measure`'s copy.

    Raises
    ------
    ValueError
        With deploy's text for a field rule, and in decorator words for a rule between fields:
        measures on a kind other than fact or wide, a key column as a measure, and
        `checks: measures` without measures.
    """
    if measures is not None and not isinstance(measures, Mapping):
        raise ValueError("measures must be a dict of dicts")
    given = dict(measures) if isinstance(measures, Mapping) else {}
    if len(given) > MAX_MEASURES:
        raise ValueError(
            f"measures: at most {MAX_MEASURES} measures per table, and `measures:` lists "
            f"{len(given)}; keep the ones people aggregate, and describe the others in `columns:`"
        )
    checked: dict[str, dict[str, Any]] = {}
    for column, spec in given.items():
        if not isinstance(column, str):
            raise ValueError("measures must be a dict of dicts")
        if not isinstance(spec, Mapping):
            raise ValueError(
                f"measures: `{ascii(column)[1:-1][:200]}` must be a mapping such as "
                "`{aggregation: sum, currency: EUR}`"
            )
        if not column:
            raise ValueError("measures: a measure column must not be empty")
        if _unsafe(column):
            raise ValueError(f"measures: a measure column {_IDENTIFIER_MESSAGE}")
        size = len(column.encode("utf-8"))
        if size > 1024:
            raise ValueError(
                f"measures: measure column `{column[:100]}…` has {size} bytes; a measure column "
                "may have at most 1024 bytes"
            )
        if not _component_ok(f"measure_{column}"):
            raise ValueError(
                f"measures: measure column `{column}` cannot name its id `measure_{column}`: a "
                "measure id must not contain '.', '/', a NUL byte or the unit separator; rename "
                "the column in the asset"
            )
        checked[column] = _check_measure(column, spec)
        if column in checked[column].get("not_over", []):
            raise ValueError(
                f"measures: measure `{column}` names itself in `not_over`; list the other "
                "columns it must not be summed over, such as a date"
            )
    if "measures" in checks and not checked:
        raise ValueError(
            "checks: measures sets how the measure checks fail, but the asset declares no "
            "measures; declare measures=, or remove checks: measures"
        )
    if checked and kind not in ("fact", "wide"):
        raise ValueError(
            'measures belong on a fact or wide table; declare kind="fact" or kind="wide", or '
            "remove measures="
        )
    keyed = set() if isinstance(key, str) else set(key)
    for column in sorted(checked):
        if column in keyed:
            raise ValueError(
                f"measure `{column}` is a key column; a key identifies a row and is not a value "
                "to aggregate. Remove it from measures="
            )
    return checked


def _check_connections(connections: object) -> tuple[str, ...]:
    """Read the decorator's `connections` with the rules deploy applies.

    Parameters
    ----------
    connections
        The decorator's argument; `None` declares none.

    Returns
    -------
    tuple of str
        The names, in the order given.

    Raises
    ------
    ValueError
        For a value that is not a list or tuple of strings, a name that breaks
        `CONNECTION_NAME`, a name listed twice, or more than `MAX_CONNECTIONS` names.
    """
    if connections is None:
        return ()
    if not isinstance(connections, (list, tuple)) or not all(
        isinstance(name, str) for name in connections
    ):
        raise ValueError("connections must be a list of strings")
    names = tuple(connections)
    if len(names) > MAX_CONNECTIONS:
        raise ValueError(f"an asset declares at most {MAX_CONNECTIONS} connections")
    seen: set[str] = set()
    for name in names:
        if not CONNECTION_NAME.match(name):
            shown = ascii(name)[1:-1][:200]
            raise ValueError(
                "connection names are lower-case letters, digits and '-', starting with a "
                f"letter, at most 63; got '{shown}'"
            )
        if name in seen:
            raise ValueError(f"connection `{name}` is listed twice")
        seen.add(name)
    return names


def _check_keep_versions(keep_versions: object) -> None:
    """Refuse a `keep_versions` that is not an integer from 1 to `MAX_KEEP_VERSIONS`.

    Parameters
    ----------
    keep_versions
        The decorator's argument; `None` (keep all) is accepted.

    Raises
    ------
    ValueError
        With the rule; the message never prints a number of more than 64 bits,
        because converting a huge integer to text raises in Python.
    """
    if keep_versions is None:
        return
    if isinstance(keep_versions, int) and not isinstance(keep_versions, bool):
        if keep_versions > MAX_KEEP_VERSIONS:
            raise ValueError(
                f"keep_versions must be at most {MAX_KEEP_VERSIONS}; "
                "remove it to keep every version"
            )
        if keep_versions >= 1:
            return
        shown = repr(keep_versions) if keep_versions.bit_length() <= 64 else "a negative number"
    else:
        shown = repr(keep_versions)
    raise ValueError(f"keep_versions must be an integer of at least 1, got {shown}")


def asset(
    function: object = None,
    /,
    *,
    inputs: Mapping[str, str | ModelSelection | TrainingSet | ScoringSet | OutcomeSet | Batched]
    | None = None,
    description: str | None = None,
    label: str | None = None,
    owner: str | None = None,
    tags: Iterable[str] = (),
    materialize: str | None = None,
    columns: Mapping[str, str | Mapping[str, str]] | None = None,
    retries: int | None = None,
    retry_delay: int | str | None = None,
    timeout: int | str | None = None,
    output: str = "table",
    keep_versions: int | None = None,
    decimals: str = "float",
    connections: Iterable[str] = (),
    write: str = "replace",
    key: Iterable[str] | str = (),
    watermark: str | None = None,
    evolve_schema: bool | None = False,
    valid_from: str | None = None,
    close_missing: bool | None = None,
    kind: str | None = None,
    grain: str | None = None,
    time: str | None = None,
    references: Mapping[str, str | Mapping[str, str]] | None = None,
    checks: Mapping[str, str] | None = None,
    measures: Mapping[str, Mapping[str, object]] | None = None,
    health: str | bool | Mapping[str, object] | None = None,
    drift: str | bool | Mapping[str, object] | None = None,
    predictions: PredictionColumns | None = None,
) -> Callable[[F], F]:
    """Declare a Python asset; returns the function unchanged with its metadata attached.

    Every argument must be a literal in the source file: deploy reads the
    decorator without running the file.

    Parameters
    ----------
    function
        Never pass this. It only catches a bare ``@asset``.
    inputs
        Parameter name → dotted table name, a `training_set` joined point in time, a
        `scoring_set`, an `outcome_set` or a `model_input`; each but a model may be wrapped in
        `batched` to arrive in batches (one input at most). A model input (the name of an asset with
        ``output="model"``) arrives as a loaded `lakana.Model` of its latest version;
        ``"gold.churn_model@champion"`` reads the version the pointer ``champion`` names in the
        environment, and ``"gold.churn_model@7"`` pins version 7, which must exist there.
    description
        Human description.
    label
        A short name for the table in the project's main language: one line, at most 100
        characters.
    owner
        Owning team or person.
    tags
        Free-form tags.
    materialize
        ``table`` (the only supported value); not allowed with ``output="artifact"``. An asset
        that appends says ``write="append"`` instead.
    columns
        Column name → its description, or `{"label": ..., "description": ...}`.
    retries
        Retries after a failed attempt.
    retry_delay
        First retry delay.
    timeout
        Wall-clock limit of one attempt.
    output
        ``table`` (the default): the function returns a `polars.DataFrame` that
        becomes the table. ``artifact``: the function writes files into
        `output_dir` and returns a path inside it; each run stores one new,
        numbered version of the artifact, which another asset can read.
        ``model``: the function trains a model and returns it as `lakana.Model`; each run
        stores it in a safe format as a new version of the model, with what it was trained
        on. Every rule of ``artifact`` holds for it.
    keep_versions
        Only with ``output="artifact"`` or ``output="model"``: how many live versions to keep,
        from 1 to 2147483647. After each run the oldest versions beyond it are
        deleted. Leave it out to keep every version.
    decimals
        ``float`` (the default): a SQL ``DECIMAL`` column of an input reaches
        the function as a ``Float64`` column, so ``value * 0.5`` works; decimals
        inside lists and structs too. ``exact``: it arrives as a ``Decimal``
        column of ``decimal.Decimal`` values, for money or any calculation that
        must not round. A float holds about 15 significant digits, so with ``float`` a value
        beyond 2**53 or with more digits arrives rounded, without an error: use ``exact`` for a
        decimal identifier or a wide sum. What the function returns is stored as it is.
    connections
        Names of connections of the environment the asset reads from; each must exist when
        you deploy. Inside the task, `lakana.ingest.connections.get` reads one, with its
        secret. At most 16, each lower-case letters, digits and ``-``, starting with a letter.
    write
        ``replace`` (the default): every run replaces the table's rows with what the
        function returns.
        ``append``: the first run creates the table; each later run adds the rows it returns,
        and needs `watermark`.
        ``merge``: rows whose `key` matches a row of the table update it, the others are
        added; nothing is deleted. Needs `key`.
        ``history``: each run keeps the versions of every key's rows; only for
        ``kind="dimension"`` or ``kind="feature"``.
    key
        The columns that identify a row: a list, or one string for a key of one column. It is
        also the key of ``write="merge"``. ``"none"`` says that no columns identify a row; only
        for ``kind="fact"`` or ``kind="wide"``, never with ``merge``. For ``kind="feature"`` it
        names the entity (such as ``customer_id``), never the time.
    watermark
        The column whose largest value in the table the next run starts after: needed by
        ``write="append"``, optional for ``merge``.
    evolve_schema
        ``False`` (the default): a run whose result has other columns or types than the table
        fails, and the table stays as it is. ``True``: each run's replace lets the table take
        the schema the function returns: new columns are added, a column whose type widens
        (``Int32`` to ``Int64``, ``Float32`` to ``Float64``) keeps its data, a column whose
        type changes otherwise becomes a new column (its earlier values read as null), and a
        column the result no longer has is removed from the table. Only with
        ``write="replace"``; `None` means ``False``.
    valid_from
        For ``write="history"``: the column whose value is when a row's values took effect (a
        date or a timestamp); without it a new version starts when the run began.
    close_missing
        For ``write="history"``: close the open version of a key the function no longer
        returns. Never deletes.
    kind
        ``fact``, ``dimension``, ``wide``, ``staging`` or ``feature``. A fact and a wide table need
        `grain` and `key`; a dimension needs `grain` and a real `key`; a feature table needs
        `grain`, a real `key` (the entity) and its time: `time`, or ``write="history"``; a
        staging table needs nothing. Not allowed with ``output="artifact"``.
    grain
        One line, at most 300 characters, saying what one row is.
    time
        For ``kind="feature"``: the column from which each row's values hold (a date or a
        timestamp), so one row is the entity in `key` at that time. Never in `key`, and not
        with ``write="history"`` (its versions' ``valid_from`` and ``valid_to`` are the time)
        or ``write="merge"``. A ``kind="fact"`` may name it too: when each row happened. Not
        allowed with another kind or with ``output="artifact"``.
    references
        Column of this table → the table it refers to, as ``ns.table`` (that table's single
        key column) or ``ns.table.column``; for a table that keeps history (``write="history"``),
        ``{"to": <target>, "at": <the row's time column>}``.
    checks
        Generated-check family (``key``, ``references``, ``measures``) → ``block``, ``keep`` or
        ``warn``: what a failure does.
    measures
        Column → its measure: ``aggregation`` (required), ``additivity``, ``not_over``,
        ``unit`` or ``currency``, ``label``, ``description``; only with ``kind`` ``fact`` or
        ``wide``. Not allowed with ``output="artifact"``.
    health
        Health signals to warn on, block on or switch off: ``"off"``, or a dict such as
        ``{"volume": "block", "range": {"price": "off"}}``; see the table health reference. Not
        allowed with ``output="artifact"``.
    drift
        Profile columns after each write and alert when their distribution shifts: a dict with
        ``columns`` (a list, or ``"all"``) and optionally ``reference`` (``"previous"`` or a UTC
        time), ``threshold`` (0.05 to 2.0), ``every`` (``"1h"`` to ``"30d"``); ``"off"`` for
        none. See "Drift" in the table health reference. Not allowed with ``output="artifact"``
        or ``output="model"``.
    predictions
        For a scoring asset: `prediction_columns`, the columns Lakana adds to every row the
        function returns (the model version, the pointer, whether to act on the row, and the
        run's time). Needed by an asset whose model input shadows a pointer. Not allowed with
        ``output="artifact"`` or ``output="model"``.

    Returns
    -------
    callable
        A decorator that sets `ASSET_ATTRIBUTE` on the function.

    Raises
    ------
    TypeError
        For ``@asset`` without parentheses.
    ValueError
        For an `output` other than ``table``, ``artifact`` or ``model``, a `materialize`
        other than ``table``, `materialize` or `columns` on an artifact asset,
        and a `keep_versions` that is not an integer from 1 to 2147483647 or
        that is given without ``output="artifact"``, a `decimals` other than
        ``float`` or ``exact``, a `connections` that is not a list of valid,
        distinct names or holds more than 16, a `write`, `key` or `watermark` deploy
        would refuse (also any of them on an artifact asset), an `evolve_schema` that is
        not a boolean, or is ``True`` on an artifact asset or with an append, a merge or a history
        write, ``write="history"`` without ``kind="dimension"`` or ``kind="feature"``, a
        `valid_from` or `close_missing` that deploy would refuse, and a
        `kind`, `grain`, `time`, `references`, `checks`, `measures`, `health` or `drift` deploy
        would refuse (also any of them on an artifact asset), two `batched` inputs, an input name
        with ``@`` not followed by a version number or a pointer name, a `scoring_set` whose
        ``model=`` is not another input of the asset, a `predictions` that is not
        `prediction_columns`, names no input or does not say which of two models it means, and a
        model input that shadows a pointer without `predictions` keeping its version, pointer
        and act columns, or that is not the one `predictions` names. The decorator
        it returns raises it for a generator function (one that yields) with
        ``output="artifact"`` or ``output="model"``, a write other than ``replace`` or
        ``append``, or `connections`. A model asset is refused what an artifact asset is.
    """
    if function is not None:
        raise TypeError(_PARENTHESES)
    if output not in _OUTPUTS:
        shown = (
            "a number too large to show"
            if isinstance(output, int) and output.bit_length() > 64
            else repr(output)
        )
        raise ValueError(f"output must be 'table', 'artifact' or 'model', got {shown}")
    if decimals not in DECIMALS_MODES:
        shown = (
            "a number too large to show"
            if isinstance(decimals, int) and decimals.bit_length() > 64
            else repr(decimals)
        )
        raise ValueError(
            "decimals must be 'float' (Python floats, the default) or 'exact' "
            f"(decimal.Decimal values), got {shown}"
        )
    evolves = False if evolve_schema is None else evolve_schema
    if not isinstance(evolves, bool):
        raise ValueError("evolve_schema must be True or False")
    if output in ("artifact", "model"):
        for name, given in (
            ("materialize", materialize),
            ("label", label),
            ("columns", columns),
            ("write", None if write in (None, "replace") else write),
            ("key", key or None),
            ("watermark", watermark),
            ("evolve_schema", evolves or None),
            ("valid_from", valid_from),
            ("close_missing", close_missing),
            ("kind", kind),
            ("grain", grain),
            ("time", time),
            ("references", references),
            ("checks", checks),
            ("measures", measures),
            ("health", health),
            ("drift", drift),
            ("predictions", predictions),
        ):
            if given is not None:
                raise ValueError(f"{name} does not apply to an artifact asset; remove it")
        _check_keep_versions(keep_versions)
    elif keep_versions is not None:
        raise ValueError(
            'keep_versions applies only to an asset with output="artifact" or output="model"'
        )
    elif materialize == "incremental":
        raise ValueError(
            'a Python asset appends with write="append" and watermark="<column>", '
            "not materialize='incremental'"
        )
    elif materialize not in (None, "table"):
        raise ValueError(f"a Python asset supports only 'table', got {materialize!r}")
    _check_batched(inputs)
    _check_inputs(inputs)
    if predictions is not None and not isinstance(predictions, PredictionColumns):
        raise ValueError(PREDICTIONS_SHAPE)
    problem = predictions_problem(predictions, inputs or {})
    if problem is not None:
        raise ValueError(problem)
    declared = _check_connections(connections)
    mode, key_columns, watermark_column = _check_write(
        write, key, watermark, valid_from, close_missing
    )
    model = _check_model(kind, grain, key_columns, references, checks, time, mode)
    if mode == "history" and model[0] not in _HISTORY_KINDS:
        raise ValueError(HISTORY_NEEDS_DIMENSION)
    measured = _check_measures(measures, model[0], key_columns, model[3])
    checked_label = None if label is None else _check_label("label", label)
    checked_columns = _check_columns(columns)
    flat_health = _check_health(health)
    checked_drift = _check_drift(drift)
    if evolves and mode != "replace":
        raise ValueError(EVOLVE_NEEDS_REPLACE)
    spec = AssetSpec(
        inputs=dict(inputs) if inputs is not None else {},
        description=description,
        owner=owner,
        tags=tuple(tags),
        materialize="table",
        columns=checked_columns,
        retries=retries,
        retry_delay=retry_delay,
        timeout=timeout,
        output=output,
        keep_versions=keep_versions,
        decimals=decimals,
        connections=declared,
        write=mode,
        key=key_columns,
        watermark=watermark_column,
        evolve_schema=evolves,
        valid_from=valid_from,
        close_missing=bool(close_missing),
        kind=model[0],
        grain=model[1],
        time=time,
        references=model[2],
        checks=model[3],
        measures=measured,
        label=checked_label,
        health=flat_health,
        drift=checked_drift,
        predictions=predictions,
    )

    def decorate(target: F) -> F:
        """Attach the spec.

        Parameters
        ----------
        target
            The asset function.

        Returns
        -------
        callable
            `target`, unchanged.

        Raises
        ------
        ValueError
            For a generator function the asset's arguments do not allow.
        """
        if inspect.isgeneratorfunction(target):
            _check_yields(spec)
        setattr(target, ASSET_ATTRIBUTE, spec)
        return target

    return decorate
