"""What a Python asset's model inputs and `predictions=` say, read at deploy.

A model input names a model's version or pointer (``"gold.churn_model@7"``,
``"gold.churn_model@champion"`` or ``lakana.model_input(name, act=..., shadow=[...])``), and a
scoring asset may ask Lakana to add the columns that tell its rows apart
(``predictions=lakana.prediction_columns(...)``). The parser applies `lakana.assets`'s checks with
its words (`selected`, `model_input_problem`, `prediction_columns_problem`, `predictions_problem`;
`test_discovery_harness_parity` runs both sides), and `prediction_rule_issues` the rules only a
whole asset shows. What needs the catalog (which inputs are models, which pointers the
environment sets) is the deploy's (`DeployService.selector_issues`).

It imports nothing from `python_assets` or `deploys`: both import it.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Mapping, Sequence
from typing import cast

from lakana_core.identifiers import fill_message
from lakana_core.projects.asset_model import (
    ModelSelector,
    ParsedAsset,
    PredictionsDecl,
    normalized_write,
    predicted_split,
)
from lakana_core.projects.issues import ProjectIssue
from lakana_core.projects.project_config import (
    IDENTIFIER_MESSAGE,
    POINTER_PATTERN,
    RESERVED_POINTERS,
    unsafe_identifier,
)
from lakana_core.projects.scoring_sets import PIN_MISSING, PIN_NOT_A_MODEL, Refusal

MAX_SHADOWS = 15
"""The most pointers one model input shadows; `lakana.assets` has the same."""
MAX_SPLIT_COLUMNS = 4
"""The most key columns an A/B split reads; `lakana.assets` has the same."""
MAX_SELECTED_VERSION = 2**31 - 1
"""The largest version number a selector may name."""
DEFAULT_PREDICTION_COLUMNS = {
    "version": "model_version",
    "pointer": "model_pointer",
    "act": "act",
    "scored_at": "scored_at",
}
"""`lakana.prediction_columns`'s default names, a promise (#966)."""

_SELECTOR = re.compile(r"\A(?P<name>[^@]+)@(?P<selector>[^@]+)\Z")
_VERSION_NUMBER = re.compile(r"\A[1-9][0-9]{0,9}\Z")

# `lakana.assets`'s texts, word for word (`test_discovery_harness_parity` runs both sides).
# jscpd:ignore-start
SELECTOR_REFUSED = (
    'input {parameter!r}: write a model input as "<model>@<number>" for a version or '
    '"<model>@<pointer>" for a pointer, such as "gold.churn_model@7" or '
    '"gold.churn_model@champion"; {value!r} is neither'
)
POINTER_REFUSED = (
    "{argument}= {value} is not a pointer name: use 1 to 32 lowercase letters, digits and "
    "underscores, starting with a letter, such as champion; current and latest are not allowed"
)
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
SHADOW_NOT_PREDICTED = (
    "input {parameter!r} shadows a pointer, but the rows come from input {model!r}; shadow "
    "only the model input predictions= names"
)
SPLIT_SHAPE = 'split= must be a list of key column names, such as ["customer_id"]'
SPLIT_NEEDS_ACT = (
    "split= needs act=: name the pointer the entities outside the A/B test are acted on with, "
    'such as act="champion"'
)
TOO_MANY_SPLIT = "split= names {count} columns; an A/B split reads at most 4"
SPLIT_COLUMN = "split= must name columns, got {value}"
SPLIT_TWICE = "split= names column {name} twice; name each key column once"
SPLIT_NEEDS_COLUMNS = (
    "input {parameter!r} splits by {columns}, so its rows need the columns that say which "
    "version scored them and whether to act on them: add predictions=lakana.prediction_columns() "
    "and keep its version, pointer, act and scored_at columns"
)
SPLIT_NOT_PREDICTED = (
    "input {parameter!r} splits by key, but the rows come from input {model!r}; split only the "
    "model input predictions= names"
)
SPLIT_IS_LAKANAS = (
    "split= names column {name}, which Lakana adds to the rows; split by the entity's own key "
    "column, or rename Lakana's with lakana.prediction_columns({role}=...)"
)
# jscpd:ignore-end

PREDICTION_KEY_NEEDS_POINTER = (
    '`{table}` {verb} on ({key}) and holds a row per pointer; add "{column}" to key.'
)
"""A merge or a history write of a shadowing asset whose key cannot tell the pointers apart."""
PREDICTION_COLUMN_CLASH = (
    "predictions: Lakana adds the column `{column}`, which the asset also declares as {what}; "
    "rename Lakana's with lakana.prediction_columns({role}=...)."
)
"""A column Lakana adds that the asset declares as one it computes."""


def dotted(name: object) -> bool:
    """Say whether a name is a dotted name of two or more parts, as the SDK's checks do.

    Parameters
    ----------
    name
        The name as given; untrusted, of any type.

    Returns
    -------
    bool
        True for a string with no character `unsafe_identifier` refuses, of two or more parts,
        none of them blank, none holding ``/``, a NUL byte or the unit separator.
    """
    if not isinstance(name, str) or unsafe_identifier(name):
        return False
    parts = name.split(".")
    return len(parts) >= 2 and all(
        part.strip() and not any(c in part for c in ("\x00", "\x1f", "/")) for part in parts
    )


def said(value: object) -> str:
    """Show a refused value in a message, as `lakana.assets` does.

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


def _number_shown(value: object) -> str:
    """Show a refused number without failing on a huge one, as `lakana.assets` does.

    Parameters
    ----------
    value
        The literal given.

    Returns
    -------
    str
        Its `repr`, or "a number too large to show" for an integer of more than 64 bits.
    """
    if isinstance(value, int) and value.bit_length() > 64:
        return "a number too large to show"
    return repr(value)


def pointer_problem(argument: str, value: object) -> str | None:
    """Judge one pointer name of a model input.

    Parameters
    ----------
    argument
        ``act`` or ``shadow``, for the message.
    value
        The literal given.

    Returns
    -------
    str or None
        `POINTER_REFUSED`, or `None` for a pointer name.
    """
    if (
        not isinstance(value, str)
        or POINTER_PATTERN.match(value) is None
        or value in RESERVED_POINTERS
    ):
        return POINTER_REFUSED.format(argument=argument, value=said(value))
    return None


def selected(parameter: str, value: str) -> tuple[str, ModelSelector | None] | None:
    """Split an input name into the name and the version or pointer it selects.

    Parameters
    ----------
    parameter
        The input's parameter.
    value
        The input's name, perhaps ending in ``@<number>`` or ``@<pointer>``.

    Returns
    -------
    tuple or None
        The plain name and its selector (`None` without ``@``); `None` for an ``@`` followed by
        neither a version number from 1 to 2147483647 nor a pointer name, or after a name that
        is not dotted (`SELECTOR_REFUSED`).
    """
    if "@" not in value:
        return value, None
    match = _SELECTOR.match(value)
    if match is None or not dotted(match["name"]):
        return None
    name, chosen = match["name"], match["selector"]
    if _VERSION_NUMBER.match(chosen) and int(chosen) <= MAX_SELECTED_VERSION:
        return name, ModelSelector(parameter, version=int(chosen))
    if pointer_problem("act", chosen) is None:
        return name, ModelSelector(parameter, act=chosen)
    return None


def model_input_problem(
    name: object, act: object, version: object, shadow: object, split: object = ()
) -> str | None:
    """Apply the checks of `lakana.model_input`, in its order and with its words.

    Parameters
    ----------
    name
        The model's name, as written.
    act
        ``act=``, as written.
    version
        ``version=``, as written.
    shadow
        ``shadow=``, as written.
    split
        ``split=``, as written.

    Returns
    -------
    str or None
        The first refusal, or `None`.
    """
    if not dotted(name) or "@" in str(name):
        return MODEL_INPUT_NAME
    if act is not None and version is not None:
        return ACT_AND_VERSION
    if act is not None:
        problem = pointer_problem("act", act)
        if problem is not None:
            return problem
    if version is not None and (
        isinstance(version, bool)
        or not isinstance(version, int)
        or not 1 <= version <= MAX_SELECTED_VERSION
    ):
        return VERSION_REFUSED.format(value=_number_shown(version))
    if not isinstance(shadow, (list, tuple)):
        return SHADOW_SHAPE
    if shadow and act is None:
        return SHADOW_NEEDS_ACT
    if len(shadow) > MAX_SHADOWS:
        return TOO_MANY_SHADOWS.format(count=len(shadow))
    seen = {act}
    for pointer in shadow:
        problem = pointer_problem("shadow", pointer)
        if problem is not None:
            return problem
        if pointer in seen:
            return POINTER_TWICE.format(name=said(pointer))
        seen.add(pointer)
    return _split_problem(act, split)


# jscpd:ignore-start
# `lakana.assets._split_problem` has the same checks.
def _split_problem(act: object, split: object) -> str | None:
    """Apply the checks of ``split=``, after those of the pointers.

    Parameters
    ----------
    act
        ``act=``, as written.
    split
        ``split=``, as written.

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
            return SPLIT_COLUMN.format(value=said(column))
        if unsafe_identifier(column):
            return f"split= {IDENTIFIER_MESSAGE}"
        if column in seen:
            return SPLIT_TWICE.format(name=said(column))
        seen.add(column)
    return None


# jscpd:ignore-end


# jscpd:ignore-start
# `lakana.assets.prediction_columns_problem` has the same checks: the SDK may not import core,
# and `test_discovery_harness_parity` runs both sides.
def prediction_columns_problem(columns: Mapping[str, object], model: object) -> str | None:
    """Apply the checks of `lakana.prediction_columns`, in its order and with its words.

    Parameters
    ----------
    columns
        ``version``, ``pointer``, ``act``, ``scored_at``, ``test`` and ``group`` to the name
        written, in that order.
    model
        ``model=``, as written.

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
            return PREDICTION_NAME.format(argument=argument, value=said(name))
        if unsafe_identifier(name):
            return f"{argument}= {IDENTIFIER_MESSAGE}"
        if name in seen:
            return PREDICTION_SAME.format(name=said(name))
        seen.add(name)
    if not seen:
        return PREDICTION_NONE
    if model is not None and (not isinstance(model, str) or not model.isidentifier()):
        return PREDICTION_MODEL.format(value=said(model))
    return None


# jscpd:ignore-end


def predictions_problem(
    predictions: PredictionsDecl | None,
    inputs: Sequence[str],
    selectors: Sequence[ModelSelector],
) -> str | None:
    """Judge `predictions=` against the model inputs the code declares, as `lakana.asset` does.

    Parameters
    ----------
    predictions
        The asset's `predictions=`, read.
    inputs
        Every parameter `inputs=` names.
    selectors
        The inputs written with ``@`` or `lakana.model_input`, in parameter order.

    Returns
    -------
    str or None
        The first refusal, or `None`.
    """
    model = None if predictions is None else predictions.model
    if predictions is not None and model is not None and model not in inputs:
        return PREDICTIONS_NOT_AN_INPUT.format(value=said(model))
    if predictions is not None and model is None and len(selectors) > 1:
        return PREDICTIONS_WHICH.format(count=len(selectors))
    for selector in selectors:
        if not selector.shadow:
            continue
        if predictions is None or None in (
            predictions.version,
            predictions.pointer,
            predictions.act,
        ):
            return SHADOW_NEEDS_COLUMNS.format(
                parameter=selector.parameter, pointers=", ".join(selector.shadow)
            )
        if model not in (None, selector.parameter):
            return SHADOW_NOT_PREDICTED.format(parameter=selector.parameter, model=model)
    for selector in selectors:
        problem = _split_columns_problem(predictions, selector.parameter, selector.split)
        if problem is not None:
            return problem
    return None


# jscpd:ignore-start
# `lakana.assets.split_problem` has the same checks.
def _split_columns_problem(
    predictions: PredictionsDecl | None, parameter: str, split: Sequence[str]
) -> str | None:
    """Judge one model input's ``split=`` against `predictions=`, as `lakana.asset` does.

    Parameters
    ----------
    predictions
        The asset's `predictions=`, read.
    parameter
        The model input's parameter.
    split
        Its ``split=``, checked.

    Returns
    -------
    str or None
        `SPLIT_NEEDS_COLUMNS`, `SPLIT_NOT_PREDICTED` or `SPLIT_IS_LAKANAS`, else `None`.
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
            return SPLIT_IS_LAKANAS.format(name=said(column), role=lakanas[column.casefold()])
    return None


# jscpd:ignore-end


def prediction_rule_issues(asset: ParsedAsset) -> list[str]:
    """Refuse what only the whole asset shows of its prediction columns.

    A key that cannot tell shadow rows apart, and a column Lakana adds that the asset declares
    as one it computes.

    Parameters
    ----------
    asset
        A parsed Python asset.

    Returns
    -------
    list of str
        `PREDICTION_KEY_NEEDS_POINTER` for a merge or a history write that shadows without
        Lakana's pointer column in its key, and `PREDICTION_COLUMN_CLASH` per Lakana column that
        is also a measure or a reference's column.
    """
    predictions = asset.predictions
    if predictions is None:
        return []
    problems: list[str] = []
    write, key, _ = normalized_write(asset.metadata)
    shadows = any(selector.shadow for selector in asset.model_selectors)
    if shadows and write in ("merge", "history") and predictions.pointer not in key:
        problems.append(
            PREDICTION_KEY_NEEDS_POINTER.format(
                table=asset.table,
                verb="merges" if write == "merge" else "keeps the history of its rows",
                key=", ".join(key),
                column=predictions.pointer,
            )
        )
    # DuckDB folds names to one case, so `Act` and `act` are one column.
    measures = {name.casefold() for name in asset.metadata.measures}
    references = {name.casefold() for name in asset.metadata.references}
    for role, column in predictions.names(split=predicted_split(asset)).items():
        if column.casefold() in measures:
            what = "a measure"
        elif column.casefold() in references:
            what = "a reference"
        else:
            continue
        problems.append(PREDICTION_COLUMN_CLASH.format(column=column, what=what, role=role))
    return problems


SELECTOR_NOT_A_MODEL = (
    "Input `{parameter}` reads pointer `{pointer}` of `{name}`, which is not a model, or you may "
    "not read it; only a model has pointers: name a model, or ask for READ_TABLE on it."
)
MODEL_INPUT_NOT_A_MODEL = (
    "Input `{parameter}` declares `{name}` with lakana.model_input(), which is not a model, or "
    "you may not read it; read it as a plain input, or ask for READ_TABLE on it."
)
POINTER_NOT_SET = (
    "{asset}: input `{parameter}` acts on pointer `{pointer}` of `{model}`, which {environment} "
    "does not set; its runs fail until the pointer is set under "
    "environments.{environment}.models.pointers in the lakana.yaml of the repository that trains "
    "the model."
)
"""The deploy's warning for an acted-on pointer the environment does not set [D3]."""
SHADOW_NOT_SET = (
    "{asset}: input `{parameter}` shadows pointer `{pointer}` of `{model}`, which {environment} "
    "does not set; its runs score without it until it is set."
)
"""The deploy's warning for a shadow pointer the environment does not set [D3]."""
LATEST_WITH_CHAMPION = (
    "{asset}: input `{parameter}` reads the latest version of `{model}`, but `{environment}` "
    'names a champion; write "{model}@champion" to score with it.'
)
"""The deploy's warning for a plain model input when the environment names a champion [D2]."""
AB_TEST_NOT_JOINED = (
    "{asset}: input `{parameter}` acts on `{pointer}` of `{model}`, where {environment} runs A/B "
    "test `{test}`; add split=[<key columns>] to take part."
)
"""The deploy's warning for a model input that acts on a pointer of a model with a standing A/B
test but takes no part in it (ab_test_not_joined) [D2]. It names the asset: several assets of
one project may act on the model (#1073)."""
PREDICTIONS_NOT_A_MODEL = (
    "predictions: input `{parameter}` reads `{name}`, which is not a model, or you may not read "
    "it; name the model input the rows come from with lakana.prediction_columns(model=...)."
)
PREDICTIONS_NEED_A_MODEL = (
    "predictions: the asset reads no model, and Lakana adds these columns to the rows a model "
    'scores; name a model in inputs, such as {"model": "gold.churn_model@champion"}, or remove '
    "predictions=."
)


def _predictions_issues(asset: ParsedAsset, models: Collection[str]) -> list[str]:
    """Judge `predictions=` against which inputs are models.

    Parameters
    ----------
    asset
        A parsed Python asset with `predictions`.
    models
        Every model the project may read.

    Returns
    -------
    list of str
        `PREDICTIONS_NOT_A_MODEL` for a ``model=`` that reads no model, `PREDICTIONS_NEED_A_MODEL`
        for an asset that reads none, `PREDICTIONS_WHICH` when ``model=`` is left out and it reads
        several, else nothing.
    """
    predictions = cast("PredictionsDecl", asset.predictions)
    inputs = dict(asset.inputs)
    if predictions.model is not None:
        name = inputs.get(predictions.model)
        if name is None or name in models:
            return []  # the parser refused a parameter that is no table input
        return [PREDICTIONS_NOT_A_MODEL.format(parameter=predictions.model, name=name)]
    read = [parameter for parameter, name in asset.inputs if name in models]
    if not read:
        return [PREDICTIONS_NEED_A_MODEL]
    if len(read) > 1:
        return [PREDICTIONS_WHICH.format(count=len(read))]
    return []


def selector_issues(
    assets: Sequence[ParsedAsset],
    *,
    environment: str,
    models: Collection[str],
    pointers_of: Callable[[str], Mapping[str, int]],
    version_live: Callable[[str, int], bool],
    test_of: Callable[[str], str | None] = lambda _: None,
) -> tuple[list[ProjectIssue], list[dict[str, object]]]:
    """Check each model input's selector and each `predictions=` against the environment.

    Parameters
    ----------
    assets
        The parsed assets.
    environment
        The environment's name.
    models
        Every model the project may read: its own model assets and the deploy's
        `model_inputs`, each one the deployer may read.
    pointers_of
        A model's pointers in the environment as they stand after this deploy: those of this
        deploy's `lakana.yaml` for a model the project trains, else those that stand.
    version_live
        Whether a model has this live model version in the environment.
    test_of
        The name of the model's A/B test that will stand in the environment after this deploy;
        `None` for none.

    Returns
    -------
    tuple
        One issue per refused selector or `predictions=` (`PIN_NOT_A_MODEL`, `PIN_MISSING`,
        `SELECTOR_NOT_A_MODEL`, `MODEL_INPUT_NOT_A_MODEL`, the `predictions` texts and
        `prediction_rule_issues`; `PIN_MISSING` targets the model, and a reader of the failed
        deploy who may not read it is shown `PIN_NOT_A_MODEL` instead), and one warning per
        pointer the environment does not set (`POINTER_NOT_SET`, `SHADOW_NOT_SET`), per plain
        model input when the environment names a champion (`LATEST_WITH_CHAMPION`) and per
        model input that acts on a pointer of a model with a standing A/B test without
        ``split=`` (`AB_TEST_NOT_JOINED`). Each warning names the model and the asset, and is
        stored as ``{"warning", "tables": [model, asset]}``, so it is shown only to a reader of
        both (and to the deployer).
    """
    issues: list[ProjectIssue] = []
    warnings: list[dict[str, object]] = []
    for asset in sorted(assets, key=lambda a: a.path):
        if asset.kind != "python":
            continue
        line = asset.block_line or asset.body_line
        said_plainly = prediction_rule_issues(asset)
        if asset.predictions is not None:
            said_plainly += _predictions_issues(asset, models)
        problems = [Refusal(message) for message in said_plainly]
        selectors = {selector.parameter: selector for selector in asset.model_selectors}
        for parameter, name in asset.inputs:
            selector = selectors.get(parameter)
            said = {"parameter": parameter, "name": name, "model": name}
            if name not in models:
                if selector is None:
                    continue
                if selector.version is not None:
                    problems.append(
                        Refusal(PIN_NOT_A_MODEL.format(**said, version=selector.version))
                    )
                elif selector.act is not None:
                    problems.append(
                        Refusal(SELECTOR_NOT_A_MODEL.format(**said, pointer=selector.act))
                    )
                else:
                    problems.append(Refusal(MODEL_INPUT_NOT_A_MODEL.format(**said)))
                continue
            standing = pointers_of(name)
            if selector is not None and selector.version is not None:
                if not version_live(name, selector.version):
                    # It tells that the input is a model: others read the refusal a pin on
                    # what is not one gets (#1049).
                    text = fill_message(
                        PIN_MISSING, **said, version=selector.version, environment=environment
                    )
                    withheld = PIN_NOT_A_MODEL.format(**said, version=selector.version)
                    problems.append(Refusal(text, (name,), withheld))
                continue
            if selector is None or selector.act is None:
                if "champion" in standing:
                    text = LATEST_WITH_CHAMPION.format(
                        **said, asset=asset.table, environment=environment
                    )
                    # It names the asset too: shown only to a reader of both (#1089).
                    warnings.append({"warning": text, "tables": [name, asset.table]})
                continue
            for pointer in selector.pointers():
                if pointer in standing:
                    continue
                template = POINTER_NOT_SET if pointer == selector.act else SHADOW_NOT_SET
                text = template.format(
                    **said, asset=asset.table, pointer=pointer, environment=environment
                )
                warnings.append({"warning": text, "tables": [name, asset.table]})
            test = test_of(name)
            if test is not None and not selector.split:
                text = AB_TEST_NOT_JOINED.format(
                    **said,
                    asset=asset.table,
                    pointer=selector.act,
                    environment=environment,
                    test=test,
                )
                # It names the asset too: a reader of the model alone is not shown it.
                warnings.append({"warning": text, "tables": [name, asset.table]})
        issues.extend(
            ProjectIssue(
                asset.path, line, told.message, targets=told.targets, withheld=told.withheld
            )
            for told in problems
        )
    return issues, warnings
