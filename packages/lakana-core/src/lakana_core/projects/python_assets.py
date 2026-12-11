"""`ast` discovery of one Python asset file.

The file is parsed, never imported or executed: deploy runs in the worker,
and repository code only ever runs inside a task's subprocess. Everything a
file can contain ends as a `ProjectIssue`.
"""

from __future__ import annotations

import ast
import hashlib
import threading
import warnings
from collections.abc import Sequence
from typing import NamedTuple, cast

import pydantic

from lakana_core.artifacts.manifest import shown
from lakana_core.batches import DEFAULT_BATCH_ROWS, MAX_BATCH_ROWS, MIN_BATCH_ROWS
from lakana_core.connections.kinds import NAME
from lakana_core.errors import ValidationError
from lakana_core.identifiers import TableRef
from lakana_core.projects.asset_model import (
    DECIMALS_MODES,
    DEFAULT_DECIMALS,
    EVOLVE_NEEDS_REPLACE,
    KEY_NONE,
    MAX_CONNECTIONS,
    MAX_FEATURE_NAMES,
    MAX_KEEP_VERSIONS,
    WATERMARK_MESSAGE,
    WRITE_CHOICES,
    BatchedDecl,
    ModelSelector,
    OutcomeSetDecl,
    ParsedAsset,
    PredictionsDecl,
    ScoringSetDecl,
    TrainingSetDecl,
    key_issues,
    model_issues,
    stores_artifact,
    tracking_names,
    write_choice_message,
    write_rule_issues,
)
from lakana_core.projects.discovery import DiscoveredAsset
from lakana_core.projects.frontmatter import (
    IDENTIFIER_MESSAGE,
    AssetMetadata,
    merge_metadata,
    unsafe_identifier,
)
from lakana_core.projects.issues import ProjectIssue
from lakana_core.projects.layers import layer_of
from lakana_core.projects.model_selectors import (
    DEFAULT_PREDICTION_COLUMNS,
    PREDICTIONS_SHAPE,
    SELECTOR_REFUSED,
    dotted,
    model_input_problem,
    prediction_columns_problem,
    predictions_problem,
    selected,
)
from lakana_core.projects.outcome_sets import (
    OUTCOME_CLASH,
    OUTCOME_COLUMN_CLASH,
    OUTCOME_SET_INVALID,
    outcome_set_problem,
)
from lakana_core.projects.project_config import AssetDefaults, pydantic_issues

PYTHON_SOURCE_PREFIX = "python:sha256:"
"""Prefix of a Python asset's `normalized_sql`: the digest of its source, for the diff."""

_KNOWN = (
    "inputs",
    "description",
    "label",
    "owner",
    "tags",
    "materialize",
    "columns",
    "retries",
    "retry_delay",
    "timeout",
    "output",
    "keep_versions",
    "decimals",
    "connections",
    "write",
    "key",
    "watermark",
    "evolve_schema",
    "valid_from",
    "close_missing",
    "kind",
    "grain",
    "time",
    "references",
    "measures",
    "checks",
    "health",
    "drift",
    "predictions",
)
_SHAPES: dict[str, tuple[type | tuple[type, ...], str]] = {
    "inputs": (dict, "a dict of strings"),
    "columns": (dict, "a dict of strings or dicts"),
    "label": (str, "a string"),
    "tags": (list, "a list of strings"),
    "description": (str, "a string"),
    "owner": (str, "a string"),
    "materialize": (str, "a string"),
    "output": (str, "a string"),
    "decimals": (str, "a string"),
    "connections": (list, "a list of strings"),
    "write": (str, "a string"),
    "key": ((list, str), "a list of strings or one string"),
    "kind": (str, "a string"),
    "grain": (str, "a string"),
    "time": (str, "a string"),
    "references": (dict, 'a dict of strings, or of {"to": ..., "at": ...} dicts'),
    "measures": (dict, "a dict of dicts"),
    "checks": (dict, "a dict of strings"),
    "health": ((dict, str, bool), 'off, or a dict of effects, such as {"volume": "block"}'),
    "drift": ((dict, str, bool), 'off, or a dict such as {"columns": ["amount"]}'),
    "watermark": (str, "a string"),
    "evolve_schema": (bool, "True or False"),
    "valid_from": (str, "a string"),
    "close_missing": (bool, "True or False"),
}
_TWO_LEVEL = frozenset({"measures", "columns", "references", "health", "drift"})
"""Arguments whose values may be dicts of literal dicts (a measure, a column's texts, a
reference's `{to, at}`, a `health:` signal's columns) or of lists and numbers (`drift:`), read
with `_measures_literal`."""
_DEFAULTS: dict[str, tuple[object, ...]] = {
    "write": ("replace",),
    "key": ([],),
    "evolve_schema": (False,),
}
"""Values of the write model that an artifact asset may still give: they change nothing."""
_OUTPUTS = ("table", "artifact", "model")
"""What a Python asset may produce; `lakana.assets` accepts the same."""
_NOT_FOR_ARTIFACTS = (
    "label",
    "materialize",
    "columns",
    "write",
    "key",
    "watermark",
    "evolve_schema",
    "valid_from",
    "close_missing",
    "kind",
    "grain",
    "time",
    "references",
    "measures",
    "checks",
    "health",
    "drift",
    "predictions",
)
"""Arguments that describe a table, refused on an artifact asset unless `_DEFAULTS` has them."""
CONTEXT_PARAMETER = "ctx"
"""The parameter that receives the asset's context: never an input."""
_CONTEXT_IS_NOT_AN_INPUT = "`ctx` is the asset's context; give the input another parameter name"
_ALIAS_HINT = (
    "the decorator must be lakana.asset: use `from lakana import asset` with `@asset(...)`, "
    "or `import lakana` with `@lakana.asset(...)`; aliases and re-exports are not resolved"
)
_ONLY_DECORATOR = "the asset function must have @asset(...) as its only decorator"
_PARENTHESES = "write @asset(...) with parentheses"
_NOT_LITERAL = object()
_DUPLICATE_KEYS = object()
_TRAINING_SET_FORM = (
    "Training set `{param}`: write it as `lakana.training_set(spine=..., features=[...])` with "
    "`import lakana`, or as `training_set(...)` with `from lakana import training_set`; aliases, "
    "variables and positional arguments are not resolved"
)
_TRAINING_SET_PREFIX = "Training set `{param}`: "
"""Put before each text `lakana.training_set` raises, so the deploy says which input it is."""
# `lakana.training_set`'s texts, word for word (a parity test runs both sides).
_SPINE_TEXT = 'spine= must name a table or view, such as "gold.churn_spine"'
_FEATURES_TEXT = (
    'features= must be a list of feature tables or "table.column" names, such as '
    '["gold.customer_features"]'
)
_TRAINING_TIME_EMPTY = (
    "time= must not be empty; name the spine's column that holds each row's time, or leave time= "
    "out to use the time the spine's asset declares"
)
_TRAINING_SET_KEYWORDS = frozenset({"spine", "features", "time"})
_BATCHED_FORM = (
    'input {p!r}: batches are written `lakana.batched("<table>", rows=<n>)` or '
    "`lakana.batched(lakana.training_set(...))` with `import lakana`, or `batched(...)` with "
    "`from lakana import batched`; aliases, variables and positional rows are not resolved"
)
_BATCHED_PREFIX = "input {p!r}: "
"""Put before each text `lakana.batched` raises, so the deploy says which input it is."""
# `lakana.batched`'s and `lakana.asset`'s texts, word for word (a parity test runs both sides).
_BATCHED_SOURCE = (
    'batched() takes a table or view name, such as "gold.customers", lakana.training_set(...), '
    "lakana.scoring_set(...) or lakana.outcome_set(...)"
)
_SCORING_SET_FORM = (
    "input {p!r}: write a scoring set as `lakana.scoring_set(spine=..., model=...)` with "
    "`import lakana`, or as `scoring_set(...)` with `from lakana import scoring_set`; aliases, "
    "variables and positional arguments are not resolved"
)
_SCORING_SET_PREFIX = "input {p!r}: "
"""Put before each text `lakana.scoring_set` raises, so the deploy says which input it is."""
# `lakana.scoring_set`'s and `lakana.asset`'s texts, word for word (a parity test runs both).
_SCORING_MODEL = (
    'model= names the parameter of the model input, such as model="model"; {value} is not an '
    "input of this asset"
)
_SCORING_TIME_EMPTY = (
    "time= must not be empty; name the spine's column that holds each row's time, or leave time= "
    "out to score every row as of the run's time"
)
_SCORING_DRIFT = (
    "drift= must be True or False: False stops comparing the scoring set with the model's "
    "training data"
)
_SCORING_SET_KEYWORDS = frozenset({"spine", "model", "time", "drift"})
_OUTCOME_SET_FORM = (
    "input {p!r}: write an outcome set as `lakana.outcome_set(spine=..., outcome=..., "
    'within="30d")` with `import lakana`, or as `outcome_set(...)` with `from lakana import '
    "outcome_set`; aliases, variables and positional arguments are not resolved"
)
_OUTCOME_SET_PREFIX = "input {p!r}: "
"""Put before each text `lakana.outcome_set` raises, so the deploy says which input it is."""
_OUTCOME_SET_KEYWORDS = frozenset(
    {"spine", "outcome", "within", "at", "columns", "name", "settle", "key", "time"}
)
_MODEL_INPUT_FORM = (
    'input {p!r}: write a model input as `lakana.model_input("<model>", act=..., shadow=[...])` '
    "with `import lakana`, or as `model_input(...)` with `from lakana import model_input`; "
    "aliases, variables and a name given twice are not resolved"
)
_MODEL_INPUT_PREFIX = "input {p!r}: "
"""Put before each text `lakana.model_input` raises, so the deploy says which input it is."""
_MODEL_INPUT_KEYWORDS = frozenset({"name", "act", "version", "shadow", "split"})
_PREDICTIONS_FORM = (
    "predictions= is written `lakana.prediction_columns(...)` with `import lakana`, or "
    "`prediction_columns(...)` with `from lakana import prediction_columns`; aliases, variables "
    "and positional arguments are not resolved"
)
_PREDICTIONS_KEYWORDS = frozenset(
    {"version", "pointer", "act", "scored_at", "test", "group", "model"}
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
MODEL_OUTSIDE_LAYERS = (
    "a model's params and metrics are written to the tables {params} and {metrics}, and tables "
    "live under bronze, silver or gold; put the model under one of them, such as gold.{name}"
)
"""The refusal of a model asset whose namespace could hold no table (`lakana_core.ml.tracking`)."""
_YIELDS_MODEL = (
    "a model asset returns one lakana.Model; it cannot yield. Return the model, or write a table"
)
_YIELDS_CONNECTIONS = (
    "an asset that declares connections returns one DataFrame (the files it read are recorded "
    "with it); it cannot yield"
)


class _Bound(NamedTuple):
    """How the module binds the names the decorator is read through, at one statement.

    Parameters
    ----------
    asset
        Whether ``from lakana import asset`` binds `asset` to `lakana.asset`.
    module
        Whether ``import lakana`` binds `lakana` to the module.
    training_set
        Whether ``from lakana import training_set`` binds `training_set` to
        `lakana.training_set`.
    aliases
        The names ``from lakana import training_set as <name>`` binds: never read as a
        training set, but refused with words that say how to write one.
    batched
        Whether ``from lakana import batched`` binds `batched` to `lakana.batched`.
    batched_aliases
        The names ``from lakana import batched as <name>`` binds: never read as batches, but
        refused with words that say how to write them.
    scoring_set
        Whether ``from lakana import scoring_set`` binds `scoring_set` to `lakana.scoring_set`.
    scoring_aliases
        The names ``from lakana import scoring_set as <name>`` binds: never read as a scoring
        set, but refused with words that say how to write one.
    model_input
        Whether ``from lakana import model_input`` binds `model_input` to `lakana.model_input`.
    model_input_aliases
        The names ``from lakana import model_input as <name>`` binds: refused with words that
        say how to write a model input.
    prediction_columns
        Whether ``from lakana import prediction_columns`` binds `prediction_columns` to
        `lakana.prediction_columns`.
    prediction_aliases
        The names ``from lakana import prediction_columns as <name>`` binds: refused with words
        that say how to write it.
    outcome_set
        Whether ``from lakana import outcome_set`` binds `outcome_set` to `lakana.outcome_set`.
    outcome_aliases
        The names ``from lakana import outcome_set as <name>`` binds: refused with words that say
        how to write an outcome set.
    """

    asset: bool = False
    module: bool = False
    training_set: bool = False
    aliases: frozenset[str] = frozenset()
    batched: bool = False
    batched_aliases: frozenset[str] = frozenset()
    scoring_set: bool = False
    scoring_aliases: frozenset[str] = frozenset()
    model_input: bool = False
    model_input_aliases: frozenset[str] = frozenset()
    prediction_columns: bool = False
    prediction_aliases: frozenset[str] = frozenset()
    outcome_set: bool = False
    outcome_aliases: frozenset[str] = frozenset()


class _RawModelInput(NamedTuple):
    """A `model_input` call, as literals, before the SDK's checks.

    Parameters
    ----------
    name
        The model's name.
    act
        The value of ``act=``; `None` when not given.
    version
        The value of ``version=``; `None` when not given.
    shadow
        The value of ``shadow=``; ``()`` when not given.
    split
        The value of ``split=``; ``()`` when not given.
    """

    name: object
    act: object = None
    version: object = None
    shadow: object = ()
    split: object = ()


class _RawPredictions(NamedTuple):
    """A `prediction_columns` call, as literals, before the SDK's checks.

    Parameters
    ----------
    columns
        ``version``, ``pointer``, ``act``, ``scored_at``, ``test`` and ``group`` to the name
        written, the default for each one left out (`None` for ``test`` and ``group``).
    model
        The value of ``model=``; `None` when not given.
    """

    columns: dict[str, object]
    model: object = None


class _RawTrainingSet(NamedTuple):
    """The keywords of a `training_set` call, as literals, before the SDK's checks.

    Parameters
    ----------
    spine
        The value of ``spine=``.
    features
        The value of ``features=``.
    time
        The value of ``time=``; `None` when not given.
    """

    spine: object
    features: object
    time: object = None


class _RawScoringSet(NamedTuple):
    """The keywords of a `scoring_set` call, as literals, before the SDK's checks.

    Parameters
    ----------
    spine
        The value of ``spine=``.
    model
        The value of ``model=``.
    time
        The value of ``time=``; `None` when not given.
    drift
        The value of ``drift=``; `True` when not given.
    """

    spine: object
    model: object
    time: object = None
    drift: object = True


class _RawOutcomeSet(NamedTuple):
    """The keywords of an `outcome_set` call, as literals, before the SDK's checks.

    Parameters
    ----------
    given
        Each keyword written to its literal value; ``spine`` and ``outcome`` always among them.
    """

    given: dict[str, object]


class _RawBatched(NamedTuple):
    """A `batched` call, as literals, before the SDK's checks.

    Parameters
    ----------
    source
        The source's literal value, or `_training_set_call`'s result for a training set.
    rows
        The value of ``rows=``; `DEFAULT_BATCH_ROWS` when not given.
    """

    source: object
    rows: object = DEFAULT_BATCH_ROWS


_UNBOUND = _Bound()
"""Neither `lakana`, `asset` nor `training_set` bound: what a module starts with."""

_UNREADABLE_TRAINING_SET = object()
"""An input whose value is a call the deploy cannot read as `lakana.training_set(...)`."""

_UNREADABLE_BATCHED = object()
"""An input whose value is a call the deploy cannot read as `lakana.batched(...)`."""

_UNREADABLE_SCORING_SET = object()
"""An input whose value is a call the deploy cannot read as `lakana.scoring_set(...)`."""

_UNREADABLE_OUTCOME_SET = object()
"""An input whose value is a call the deploy cannot read as `lakana.outcome_set(...)`."""

_UNREADABLE_MODEL_INPUT = object()
"""An input whose value is a call the deploy cannot read as `lakana.model_input(...)`."""

_UNREADABLE_PREDICTIONS = object()
"""A `predictions=` whose value is a call the deploy cannot read as
`lakana.prediction_columns(...)`."""

_Function = ast.FunctionDef | ast.AsyncFunctionDef


def _quoted(value: object) -> str:
    """Show text from the file in a message: ASCII-escaped, cut, in single quotes.

    Parameters
    ----------
    value
        A name or a string the file wrote; untrusted and of any length (`shown` names the
        type of anything else).

    Returns
    -------
    str
        The value in single quotes, at most 200 characters inside them.
    """
    return f"'{shown(value)}'"


def _bound_names(node: ast.stmt) -> set[str]:
    """Find the names a top-level statement binds, outside nested functions and classes.

    Parameters
    ----------
    node
        One statement of the module's top level.

    Returns
    -------
    set of str
        The names it assigns, defines, imports or loops over, however deep inside the
        statement's own blocks (an ``if`` or ``try`` body counts; a function body does not).
    """
    names: set[str] = set()
    pending: list[ast.AST] = [node]
    while pending:
        current = pending.pop()
        if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(current.name)
            continue
        if isinstance(current, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            # A comprehension has a scope of its own: its loop variables are not the module's.
            # What leaks out of it: a `:=` target anywhere inside (PEP 572), and the first
            # iterable, which is evaluated in the enclosing scope.
            names.update(
                inner.target.id for inner in ast.walk(current) if isinstance(inner, ast.NamedExpr)
            )
            pending.append(current.generators[0].iter)
            continue
        if isinstance(current, ast.Name) and isinstance(current.ctx, (ast.Store, ast.Del)):
            names.add(current.id)
        elif isinstance(current, (ast.MatchAs, ast.MatchStar)) and current.name is not None:
            names.add(current.name)
        elif isinstance(current, ast.MatchMapping) and current.rest is not None:
            names.add(current.rest)
        elif isinstance(current, (ast.Import, ast.ImportFrom)):
            for alias in current.names:
                top = alias.name.split(".")[0]
                # `import lakana.sub` binds `lakana` to the same module: not a rebinding.
                same_module = isinstance(current, ast.Import) and alias.asname is None
                if not (same_module and top == "lakana"):
                    names.add(alias.asname or top)
        elif isinstance(current, ast.ExceptHandler) and current.name is not None:
            names.add(current.name)
        pending.extend(ast.iter_child_nodes(current))
    return names


def _imports_from_lakana(node: ast.stmt, name: str) -> bool:
    """Say whether a statement is ``from lakana import <name>``, without an alias.

    Parameters
    ----------
    node
        A top-level statement.
    name
        The name imported.

    Returns
    -------
    bool
        True when it imports `name` from `lakana` under its own name.
    """
    return (
        isinstance(node, ast.ImportFrom)
        and node.module == "lakana"
        and node.level == 0
        and any(alias.name == name and alias.asname in (None, name) for alias in node.names)
    )


def _aliases_of(node: ast.ImportFrom, name: str) -> set[str]:
    """Find the names ``from lakana import <name> as <alias>`` binds.

    Parameters
    ----------
    node
        A ``from ... import`` statement.
    name
        The name imported.

    Returns
    -------
    set of str
        The aliases other than `name` itself; empty for another module.
    """
    if node.module != "lakana" or node.level != 0:
        return set()
    return {
        alias.asname
        for alias in node.names
        if alias.name == name and alias.asname not in (None, name)
    }


def _bindings(node: ast.stmt, bound: _Bound) -> _Bound:
    """Update how the module imports `asset`, `training_set` and `batched` after one statement.

    Parameters
    ----------
    node
        The top-level statement just executed.
    bound
        The bindings before it.

    Returns
    -------
    _Bound
        The bindings now. An ``as`` alias binds nothing, and a later statement that binds the
        same name to anything else (an assignment, a ``def``, another import) takes the binding
        away.
    """
    rebound = _bound_names(node)
    asset = bound.asset and "asset" not in rebound
    module = bound.module and "lakana" not in rebound
    training_set = bound.training_set and "training_set" not in rebound
    aliases = bound.aliases - rebound
    batched = bound.batched and "batched" not in rebound
    batched_aliases = bound.batched_aliases - rebound
    scoring_set = bound.scoring_set and "scoring_set" not in rebound
    scoring_aliases = bound.scoring_aliases - rebound
    model_input = bound.model_input and "model_input" not in rebound
    model_input_aliases = bound.model_input_aliases - rebound
    prediction_columns = bound.prediction_columns and "prediction_columns" not in rebound
    prediction_aliases = bound.prediction_aliases - rebound
    outcome_set = bound.outcome_set and "outcome_set" not in rebound
    outcome_aliases = bound.outcome_aliases - rebound
    if isinstance(node, ast.ImportFrom):
        outcome_set = outcome_set or _imports_from_lakana(node, "outcome_set")
        outcome_aliases |= _aliases_of(node, "outcome_set")
        model_input = model_input or _imports_from_lakana(node, "model_input")
        model_input_aliases |= _aliases_of(node, "model_input")
        prediction_columns = prediction_columns or _imports_from_lakana(node, "prediction_columns")
        prediction_aliases |= _aliases_of(node, "prediction_columns")
        scoring_set = scoring_set or _imports_from_lakana(node, "scoring_set")
        scoring_aliases |= _aliases_of(node, "scoring_set")
        asset = asset or _imports_from_lakana(node, "asset")
        training_set = training_set or _imports_from_lakana(node, "training_set")
        batched = batched or _imports_from_lakana(node, "batched")
        aliases |= _aliases_of(node, "training_set")
        batched_aliases |= _aliases_of(node, "batched")
    elif isinstance(node, ast.Import):
        module = module or any(
            alias.name == "lakana" and alias.asname in (None, "lakana") for alias in node.names
        )
    return _Bound(
        asset=asset,
        module=module,
        training_set=training_set,
        aliases=aliases,
        batched=batched,
        batched_aliases=batched_aliases,
        scoring_set=scoring_set,
        scoring_aliases=scoring_aliases,
        model_input=model_input,
        model_input_aliases=model_input_aliases,
        prediction_columns=prediction_columns,
        prediction_aliases=prediction_aliases,
        outcome_set=outcome_set,
        outcome_aliases=outcome_aliases,
    )


def _classify(decorator: ast.expr, bound: _Bound) -> str:
    """Decide what a decorator is.

    Parameters
    ----------
    decorator
        One decorator expression.
    bound
        `_bindings`' result before the function's statement.

    Returns
    -------
    str
        ``asset`` for `lakana.asset`, ``lookalike`` for something named
        `asset` that does not resolve to it, ``other`` for anything else.
    """
    target = decorator.func if isinstance(decorator, ast.Call) else decorator
    if isinstance(target, ast.Name) and target.id == "asset":
        return "asset" if bound.asset else "lookalike"
    if isinstance(target, ast.Attribute) and target.attr == "asset":
        base = target.value
        if isinstance(base, ast.Name) and base.id == "lakana" and bound.module:
            return "asset"
        return "lookalike"
    return "other"


def _strings(nodes: list[ast.expr]) -> list[str] | None:
    """Read a list of string literals.

    Parameters
    ----------
    nodes
        The element expressions.

    Returns
    -------
    list of str or None
        The strings, or `None` if any element is not a string literal.
    """
    values: list[str] = []
    for node in nodes:
        if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
            return None
        values.append(node.value)
    return values


def _literal(node: ast.expr) -> object:
    """Evaluate a decorator argument without evaluating code.

    Parameters
    ----------
    node
        The argument's expression.

    Returns
    -------
    object
        `None`, a string, a number, a list of strings or a dict of strings;
        `_DUPLICATE_KEYS` for a dict with a repeated key, `_NOT_LITERAL` for
        anything else (a name, a call, an f-string, bytes).
    """
    if isinstance(node, ast.Constant):
        value = node.value
        return value if value is None or isinstance(value, (str, int, float)) else _NOT_LITERAL
    if (
        isinstance(node, ast.UnaryOp)
        and isinstance(node.op, ast.USub)
        and isinstance(node.operand, ast.Constant)
        and isinstance(node.operand.value, (int, float))
        and not isinstance(node.operand.value, bool)
    ):
        return -node.operand.value
    if isinstance(node, (ast.List, ast.Tuple)):
        items = _strings(node.elts)
        return items if items is not None else _NOT_LITERAL
    if isinstance(node, ast.Dict):
        keys = _display_keys(node)
        if not isinstance(keys, list):
            return keys
        values = _strings(node.values)
        if values is None:
            return _NOT_LITERAL
        return dict(zip(keys, values, strict=True))
    return _NOT_LITERAL


def _names_training_set(call: ast.Call, bound: _Bound) -> bool:
    """Say whether a call is meant as a training set: its callee is spelled `training_set`.

    Parameters
    ----------
    call
        An input's value, a call.
    bound
        How the module binds `lakana` and `training_set` where the decorator stands.

    Returns
    -------
    bool
        True for ``training_set(...)``, ``<anything>.training_set(...)`` and a call through a
        name ``from lakana import training_set as <name>`` binds, whether or not the deploy
        can read it; False for every other call.
    """
    function = call.func
    if isinstance(function, ast.Name):
        return function.id == "training_set" or function.id in bound.aliases
    return isinstance(function, ast.Attribute) and function.attr == "training_set"


def _names_batched(call: ast.Call, bound: _Bound) -> bool:
    """Say whether a call is meant as batches: its callee is spelled `batched`.

    Parameters
    ----------
    call
        An input's value, a call.
    bound
        How the module binds `lakana` and `batched` where the decorator stands.

    Returns
    -------
    bool
        True for ``batched(...)``, ``<anything>.batched(...)`` and a call through a name
        ``from lakana import batched as <name>`` binds, whether or not the deploy can read it.
    """
    function = call.func
    if isinstance(function, ast.Name):
        return function.id == "batched" or function.id in bound.batched_aliases
    return isinstance(function, ast.Attribute) and function.attr == "batched"


def _names_scoring_set(call: ast.Call, bound: _Bound) -> bool:
    """Say whether a call is meant as a scoring set: its callee is spelled `scoring_set`.

    Parameters
    ----------
    call
        An input's value, a call.
    bound
        How the module binds `lakana` and `scoring_set` where the decorator stands.

    Returns
    -------
    bool
        True for ``scoring_set(...)``, ``<anything>.scoring_set(...)`` and a call through a name
        ``from lakana import scoring_set as <name>`` binds, whether or not the deploy can read it.
    """
    function = call.func
    if isinstance(function, ast.Name):
        return function.id == "scoring_set" or function.id in bound.scoring_aliases
    return isinstance(function, ast.Attribute) and function.attr == "scoring_set"


def _names_outcome_set(call: ast.Call, bound: _Bound) -> bool:
    """Say whether a call is meant as an outcome set: its callee is spelled `outcome_set`.

    Parameters
    ----------
    call
        An input's value, a call.
    bound
        How the module binds `lakana` and `outcome_set` where the decorator stands.

    Returns
    -------
    bool
        True for ``outcome_set(...)``, ``<anything>.outcome_set(...)`` and a call through a name
        ``from lakana import outcome_set as <name>`` binds, whether or not the deploy can read it.
    """
    function = call.func
    if isinstance(function, ast.Name):
        return function.id == "outcome_set" or function.id in bound.outcome_aliases
    return isinstance(function, ast.Attribute) and function.attr == "outcome_set"


def _outcome_set_call(call: ast.Call, bound: _Bound) -> object:
    """Read an input's call as `lakana.outcome_set(...)`, without evaluating code.

    Parameters
    ----------
    call
        The input's value, a call `_names_outcome_set` accepts.
    bound
        How the module binds `lakana` and `outcome_set` where the decorator stands.

    Returns
    -------
    object
        A `_RawOutcomeSet` of the keywords' literal values, which the SDK's checks have yet to
        judge; `_UNREADABLE_OUTCOME_SET` for any other call: an alias or another function, a
        positional or unpacked argument, a missing ``spine=`` or ``outcome=``, an unknown
        keyword, or a value that is not a literal.
    """
    if not _is_lakana_call(call, "outcome_set", bound.outcome_set, bound) or call.args:
        return _UNREADABLE_OUTCOME_SET
    given = _keyword_literals(call, _OUTCOME_SET_KEYWORDS)
    if given is None or "spine" not in given or "outcome" not in given:
        return _UNREADABLE_OUTCOME_SET
    return _RawOutcomeSet(given)


def _names_model_input(call: ast.Call, bound: _Bound) -> bool:
    """Say whether a call is meant as a model input: its callee is spelled `model_input`.

    Parameters
    ----------
    call
        An input's value, a call.
    bound
        How the module binds `lakana` and `model_input` where the decorator stands.

    Returns
    -------
    bool
        True for ``model_input(...)``, ``<anything>.model_input(...)`` and a call through a name
        ``from lakana import model_input as <name>`` binds, whether or not the deploy can read it.
    """
    function = call.func
    if isinstance(function, ast.Name):
        return function.id == "model_input" or function.id in bound.model_input_aliases
    return isinstance(function, ast.Attribute) and function.attr == "model_input"


def _keyword_literals(call: ast.Call, allowed: frozenset[str]) -> dict[str, object] | None:
    """Read a call's keywords as literals, without evaluating code.

    Parameters
    ----------
    call
        The call.
    allowed
        The keywords it may have.

    Returns
    -------
    dict or None
        Keyword → literal value; `None` for an unpacked or unknown keyword, or a value that is
        not a literal.
    """
    given: dict[str, object] = {}
    for keyword in call.keywords:
        if keyword.arg is None or keyword.arg not in allowed:
            return None
        try:
            given[keyword.arg] = ast.literal_eval(keyword.value)
        except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
            return None
    return given


def _model_input_call(call: ast.Call, bound: _Bound) -> object:
    """Read an input's call as `lakana.model_input(...)`, without evaluating code.

    Parameters
    ----------
    call
        The input's value, a call `_names_model_input` accepts.
    bound
        How the module binds `lakana` and `model_input` where the decorator stands.

    Returns
    -------
    object
        A `_RawModelInput` of the name and the keywords' literal values, which the SDK's checks
        have yet to judge; `_UNREADABLE_MODEL_INPUT` for any other call: an alias or another
        function, more than one positional argument, a name given both ways or not at all, an
        unpacked or unknown keyword, or a value that is not a literal.
    """
    if not _is_lakana_call(call, "model_input", bound.model_input, bound) or len(call.args) > 1:
        return _UNREADABLE_MODEL_INPUT
    given = _keyword_literals(call, _MODEL_INPUT_KEYWORDS)
    if given is None or (call.args and "name" in given):
        return _UNREADABLE_MODEL_INPUT
    if call.args:
        try:
            given["name"] = ast.literal_eval(call.args[0])
        except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
            return _UNREADABLE_MODEL_INPUT
    if "name" not in given:
        return _UNREADABLE_MODEL_INPUT
    return _RawModelInput(
        given["name"],
        given.get("act"),
        given.get("version"),
        given.get("shadow", ()),
        given.get("split", ()),
    )


def _predictions_value(node: ast.expr, bound: _Bound) -> object:
    """Read `predictions=` as `lakana.prediction_columns(...)`, without evaluating code.

    Parameters
    ----------
    node
        The argument's expression.
    bound
        How the module binds `lakana` and `prediction_columns` where the decorator stands.

    Returns
    -------
    object
        A `_RawPredictions` with every column the call leaves out at its default; a literal
        that is no call as `_literal` reads it (`None` means not set); `_UNREADABLE_PREDICTIONS`
        for anything else: a name, an alias or another function, a positional or unpacked
        argument, an unknown keyword, or a value that is not a literal.
    """
    if not isinstance(node, ast.Call):
        value = _literal(node)
        return _UNREADABLE_PREDICTIONS if value is _NOT_LITERAL else value
    if (
        not _is_lakana_call(node, "prediction_columns", bound.prediction_columns, bound)
        or node.args
    ):
        return _UNREADABLE_PREDICTIONS
    given = _keyword_literals(node, _PREDICTIONS_KEYWORDS)
    if given is None:
        return _UNREADABLE_PREDICTIONS
    columns = {role: given.get(role, name) for role, name in DEFAULT_PREDICTION_COLUMNS.items()}
    columns.update({role: given.get(role) for role in ("test", "group")})
    return _RawPredictions(columns, given.get("model"))


def _scoring_set_call(call: ast.Call, bound: _Bound) -> object:
    """Read an input's call as `lakana.scoring_set(...)`, without evaluating code.

    Parameters
    ----------
    call
        The input's value, a call `_names_scoring_set` accepts.
    bound
        How the module binds `lakana` and `scoring_set` where the decorator stands.

    Returns
    -------
    object
        A `_RawScoringSet` of the keywords' literal values, which the SDK's checks have yet to
        judge; `_UNREADABLE_SCORING_SET` for any other call: an alias or another function, a
        positional or unpacked argument, a missing or unknown keyword, or a value that is not a
        literal.
    """
    if not _is_lakana_call(call, "scoring_set", bound.scoring_set, bound) or call.args:
        return _UNREADABLE_SCORING_SET
    given: dict[str, object] = {}
    for keyword in call.keywords:
        if keyword.arg is None or keyword.arg not in _SCORING_SET_KEYWORDS:
            return _UNREADABLE_SCORING_SET
        try:
            given[keyword.arg] = ast.literal_eval(keyword.value)
        except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
            return _UNREADABLE_SCORING_SET
    if "spine" not in given or "model" not in given:
        return _UNREADABLE_SCORING_SET
    return _RawScoringSet(
        given["spine"], given["model"], given.get("time"), given.get("drift", True)
    )


def _is_lakana_call(call: ast.Call, name: str, bound_name: bool, bound: _Bound) -> bool:
    """Say whether a call is ``lakana.<name>(...)`` or ``<name>(...)`` bound to it.

    Parameters
    ----------
    call
        The call.
    name
        The SDK function's name.
    bound_name
        Whether ``from lakana import <name>`` binds the bare name where the decorator stands.
    bound
        How the module binds `lakana` there.

    Returns
    -------
    bool
        True when the callee resolves to `lakana.<name>` without an alias.
    """
    function = call.func
    if isinstance(function, ast.Name):
        return function.id == name and bound_name
    return (
        isinstance(function, ast.Attribute)
        and function.attr == name
        and isinstance(function.value, ast.Name)
        and function.value.id == "lakana"
        and bound.module
    )


def _batched_call(call: ast.Call, bound: _Bound) -> object:
    """Read an input's call as `lakana.batched(...)`, without evaluating code.

    Parameters
    ----------
    call
        The input's value, a call `_names_batched` accepts.
    bound
        How the module binds `lakana`, `batched` and `training_set` where the decorator stands.

    Returns
    -------
    object
        A `_RawBatched` of the source and ``rows=``, which the SDK's checks have yet to judge;
        `_UNREADABLE_BATCHED` for any other call: an alias or another function, anything but
        one positional source and an optional ``rows=``, or a value that is not a literal (a
        source that is a call other than `training_set` counts as one).
    """
    if not _is_lakana_call(call, "batched", bound.batched, bound) or len(call.args) != 1:
        return _UNREADABLE_BATCHED
    given: dict[str, object] = {}
    for keyword in call.keywords:
        if keyword.arg != "rows":
            return _UNREADABLE_BATCHED
        try:
            given["rows"] = ast.literal_eval(keyword.value)
        except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
            return _UNREADABLE_BATCHED
    (node,) = call.args
    if isinstance(node, ast.Call):
        if _names_outcome_set(node, bound):
            source = _outcome_set_call(node, bound)
        elif _names_scoring_set(node, bound):
            source = _scoring_set_call(node, bound)
        elif _names_training_set(node, bound):
            source = _training_set_call(node, bound)
        else:
            return _UNREADABLE_BATCHED
    else:
        try:
            source = ast.literal_eval(node)
        except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
            return _UNREADABLE_BATCHED
    return _RawBatched(source, given.get("rows", DEFAULT_BATCH_ROWS))


def _training_set_call(call: ast.Call, bound: _Bound) -> object:
    """Read an input's call as `lakana.training_set(...)`, without evaluating code.

    Parameters
    ----------
    call
        The input's value, a call.
    bound
        How the module binds `lakana` and `training_set` where the decorator stands.

    Returns
    -------
    object
        A `_RawTrainingSet` of the keywords' literal values, which the SDK's checks have yet to
        judge; `_UNREADABLE_TRAINING_SET` for any other call: another function or an alias,
        a positional or unpacked argument, a missing or unknown keyword, or a value that is not
        a literal (a variable, a comprehension).
    """
    if not _is_lakana_call(call, "training_set", bound.training_set, bound) or call.args:
        return _UNREADABLE_TRAINING_SET
    given: dict[str, object] = {}
    for keyword in call.keywords:
        if keyword.arg is None or keyword.arg not in _TRAINING_SET_KEYWORDS:
            return _UNREADABLE_TRAINING_SET
        try:
            # Only literals: `literal_eval` evaluates no names, calls or operators beyond signs.
            given[keyword.arg] = ast.literal_eval(keyword.value)
        except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
            return _UNREADABLE_TRAINING_SET
    if "spine" not in given or "features" not in given:
        return _UNREADABLE_TRAINING_SET
    return _RawTrainingSet(given["spine"], given["features"], given.get("time"))


def _inputs_literal(node: ast.expr, bound: _Bound) -> object:
    """Evaluate `inputs=`: parameter names to table names or training sets.

    Parameters
    ----------
    node
        The argument's expression.
    bound
        How the module binds `lakana` and `training_set` where the decorator stands.

    Returns
    -------
    object
        A dict of parameter → table name, `_RawTrainingSet` or `_UNREADABLE_TRAINING_SET`
        (a call `_names_training_set` accepts), `_RawBatched` or `_UNREADABLE_BATCHED` (a call
        `_names_batched` accepts); `_literal`'s result for anything that is not a dict display;
        `_DUPLICATE_KEYS` for a repeated key; `_NOT_LITERAL` for a key that is not a string or a
        value that is neither a string nor such a call.
    """
    if not isinstance(node, ast.Dict):
        return _literal(node)
    keys = _display_keys(node)
    if not isinstance(keys, list):
        return keys
    values: list[object] = []
    for value in node.values:
        if isinstance(value, ast.Call) and _names_batched(value, bound):
            values.append(_batched_call(value, bound))
        elif isinstance(value, ast.Call) and _names_training_set(value, bound):
            values.append(_training_set_call(value, bound))
        elif isinstance(value, ast.Call) and _names_scoring_set(value, bound):
            values.append(_scoring_set_call(value, bound))
        elif isinstance(value, ast.Call) and _names_outcome_set(value, bound):
            values.append(_outcome_set_call(value, bound))
        elif isinstance(value, ast.Call) and _names_model_input(value, bound):
            values.append(_model_input_call(value, bound))
        elif isinstance(value, ast.Constant) and isinstance(value.value, str):
            values.append(value.value)
        else:
            return _NOT_LITERAL
    return dict(zip(keys, values, strict=True))


def _display_keys(node: ast.Dict) -> list[str] | object:
    """Read the keys of a dict display that holds nested values.

    Parameters
    ----------
    node
        The dict display.

    Returns
    -------
    list of str or object
        The keys; `_NOT_LITERAL` for a `**` unpacking or a key that is not a string literal;
        `_DUPLICATE_KEYS` for a repeated key.
    """
    if any(key is None for key in node.keys):
        return _NOT_LITERAL
    keys = _strings([key for key in node.keys if key is not None])
    if keys is None:
        return _NOT_LITERAL
    if len(set(keys)) != len(keys):
        return _DUPLICATE_KEYS
    return keys


def _measure_literal(node: ast.expr) -> object:
    """Evaluate one measure of `measures=`: a dict of strings to strings or lists of strings.

    Parameters
    ----------
    node
        The measure's expression.

    Returns
    -------
    object
        The dict; `_literal`'s result for anything that is not a dict display (the metadata
        model refuses it with its own text); `_DUPLICATE_KEYS` for a repeated key;
        `_NOT_LITERAL` for a key that is not a string or a value that is neither `_literal`'s
        nor a non-dict.
    """
    if not isinstance(node, ast.Dict):
        return _literal(node)
    keys = _display_keys(node)
    if not isinstance(keys, list):
        return keys
    values = [_literal(value) for value in node.values]
    if any(v is _NOT_LITERAL or v is _DUPLICATE_KEYS or isinstance(v, dict) for v in values):
        return _NOT_LITERAL
    return dict(zip(keys, values, strict=True))


def _measures_literal(node: ast.expr) -> object:
    """Evaluate `measures=`, `columns=`, `references=` or `health=`: names to literals or dicts.

    Parameters
    ----------
    node
        The argument's expression.

    Returns
    -------
    object
        The dict; `_literal`'s result for anything that is not a dict display (the shape check
        refuses it); `_DUPLICATE_KEYS` or `_NOT_LITERAL` as for one measure.
    """
    if not isinstance(node, ast.Dict):
        return _literal(node)
    keys = _display_keys(node)
    if not isinstance(keys, list):
        return keys
    values = [_measure_literal(value) for value in node.values]
    for value in values:
        if value is _NOT_LITERAL or value is _DUPLICATE_KEYS:
            return value
    return dict(zip(keys, values, strict=True))


def _arguments(
    call: ast.Call, path: str, issues: list[ProjectIssue], bound: _Bound = _UNBOUND
) -> tuple[dict[str, object], set[str]]:
    """Read the decorator's keyword arguments.

    Parameters
    ----------
    call
        The decorator call.
    path
        Repository-relative path, for issues.
    issues
        Collects issues.
    bound
        How the module binds `lakana` and `training_set` where the decorator stands, for the
        training sets in `inputs`; by default neither is bound.

    Returns
    -------
    tuple
        Known arguments with a literal value of the right shape; `None`
        values are left out (they mean "not set"), except for `output` and
        `decimals`, which the decorator refuses as `None` and so does deploy. And the names of
        the known arguments that were left out after an issue, so a caller
        need not read the issues to find them.
    """
    line = call.lineno
    if call.args:
        issues.append(ProjectIssue(path, line, "@asset takes keyword arguments only"))
    values: dict[str, object] = {}
    seen: set[str] = set()
    dropped: set[str] = set()
    for keyword in call.keywords:
        name = keyword.arg
        if name is None:
            issues.append(
                ProjectIssue(path, line, "keyword arguments must be written out, not unpacked")
            )
            continue
        if name not in _KNOWN:
            issues.append(ProjectIssue(path, line, f"unknown argument {_quoted(name)}"))
            continue
        if name in seen:
            issues.append(ProjectIssue(path, keyword.lineno, f"repeats argument {name!r}"))
            continue
        seen.add(name)
        if name == "inputs":
            value = _inputs_literal(keyword.value, bound)
        elif name == "predictions":
            value = _predictions_value(keyword.value, bound)
            if value is _UNREADABLE_PREDICTIONS:
                issues.append(ProjectIssue(path, line, _PREDICTIONS_FORM))
                dropped.add(name)
                continue
            if value is not None and not isinstance(value, _RawPredictions):
                issues.append(ProjectIssue(path, line, PREDICTIONS_SHAPE))
                dropped.add(name)
                continue
        elif name in _TWO_LEVEL:
            value = _measures_literal(keyword.value)
        else:
            value = _literal(keyword.value)
        if value is _DUPLICATE_KEYS:
            issues.append(ProjectIssue(path, line, f"argument {name!r} repeats a key"))
            dropped.add(name)
            continue
        if value is _NOT_LITERAL:
            issues.append(ProjectIssue(path, line, f"argument {name!r} must be a literal"))
            dropped.add(name)
            continue
        if value is None and name not in ("output", "decimals"):
            continue
        shape = _SHAPES.get(name)
        if shape is not None and not isinstance(value, shape[0]):
            issues.append(ProjectIssue(path, line, f"argument {name!r} must be {shape[1]}"))
            dropped.add(name)
            continue
        if (
            name == "inputs"
            and isinstance(value, dict)
            and any(
                isinstance(item, str) and unsafe_identifier(item)
                for item in (*value, *value.values())
            )
        ):
            issues.append(ProjectIssue(path, line, f"an input {IDENTIFIER_MESSAGE}"))
            dropped.add(name)
            continue
        values[name] = value
    return values, dropped


def _output(
    values: dict[str, object],
    dropped: set[str],
    path: str,
    line: int,
    issues: list[ProjectIssue],
) -> tuple[str, int | None]:
    """Read what the asset produces and how many versions it keeps.

    A number is never turned into text here: Python raises on a number of more
    than 4300 digits, and a deploy must report an issue, not fail.

    Parameters
    ----------
    values
        `_arguments`' first result.
    dropped
        `_arguments`' second result.
    path
        Repository-relative path, for issues.
    line
        The decorator's line.
    issues
        Collects issues.

    Returns
    -------
    tuple
        ``table``, ``artifact`` or ``model``, and `keep_versions` (`None` keeps all). A model
        asset follows every rule of an artifact asset.
    """
    output = values.get("output", "table")
    # `_arguments` leaves out an `output` of the wrong shape and has already said so.
    output_is_wrong = output not in _OUTPUTS or "output" in dropped
    if output not in _OUTPUTS:
        issues.append(
            ProjectIssue(
                path,
                line,
                f"argument 'output' must be 'table', 'artifact' or 'model', got {_quoted(output)}",
            )
        )
        output = "table"
    keep = values.get("keep_versions")
    kept: int | None = None
    if keep is not None:
        if isinstance(keep, bool) or not isinstance(keep, int) or keep < 1:
            issues.append(
                ProjectIssue(
                    path, line, "argument 'keep_versions' must be an integer of at least 1"
                )
            )
        elif keep > MAX_KEEP_VERSIONS:
            issues.append(
                ProjectIssue(
                    path,
                    line,
                    f"argument 'keep_versions' must be at most {MAX_KEEP_VERSIONS}; "
                    "remove it to keep every version",
                )
            )
        elif not stores_artifact(str(output)) and not output_is_wrong:
            issues.append(
                ProjectIssue(
                    path,
                    line,
                    "argument 'keep_versions' applies only to an asset with "
                    'output="artifact" or output="model"; remove it or set one of them',
                )
            )
        else:
            kept = keep
    if stores_artifact(str(output)):
        # `write="replace"` and `key=[]` say what an artifact asset does anyway.
        given = {
            name
            for name in _NOT_FOR_ARTIFACTS
            if name in values and values[name] not in _DEFAULTS.get(name, ())
        }
        for name in _NOT_FOR_ARTIFACTS:
            if name in given:
                issues.append(
                    ProjectIssue(
                        path,
                        line,
                        f"argument {name!r} does not apply to an artifact asset; remove it",
                    )
                )
    return str(output), kept


def _decimals(values: dict[str, object], path: str, line: int, issues: list[ProjectIssue]) -> str:
    """Read how SQL decimals reach the function.

    Parameters
    ----------
    values
        `_arguments`' first result.
    path
        Repository-relative path, for issues.
    line
        The decorator's line.
    issues
        Collects issues.

    Returns
    -------
    str
        ``float`` (also after an issue, and when the argument is absent) or ``exact``.
    """
    decimals = values.get("decimals", DEFAULT_DECIMALS)
    if decimals in DECIMALS_MODES:
        return str(decimals)
    # A value of the wrong shape (not a string) never reaches `values`: `_arguments` reported it.
    issues.append(
        ProjectIssue(
            path,
            line,
            f"argument 'decimals' must be 'float' or 'exact', got {_quoted(decimals)}",
        )
    )
    return DEFAULT_DECIMALS


def _connections(
    values: dict[str, object], path: str, line: int, issues: list[ProjectIssue]
) -> tuple[str, ...]:
    """Read the connections the asset declares.

    Parameters
    ----------
    values
        `_arguments`' first result; a `connections` of the wrong shape never reaches it.
    path
        Repository-relative path, for issues.
    line
        The decorator's line.
    issues
        Collects issues.

    Returns
    -------
    tuple of str
        The names in the order given; empty when the argument is absent.
    """
    declared = values.get("connections")
    names: list[str] = declared if isinstance(declared, list) else []
    if len(names) > MAX_CONNECTIONS:
        issues.append(
            ProjectIssue(path, line, f"an asset declares at most {MAX_CONNECTIONS} connections")
        )
    seen: set[str] = set()
    for name in names:
        if not NAME.match(name):
            issues.append(
                ProjectIssue(
                    path,
                    line,
                    "connection names are lower-case letters, digits and '-', starting with "
                    f"a letter, at most 63; got {_quoted(name)}",
                )
            )
        elif name in seen:
            issues.append(ProjectIssue(path, line, f"connection `{name}` is listed twice"))
        seen.add(name)
    return tuple(names)


def _write_model(
    values: dict[str, object], path: str, line: int, issues: list[ProjectIssue]
) -> tuple[str | None, tuple[str, ...] | str, str | None]:
    """Read how a run writes the asset's table, with the rules a SQL block follows.

    One rule is the decorator's own: ``evolve_schema=True`` needs ``write="replace"``, because
    only the upload that replaces the table can change its schema (a SQL block's
    ``evolve_schema`` is for ``write: append``).

    Parameters
    ----------
    values
        `_arguments`' first result; an argument of the wrong shape never reaches it.
    path
        Repository-relative path, for issues.
    line
        The decorator's line.
    issues
        Collects issues.

    Returns
    -------
    tuple
        `write` (`None` when not given), `key` (empty when not given, `KEY_NONE` for
        ``key="none"``, a one-column tuple for a string) and `watermark`; all
        three unset after an issue, so nothing unsafe reaches the metadata.
    """
    given = values.get("write")
    write = given if isinstance(given, str) else None
    listed = values.get("key")
    key: tuple[str, ...] | str = ()
    if listed == KEY_NONE:
        key = KEY_NONE
    elif isinstance(listed, str):
        key = (listed,)
    elif isinstance(listed, list):
        key = tuple(listed)
    marked = values.get("watermark")
    watermark = marked if isinstance(marked, str) else None
    named = values.get("valid_from")
    valid_from = named if isinstance(named, str) else None
    closing = values.get("close_missing")
    close_missing = closing if isinstance(closing, bool) else None
    messages = key_issues(key)
    if watermark is not None and unsafe_identifier(watermark):
        messages.append(WATERMARK_MESSAGE)
    if write is not None and write not in WRITE_CHOICES:
        messages.insert(0, write_choice_message(shown(write)))
    else:
        messages.extend(
            write_rule_issues(
                write,
                key,
                watermark,
                materialize="table",
                evolve_schema=None,
                valid_from=valid_from,
                close_missing=close_missing,
            )
        )
    if values.get("evolve_schema") is True and (write or "replace") != "replace":
        messages.append(EVOLVE_NEEDS_REPLACE)
    issues.extend(ProjectIssue(path, line, message) for message in messages)
    if messages:
        return None, (), None  # the issues stand; nothing unsafe reaches the metadata
    return write, key, watermark


def _parameters(function: _Function, path: str, issues: list[ProjectIssue]) -> list[str]:
    """List the function's parameters, refusing every shape the harness cannot call.

    Parameters
    ----------
    function
        The asset function.
    path
        Repository-relative path, for issues.
    issues
        Collects issues.

    Returns
    -------
    list of str
        The input parameters' names in declaration order: every parameter but `ctx`, which
        receives the asset's context.
    """
    spec = function.args
    line = function.lineno
    if spec.posonlyargs:
        issues.append(ProjectIssue(path, line, "positional-only parameters are not supported"))
    if spec.vararg is not None:
        issues.append(
            ProjectIssue(path, line, "*args is not supported; declare every input as a parameter")
        )
    if spec.kwarg is not None:
        issues.append(
            ProjectIssue(
                path, line, "**kwargs is not supported; declare every input as a parameter"
            )
        )
    if spec.defaults or any(default is not None for default in spec.kw_defaults):
        issues.append(ProjectIssue(path, line, "a parameter must not have a default"))
    names = [arg.arg for arg in (*spec.posonlyargs, *spec.args, *spec.kwonlyargs)]
    for name in sorted({name for name in names if names.count(name) > 1}):
        issues.append(ProjectIssue(path, line, f"parameter {_quoted(name)} is declared twice"))
    return [name for name in names if name != CONTEXT_PARAMETER]


def _metadata(
    values: dict[str, object],
    docstring: str | None,
    path: str,
    line: int,
    issues: list[ProjectIssue],
    *,
    artifact: bool,
    write_model: tuple[str | None, tuple[str, ...] | str, str | None] = (None, (), None),
) -> AssetMetadata | None:
    """Validate the decorator's metadata with the front-matter model.

    Parameters
    ----------
    values
        `_arguments`' result.
    docstring
        The function's docstring, if any.
    path
        Repository-relative path, for issues.
    line
        The decorator's line.
    issues
        Collects issues.
    artifact
        Whether the asset is an artifact asset: `_output` already refused its
        `materialize` and `columns`, so they are not checked again.
    write_model
        `_write_model`'s result: `write`, `key` and `watermark`.

    Returns
    -------
    AssetMetadata or None
        The metadata with ``materialize: table``, or `None` after an issue.
    """
    left_out = (
        "inputs",
        "predictions",
        "materialize",
        "output",
        "keep_versions",
        "decimals",
        "connections",
        "write",
        "key",
        "watermark",
    )
    raw = {name: value for name, value in values.items() if name not in left_out}
    write, key, watermark = write_model
    if write is not None:
        raw["write"] = write
    if key:  # a non-empty tuple or `KEY_NONE`
        raw["key"] = key
    if watermark is not None:
        raw["watermark"] = watermark
    if artifact:
        raw.pop("columns", None)
        raw.pop("evolve_schema", None)
    materialize = values.get("materialize", "table")
    if artifact:
        pass
    elif materialize == "incremental":
        issues.append(
            ProjectIssue(
                path,
                line,
                'a Python asset appends with write="append" and watermark="<column>", '
                "not materialize='incremental'",
            )
        )
    elif materialize != "table":
        issues.append(
            ProjectIssue(
                path,
                line,
                f"a Python asset supports only materialize 'table', got {_quoted(materialize)}",
            )
        )
    raw["materialize"] = "table"
    tags = raw.get("tags")
    if isinstance(tags, list):
        raw["tags"] = tuple(tags)
    if "description" not in raw and docstring:
        raw["description"] = " ".join(
            part.strip() for part in docstring.strip().split("\n\n")[0].splitlines()
        )
    try:
        return AssetMetadata.model_validate(raw)
    except pydantic.ValidationError as exc:
        issues.extend(pydantic_issues(exc, path=path, line=line))
        return None


def _table_problem(table: str) -> str | None:
    """Check one input table name.

    Parameters
    ----------
    table
        The dotted name from the decorator.

    Returns
    -------
    str or None
        What is wrong with it, or `None` if it is a valid dotted table name.
        Unsafe characters never get here: `_arguments` refuses them first.
    """
    if any(part != part.strip() for part in table.split(".")):
        return "a table name part must not have surrounding whitespace"
    try:
        TableRef.from_dotted("-", table)
    except ValidationError as exc:
        return str(exc)
    return None


def _dotted(name: object) -> bool:
    """Say whether a name is a dotted name of two or more parts, as `lakana.training_set` does.

    Parameters
    ----------
    name
        The name as given; untrusted, of any type.

    Returns
    -------
    bool
        `model_selectors.dotted`'s answer.
    """
    return dotted(name)


def _checked_training_set(raw: _RawTrainingSet) -> TrainingSetDecl | str:
    """Apply the checks of `lakana.training_set`, in its order and with its words.

    Parameters
    ----------
    raw
        The call's literal keywords.

    Returns
    -------
    TrainingSetDecl or str
        The declaration, or the first text `lakana.training_set` would raise for these values.
    """
    spine, features, time = raw
    if not isinstance(spine, str) or not _dotted(spine):
        return _SPINE_TEXT
    if (
        not isinstance(features, (list, tuple))
        or not features
        or not all(_dotted(name) for name in features)
    ):
        return _FEATURES_TEXT
    if len(features) > MAX_FEATURE_NAMES:
        return (
            f"features= lists {len(features)} names; at most {MAX_FEATURE_NAMES} can be joined "
            "in one training set: name whole feature tables instead of their columns, or combine "
            "features in fewer feature assets"
        )
    names = tuple(str(name) for name in features)  # `_dotted` accepted only strings
    seen: set[str] = set()
    for name in names:
        if name in seen:
            return f"features= lists `{name}` twice; list it once"
        seen.add(name)
    if time is not None and not isinstance(time, str):
        return 'time= must be a string: name the spine\'s time column, as in time="as_of"'
    if time == "":
        return _TRAINING_TIME_EMPTY
    if time is not None and unsafe_identifier(time):
        return f"time= {IDENTIFIER_MESSAGE}"
    return TrainingSetDecl(spine=spine, features=names, time=time)


def _training_set(name: str, value: object, path: str, line: int) -> TrainingSetDecl | ProjectIssue:
    """Check one training set of `inputs`.

    Parameters
    ----------
    name
        The input's parameter.
    value
        `_training_set_call`'s result.
    path
        Repository-relative path, for issues.
    line
        The decorator's line.

    Returns
    -------
    TrainingSetDecl or ProjectIssue
        The declaration, or the one issue: the form for a call the deploy cannot read, else the
        SDK's text after ``training set '<name>': ``.
    """
    if not isinstance(value, _RawTrainingSet):
        return ProjectIssue(path, line, _TRAINING_SET_FORM.format(param=name))
    checked = _checked_training_set(value)
    if isinstance(checked, str):
        return ProjectIssue(path, line, _TRAINING_SET_PREFIX.format(param=name) + checked)
    return checked


def _rows_shown(rows: object) -> str:
    """Show a refused ``rows=`` as `lakana.batched` does, without failing on a huge number.

    Parameters
    ----------
    rows
        The literal given.

    Returns
    -------
    str
        Its `repr`, or "a number too large to show" for an integer of more than 64 bits.
    """
    if isinstance(rows, int) and rows.bit_length() > 64:
        return "a number too large to show"
    return repr(rows)


def _batched_problem(raw: _RawBatched) -> str | None:
    """Apply the checks of `lakana.batched` to a plain source, in its order and with its words.

    Parameters
    ----------
    raw
        The call's literals; a training set's, a scoring set's or an outcome set's source is
        checked by `_training_set`, `_scoring_set` or `_outcome_set` instead.

    Returns
    -------
    str or None
        The first text `lakana.batched` would raise, or `None`.
    """
    if not isinstance(
        raw.source, (_RawTrainingSet, _RawScoringSet, _RawOutcomeSet, str)
    ) and raw.source not in (
        _UNREADABLE_TRAINING_SET,
        _UNREADABLE_SCORING_SET,
        _UNREADABLE_OUTCOME_SET,
    ):
        return _BATCHED_SOURCE
    if isinstance(raw.source, str) and (not _dotted(raw.source) or "@" in raw.source):
        return _BATCHED_SOURCE
    rows = raw.rows
    if (
        isinstance(rows, bool)
        or not isinstance(rows, int)
        or not MIN_BATCH_ROWS <= rows <= (MAX_BATCH_ROWS)
    ):
        return f"rows= must be from {MIN_BATCH_ROWS} to {MAX_BATCH_ROWS}, not {_rows_shown(rows)}"
    return None


class _Inputs(NamedTuple):
    """A Python asset's inputs, checked and sorted by what they are.

    Parameters
    ----------
    tables
        Parameter → table (a model input by its plain name).
    training_sets
        Parameter → training set.
    scoring_sets
        Parameter → scoring set.
    batched
        The input that arrives in batches, unwrapped into one of those (`None` when there is
        none, or it has an issue).
    selectors
        Parameter → its selector, for a model input written with ``@`` or `lakana.model_input`.
    outcome_sets
        Parameter → outcome set.
    """

    tables: dict[str, str]
    training_sets: dict[str, TrainingSetDecl]
    scoring_sets: dict[str, ScoringSetDecl]
    batched: BatchedDecl | None
    selectors: dict[str, ModelSelector]
    outcome_sets: dict[str, OutcomeSetDecl]


def _checked_scoring_set(raw: _RawScoringSet) -> ScoringSetDecl | str:
    """Apply the checks of `lakana.scoring_set`, in its order and with its words.

    Parameters
    ----------
    raw
        The call's literal keywords.

    Returns
    -------
    ScoringSetDecl or str
        The declaration, or the first text `lakana.scoring_set` would raise for these values.
    """
    spine, model, time, drift = raw
    if not isinstance(spine, str) or not _dotted(spine):
        return _SPINE_TEXT
    if not isinstance(model, str) or not model.isidentifier():
        return _SCORING_MODEL.format(value=_said(model))
    if time is not None and not isinstance(time, str):
        return 'time= must be a string: name the spine\'s time column, as in time="as_of"'
    if time == "":
        return _SCORING_TIME_EMPTY
    if time is not None and unsafe_identifier(time):
        return f"time= {IDENTIFIER_MESSAGE}"
    if not isinstance(drift, bool):
        return _SCORING_DRIFT
    return ScoringSetDecl(spine=spine, model=model, time=time, drift=drift)


def _said(value: object) -> str:
    """Show a refused ``model=`` as `lakana.scoring_set` does.

    Parameters
    ----------
    value
        The literal given.

    Returns
    -------
    str
        A text in quotes, ASCII-escaped and cut to 60 characters; the type's name otherwise.
    """
    return ascii(value[:60]) if isinstance(value, str) else type(value).__name__


def _inputs(
    values: dict[str, object],
    parameters: list[str],
    function: _Function,
    path: str,
    line: int,
    issues: list[ProjectIssue],
) -> _Inputs:
    """Check `inputs` against the parameters and validate each name, training and scoring set.

    Parameters
    ----------
    values
        `_arguments`' result.
    parameters
        The function's input parameter names (`_parameters`).
    function
        The asset function.
    path
        Repository-relative path, for issues.
    line
        The decorator's line.
    issues
        Collects issues.

    Returns
    -------
    _Inputs
        The inputs by what they are; an input with an issue is in none of them.
    """
    declared = values.get("inputs", {})
    inputs: dict[str, object] = declared if isinstance(declared, dict) else {}
    for name in parameters:
        if name not in inputs:
            issues.append(
                ProjectIssue(
                    path, function.lineno, f"parameter {_quoted(name)} has no entry in inputs"
                )
            )
    found = _Inputs({}, {}, {}, None, {}, {})
    wrapped = [
        name
        for name, value in inputs.items()
        if isinstance(value, _RawBatched) or value is _UNREADABLE_BATCHED
    ]
    if len(wrapped) > 1:
        issues.append(
            ProjectIssue(path, line, _TWO_BATCHED.format(first=wrapped[0], second=wrapped[1]))
        )
    batched: BatchedDecl | None = None
    for name, value in inputs.items():
        if name == CONTEXT_PARAMETER:
            issues.append(ProjectIssue(path, line, _CONTEXT_IS_NOT_AN_INPUT))
            continue
        if name not in parameters:
            issues.append(
                ProjectIssue(path, line, f"inputs names {name!r}, which is not a parameter")
            )
        if value is _UNREADABLE_BATCHED:
            issues.append(ProjectIssue(path, line, _BATCHED_FORM.format(p=name)))
            continue
        if isinstance(value, _RawBatched):
            problem = _batched_problem(value)
            if problem is not None:
                issues.append(ProjectIssue(path, line, _BATCHED_PREFIX.format(p=name) + problem))
                continue
            # `_batched_problem` accepted only an int `rows` and a string or a call's source.
            batched = BatchedDecl(name, cast("int", value.rows))
            value = value.source
        if isinstance(value, _RawScoringSet) or value is _UNREADABLE_SCORING_SET:
            _scoring_set(name, value, path, line, found, issues)
            continue
        if isinstance(value, _RawOutcomeSet) or value is _UNREADABLE_OUTCOME_SET:
            _outcome_set(name, value, path, line, found, issues)
            continue
        if isinstance(value, _RawModelInput) or value is _UNREADABLE_MODEL_INPUT:
            _model_input(name, value, path, line, found, issues)
            continue
        if not isinstance(value, str):
            checked = _training_set(name, value, path, line)
            if isinstance(checked, ProjectIssue):
                issues.append(checked)
            else:
                found.training_sets[name] = checked
            continue
        split = selected(name, value)
        if split is None:
            issues.append(
                ProjectIssue(path, line, SELECTOR_REFUSED.format(parameter=name, value=value))
            )
            continue
        table, selector = split
        problem = _table_problem(table)
        if problem is not None:
            issues.append(ProjectIssue(path, line, f"input {name!r}: {problem}"))
            continue
        found.tables[name] = table
        if selector is not None:
            found.selectors[name] = selector
    for scoring in found.scoring_sets.values():
        if scoring.model not in found.tables:
            issues.append(
                ProjectIssue(path, line, _SCORING_MODEL.format(value=_said(scoring.model)))
            )
    every = {*found.tables, *found.training_sets, *found.scoring_sets, *found.outcome_sets}
    return found._replace(
        batched=batched if batched is not None and batched.parameter in every else None
    )


def _model_input(
    name: str,
    value: object,
    path: str,
    line: int,
    found: _Inputs,
    issues: list[ProjectIssue],
) -> None:
    """Check one `lakana.model_input` of `inputs` and file it.

    Parameters
    ----------
    name
        The input's parameter.
    value
        `_model_input_call`'s result.
    path
        Repository-relative path, for issues.
    line
        The decorator's line.
    found
        Where a model input that passes is filed: its name in `tables`, its selector in
        `selectors`.
    issues
        Collects the one issue: the form for a call the deploy cannot read, else the SDK's text
        after ``input '<name>': ``.
    """
    if not isinstance(value, _RawModelInput):
        issues.append(ProjectIssue(path, line, _MODEL_INPUT_FORM.format(p=name)))
        return
    problem = model_input_problem(value.name, value.act, value.version, value.shadow, value.split)
    if problem is not None:
        issues.append(ProjectIssue(path, line, _MODEL_INPUT_PREFIX.format(p=name) + problem))
        return
    table = cast("str", value.name)
    problem = _table_problem(table)
    if problem is not None:
        issues.append(ProjectIssue(path, line, f"input {name!r}: {problem}"))
        return
    found.tables[name] = table
    found.selectors[name] = ModelSelector(
        name,
        act=cast("str | None", value.act),
        version=cast("int | None", value.version),
        shadow=tuple(cast("list[str]", value.shadow)),
        split=tuple(cast("list[str]", value.split)),
    )


def _predictions(
    values: dict[str, object],
    inputs: dict[str, object],
    found: _Inputs,
    path: str,
    line: int,
    issues: list[ProjectIssue],
) -> PredictionsDecl | None:
    """Check `predictions=` with the SDK's words, alone and against the model inputs.

    Parameters
    ----------
    values
        `_arguments`' result.
    inputs
        `inputs=` as written: every parameter it names.
    found
        The inputs by what they are.
    path
        Repository-relative path, for issues.
    line
        The decorator's line.
    issues
        Collects the first refusal, as `lakana.asset` raises it.

    Returns
    -------
    PredictionsDecl or None
        The columns; `None` when not set or refused.
    """
    raw = values.get("predictions")
    declared: PredictionsDecl | None = None
    if isinstance(raw, _RawPredictions):
        problem = prediction_columns_problem(raw.columns, raw.model)
        if problem is not None:
            issues.append(ProjectIssue(path, line, problem))
            return None
        declared = PredictionsDecl(
            version=cast("str | None", raw.columns["version"]),
            pointer=cast("str | None", raw.columns["pointer"]),
            act=cast("str | None", raw.columns["act"]),
            scored_at=cast("str | None", raw.columns["scored_at"]),
            test=cast("str | None", raw.columns["test"]),
            group=cast("str | None", raw.columns["group"]),
            model=cast("str | None", raw.model),
        )
    problem = predictions_problem(declared, list(inputs), list(found.selectors.values()))
    if problem is not None:
        issues.append(ProjectIssue(path, line, problem))
        return None
    return declared


def _scoring_set(
    name: str,
    value: object,
    path: str,
    line: int,
    found: _Inputs,
    issues: list[ProjectIssue],
) -> None:
    """Check one scoring set of `inputs` and file it.

    Parameters
    ----------
    name
        The input's parameter.
    value
        `_scoring_set_call`'s result.
    path
        Repository-relative path, for issues.
    line
        The decorator's line.
    found
        Where a scoring set that passes is filed.
    issues
        Collects the one issue: the form for a call the deploy cannot read, else the SDK's text
        after ``input '<name>': ``.
    """
    if not isinstance(value, _RawScoringSet):
        issues.append(ProjectIssue(path, line, _SCORING_SET_FORM.format(p=name)))
        return
    checked = _checked_scoring_set(value)
    if isinstance(checked, str):
        issues.append(ProjectIssue(path, line, _SCORING_SET_PREFIX.format(p=name) + checked))
        return
    found.scoring_sets[name] = checked


def _outcome_set(
    name: str,
    value: object,
    path: str,
    line: int,
    found: _Inputs,
    issues: list[ProjectIssue],
) -> None:
    """Check one outcome set of `inputs` and file it.

    Parameters
    ----------
    name
        The input's parameter.
    value
        `_outcome_set_call`'s result.
    path
        Repository-relative path, for issues.
    line
        The decorator's line.
    found
        Where an outcome set that passes is filed.
    issues
        Collects the one issue: the form for a call the deploy cannot read, else the SDK's text
        after ``input '<name>': ``, with its code.
    """
    if not isinstance(value, _RawOutcomeSet):
        issues.append(
            ProjectIssue(path, line, _OUTCOME_SET_FORM.format(p=name), code=OUTCOME_SET_INVALID)
        )
        return
    given = value.given
    problem = outcome_set_problem(**given)
    if problem is not None:
        clash = problem.startswith(OUTCOME_CLASH[: OUTCOME_CLASH.index("{")])
        issues.append(
            ProjectIssue(
                path,
                line,
                _OUTCOME_SET_PREFIX.format(p=name) + problem,
                code=OUTCOME_COLUMN_CLASH if clash else OUTCOME_SET_INVALID,
            )
        )
        return
    columns, key = given.get("columns", ()), given.get("key")
    found.outcome_sets[name] = OutcomeSetDecl(
        spine=cast("str", given["spine"]),
        outcome=cast("str", given["outcome"]),
        name=cast("str", given.get("name", "outcome")),
        within=cast("str | None", given.get("within")),
        at=cast("str | None", given.get("at")),
        settle=cast("str", given.get("settle", "1d")),
        columns=tuple(cast("Sequence[str]", columns)),
        key=None if key is None else tuple(cast("Sequence[str]", key)),
        time=cast("str | None", given.get("time")),
    )


def _yields_in(nodes: list[ast.AST]) -> bool:
    """Say whether a ``yield`` belongs to the scope these nodes are evaluated in.

    Parameters
    ----------
    nodes
        Statements or expressions of one scope.

    Returns
    -------
    bool
        True for a ``yield`` or ``yield from`` among them. A nested function, lambda or class
        body is a scope of its own and is not searched; what such a definition evaluates in the
        enclosing scope (decorators, defaults, a class's bases and keywords) is.
    """
    pending = list(nodes)
    while pending:
        node = pending.pop()
        if isinstance(node, (ast.Yield, ast.YieldFrom)):
            return True
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            pending.extend(node.decorator_list)
            pending.extend(node.args.defaults)
            pending.extend(d for d in node.args.kw_defaults if d is not None)
        elif isinstance(node, ast.Lambda):
            pending.extend(node.args.defaults)
            pending.extend(d for d in node.args.kw_defaults if d is not None)
        elif isinstance(node, ast.ClassDef):
            pending.extend(node.decorator_list)
            pending.extend(node.bases)
            pending.extend(keyword.value for keyword in node.keywords)
        else:
            pending.extend(ast.iter_child_nodes(node))
    return False


def _function_yields(function: _Function) -> bool:
    """Say whether the asset function is a generator: it yields in its own body.

    Parameters
    ----------
    function
        The asset function.

    Returns
    -------
    bool
        What `inspect.isgeneratorfunction` says of the loaded function (a parity test pins
        both): a ``yield`` in a nested function, lambda or class does not count.
    """
    return _yields_in(list(function.body))


def _yield_issues(
    output: str, write: str | None, connections: tuple[str, ...], path: str, line: int
) -> list[ProjectIssue]:
    """Refuse a generator function the asset's other arguments do not allow.

    Parameters
    ----------
    output
        ``table``, ``artifact`` or ``model``.
    write
        The asset's own `write`; `None` when not given (a replace).
    connections
        The connections it declares.
    path
        Repository-relative path, for issues.
    line
        The decorator's line.

    Returns
    -------
    list of ProjectIssue
        For an artifact or a model asset that one issue; otherwise one for a write other than
        replace or append, and one for declared connections.
    """
    if output == "model":
        return [ProjectIssue(path, line, _YIELDS_MODEL)]
    if stores_artifact(output):
        return [ProjectIssue(path, line, _YIELDS_ARTIFACT)]
    messages = []
    if (write or "replace") not in ("replace", "append"):
        messages.append(_YIELDS_WRITE.format(write=write))
    if connections:
        messages.append(_YIELDS_CONNECTIONS)
    return [ProjectIssue(path, line, message) for message in messages]


def _find(tree: ast.Module, path: str) -> tuple[_Function, ast.expr, _Bound] | list[ProjectIssue]:
    """Find the one top-level function decorated with `lakana.asset`.

    Parameters
    ----------
    tree
        The parsed module.
    path
        Repository-relative path, for issues.

    Returns
    -------
    tuple or list of ProjectIssue
        The function, its decorator and the bindings where the decorator stands (what
        `training_set` and `lakana` mean in its arguments), or the issues.
    """
    bound = _UNBOUND
    issues: list[ProjectIssue] = []
    found: list[tuple[_Function, ast.expr, _Bound]] = []
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            bound = _bindings(node, bound)
            continue
        ours = []
        others = []
        for decorator in node.decorator_list:
            kind = _classify(decorator, bound)
            if kind == "lookalike":
                issues.append(ProjectIssue(path, decorator.lineno, _ALIAS_HINT))
            elif kind == "asset":
                ours.append(decorator)
            else:
                others.append(decorator)
        if ours:
            issues.extend(ProjectIssue(path, d.lineno, _ONLY_DECORATOR) for d in others)
        if len(ours) > 1:
            issues.append(ProjectIssue(path, node.lineno, "more than one @asset decorator"))
        if ours:
            found.append((node, ours[0], bound))
        bound = _bindings(node, bound)
    if len(found) > 1:
        issues.append(
            ProjectIssue(
                path, found[1][0].lineno, "more than one @asset function; one file is one asset"
            )
        )
    if issues:
        return issues
    if not found:
        return [ProjectIssue(path, None, f"no function decorated with @asset; {_ALIAS_HINT}")]
    return found[0]


_PARSE_LOCK = threading.Lock()
"""Serializes the parse of a Python asset's source, which silences `SyntaxWarning` around it.

`warnings.catch_warnings` swaps the process-wide filter list on Python 3.11 to 3.13, so two
threads that enter and leave it interleaved can restore each other's changed list and leave
"ignore" installed for good. This lock keeps this module's own parses from doing that. It
cannot stop another thread's unrelated warning from being swallowed during the few
milliseconds of a parse; that costs a missing warning in a log, never a wrong result.
"""


def parse_python_asset(
    asset: DiscoveredAsset, defaults: AssetDefaults
) -> ParsedAsset | list[ProjectIssue]:
    """Parse one Python asset file, returning either the result or its issues.

    Parameters
    ----------
    asset
        The discovered file (`kind == "python"`).
    defaults
        Resolved `lakana.yaml` defaults.

    Returns
    -------
    ParsedAsset or list of ProjectIssue
        The parsed asset, or every issue found in the file.
    """
    path = asset.path
    try:
        with _PARSE_LOCK, warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(asset.text)
    except SyntaxError as exc:
        return [ProjectIssue(path, exc.lineno, f"the file does not parse: {exc.msg}")]
    except ValueError as exc:
        reason = (
            "it contains a null byte"
            if "null" in str(exc)
            else "Python could not read it as source text"
        )
        return [ProjectIssue(path, None, f"the file does not parse: {reason}")]
    except (RecursionError, MemoryError):
        return [ProjectIssue(path, None, "the file is nested too deeply")]
    located = _find(tree, path)
    if isinstance(located, list):
        return located
    function, decorator, bound = located
    if not isinstance(decorator, ast.Call):
        return [ProjectIssue(path, decorator.lineno, _PARENTHESES)]
    line = decorator.lineno
    issues: list[ProjectIssue] = []
    if isinstance(function, ast.AsyncFunctionDef):
        issues.append(ProjectIssue(path, function.lineno, "an asset function must not be async"))
    values, dropped = _arguments(decorator, path, issues, bound)
    parameters = _parameters(function, path, issues)
    found = _inputs(values, parameters, function, path, line, issues)
    inputs, training_sets, scoring_sets = found.tables, found.training_sets, found.scoring_sets
    outcome_sets = found.outcome_sets
    declared_inputs = values.get("inputs")
    predictions = (
        None
        if "predictions" in dropped
        else _predictions(
            values,
            declared_inputs if isinstance(declared_inputs, dict) else {},
            found,
            path,
            line,
            issues,
        )
    )
    output, keep = _output(values, dropped, path, line, issues)
    decimals = _decimals(values, path, line, issues)
    connections = _connections(values, path, line, issues)
    artifact = stores_artifact(output)
    write_model = (None, (), None) if artifact else _write_model(values, path, line, issues)
    yields = _function_yields(function)
    if yields:
        given = values.get("write")
        issues.extend(
            _yield_issues(
                output, given if isinstance(given, str) else None, connections, path, line
            )
        )
    own = _metadata(
        values,
        ast.get_docstring(function),
        path,
        line,
        issues,
        artifact=artifact,
        write_model=write_model,
    )
    if artifact and asset.table in inputs.values():
        issues.append(
            ProjectIssue(
                path,
                line,
                f"an artifact asset cannot read its own artifact ({asset.table}); "
                "remove it from inputs",
            )
        )
    if output == "model" and layer_of(asset.table) is None:
        params, metrics = tracking_names(asset.table)
        issues.append(
            ProjectIssue(
                path,
                line,
                MODEL_OUTSIDE_LAYERS.format(
                    params=params, metrics=metrics, name=asset.table.rpartition(".")[2]
                ),
            )
        )
    if own is not None:
        issues.extend(
            ProjectIssue(path, line, message) for message in model_issues(own, table=asset.table)
        )
    if issues or own is None:
        return issues
    digest = hashlib.sha256(asset.text.encode("utf-8")).hexdigest()
    return ParsedAsset(
        table=asset.table,
        path=path,
        block_line=line,
        body_line=function.lineno,
        metadata=merge_metadata(defaults, own),
        sql="",
        normalized_sql=PYTHON_SOURCE_PREFIX + digest,
        references=tuple(
            sorted(
                set(inputs.values())
                | {declared.spine for declared in training_sets.values()}
                | {declared.spine for declared in scoring_sets.values()}
                | {t for d in outcome_sets.values() for t in (d.spine, d.outcome)}
            )
        ),
        columns=None,
        lineage={},
        kind="python",
        inputs=tuple((name, inputs[name]) for name in parameters if name in inputs),
        output=output,
        keep_versions=keep,
        decimals=decimals,
        connections=connections,
        training_sets=tuple(
            (name, training_sets[name]) for name in parameters if name in training_sets
        ),
        batched=found.batched,
        yields=yields,
        scoring_sets=tuple(
            (name, scoring_sets[name]) for name in parameters if name in scoring_sets
        ),
        model_selectors=tuple(
            found.selectors[name] for name in parameters if name in found.selectors
        ),
        predictions=predictions,
        outcome_sets=tuple(
            (name, outcome_sets[name]) for name in parameters if name in outcome_sets
        ),
    )
