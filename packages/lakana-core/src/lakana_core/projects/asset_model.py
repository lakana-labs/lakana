"""The parsed form of one asset, SQL or Python: what DAG validation and the manifest read."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from lakana_core.bounds import MAX_INT32
from lakana_core.errors import ValidationError
from lakana_core.identifiers import shown
from lakana_core.projects.history_columns import added_columns, valid_from_key_message
from lakana_core.projects.measures import measure_issues
from lakana_core.projects.project_config import IDENTIFIER_MESSAGE, unsafe_identifier
from lakana_core.projects.vocabulary import MODEL_KINDS, WRITE_CHOICES

if TYPE_CHECKING:
    from lakana_core.projects.frontmatter import AssetMetadata

MAX_KEEP_VERSIONS = MAX_INT32
"""The largest `keep_versions` read from a manifest; a larger value reads as "keep all".

Public so that the deploy check of a later task refuses the same values. Defined here,
not in `manifest`, because discovery needs it and `manifest` imports discovery's package.
"""


DECIMALS_MODES = ("float", "exact")
"""The values of the decorator's `decimals`; `lakana.assets.DECIMALS_MODES` is the same (a
parity test pins both). Here for the same reason as `MAX_KEEP_VERSIONS`."""

MAX_CONNECTIONS = 16
"""The most connections one asset declares: each takes a relay port of the task.
`lakana.assets.MAX_CONNECTIONS` is the same (a parity test pins both)."""

DEFAULT_DECIMALS = "float"
"""What an asset without the option, and a manifest entry without the key, means."""

MAX_FEATURE_NAMES = 100
"""The most names one training set's `features` lists. `lakana.assets.MAX_FEATURE_NAMES` is the
same (a parity test pins both)."""

MAX_FEATURE_TABLES = 16
"""The most distinct feature tables one training set joins (each is a join).
`lakana.assets.MAX_FEATURE_TABLES` is the same (a parity test pins both)."""

VERSIONED_OUTPUTS = frozenset({"artifact", "model"})
"""What a Python asset produces when it adds versions to an artifact: a model is an artifact whose
versions carry a training record, and every rule of an artifact asset holds for it."""


def stores_artifact(output: str) -> bool:
    """Say whether an asset's `output` stores versions of an artifact rather than a table.

    Parameters
    ----------
    output
        ``table``, ``artifact`` or ``model``.

    Returns
    -------
    bool
        `True` for ``artifact`` and ``model``: every rule of an artifact asset applies.
    """
    return output in VERSIONED_OUTPUTS


PARAMS_SUFFIX = "__params"
"""What the name of the table of a model's params adds to the model's name."""

METRICS_SUFFIX = "__metrics"
"""What the name of the table of a model's metrics adds to the model's name."""


TRACKING_OF_PROPERTY = "lakana.tracking-of"
"""The property the model commit sets on a table it creates for a model: the model's artifact id.

A ``lakana.*`` property is Lakana's own: no table is created with one through a route, and no
commit sets or removes one, so the mark cannot be forged."""


def tracking_names(model: str) -> tuple[str, str]:
    """Name the two tables Lakana writes a model's params and metrics to.

    They live in the model's namespace, so a grant on the namespace covers them as it covers
    the model; a grant on the model alone does not.

    Parameters
    ----------
    model
        The model's dotted name.

    Returns
    -------
    tuple of str
        ``<model>__params`` and ``<model>__metrics``.
    """
    return f"{model}{PARAMS_SUFFIX}", f"{model}{METRICS_SUFFIX}"


def require_model_kind(value: str) -> None:
    """Refuse a model kind a reader asks for that no header can declare.

    The one place the text lives: the table listing's `model_kind` filter and search's kind
    filter both call it.

    Parameters
    ----------
    value
        The kind asked for; untrusted.

    Raises
    ------
    ValidationError
        If `value` is not one of `MODEL_KINDS`; the message lists them and repeats the value.
    """
    if value not in MODEL_KINDS:
        raise ValidationError(
            f"model_kind must be one of {', '.join(MODEL_KINDS)}; got '{shown(value)}'"
        )


CHECK_FAMILIES = ("key", "references", "measures")
"""The generated checks an asset's `checks:` may set the failure mode of."""

CHECK_MODES = ("block", "keep", "warn")
"""What a failed check does; `lakana_core.projects.checks.ON_FAILURE` is this tuple."""

KEY_NONE = "none"
"""`key: none`: the explicit statement that no columns identify a row."""

MAX_KEY_COLUMNS = 8
"""The most columns a key lists; `lakana.assets` repeats the number, as it may not import core."""

MAX_GRAIN_CHARS = 300
"""The longest `grain:`, in characters."""

APPEND_NEEDS_WATERMARK = (
    "`write: append` needs `watermark:` — the column whose largest value the next run starts after"
)
MERGE_NEEDS_KEY = "`write: merge` needs `key:` — the columns that identify a row"
VIEW_TAKES_NO_WRITE = "`materialize: view` cannot take `write:`"
USE_ONE_SPELLING = "use one: `write: append` with `watermark:` replaces `materialize: incremental`"
EVOLVE_NEEDS_REPLACE_OR_APPEND = (
    "`evolve_schema` works with `write: replace` (the default) and `write: append` only"
)
"""A SQL table asset evolves its schema when it replaces or appends to its table (#405): a merge
and a history write keep the table's columns."""
VIEW_TAKES_NO_EVOLVE = (
    "`materialize: view` cannot take `evolve_schema`; a view always has the columns its SELECT "
    "returns"
)
EVOLVE_NEEDS_REPLACE = (
    'evolve_schema=True works with write="replace" (the default) only; remove evolve_schema, '
    "or replace the table instead of appending, merging or keeping its history"
)
"""A Python asset evolves its schema only when it replaces its table: its upload of an append,
a merge or a history write cannot change the schema."""
REPLACE_TAKES_NO_WATERMARK = (
    "`write: replace` takes no `watermark:`; to add only new rows use `write: append`"
)
MERGE_KEY_NONE = (
    "`write: merge` needs key columns; `key: none` says that no columns identify a row, so "
    "there is nothing to merge on"
)
HISTORY_NEEDS_DIMENSION = (
    "`write: history` keeps the versions of a dimension's or a feature table's rows; declare "
    "`kind: dimension` or `kind: feature`, with `grain:` and `key:`"
)
TIME_KINDS = ("fact", "feature")
"""The kinds that may declare `time:`: a feature table needs it (or `write: history`), a fact
may say when each row happened."""
HISTORY_KINDS = ("dimension", "feature")
"""The kinds that may keep their rows' versions with `write: history`."""
FEATURE_NEEDS_TIME = (
    "Asset `{table}` is a feature table and needs its time: `time: <column>` names the column "
    "from which each row's values hold, or `write: history` keeps versions whose `valid_from` "
    "and `valid_to` are the time."
)
FEATURE_KEY_NONE = (
    "Asset `{table}` is a feature table and needs `key:`, the columns that name the entity each "
    "value is about (such as `customer_id`); `key: none` is not allowed for a feature table."
)
FEATURE_NEEDS_KEY = (
    "Asset `{table}` is a feature table and needs `key:`, the columns that name the entity each "
    "value is about (such as `customer_id`)."
)
"""A feature table without `key:`; unlike the other kinds' text it offers no `key: none`, which
a feature table refuses (`FEATURE_KEY_NONE`)."""
TIME_NEEDS_KIND = (
    "`time:` is for a feature table or a fact; declare `kind: feature` or `kind: fact`, or "
    "remove `time:`"
)
TIME_WITH_HISTORY = (
    "`time:` says from when a feature row's values hold; with `write: history` the versions' "
    "`valid_from` and `valid_to` say that. Remove `time:`."
)
TIME_IN_KEY = (
    "`time:` column `{time}` is also in `key:`; for a feature table `key:` names the entity "
    "alone (such as `customer_id`) and `time:` the moment. Remove `{time}` from `key:`."
)
FEATURE_NO_MERGE = (
    "`write: merge` merges on `key:` alone, which would overwrite a feature table's earlier "
    "values; use `write: append` with `watermark: {time}`, or `write: replace`"
)
HISTORY_TAKES_NO_WATERMARK = (
    "`write: history` takes no `watermark:`; its SELECT returns the current state of every row, "
    "and each run compares it with the open versions"
)
VALID_FROM_NEEDS_HISTORY = "`valid_from:` works with `write: history` only"
CLOSE_MISSING_NEEDS_HISTORY = "`close_missing:` works with `write: history` only"
KEY_NONE_NEEDS_KIND = (
    "`key: none` is for a fact or a wide table whose rows no columns identify; declare "
    "`kind: fact` or `kind: wide`, or remove `key: none`"
)
_NEEDS_GRAIN = (
    "Asset `{table}` is {article} and needs `grain:`: say in one sentence what one row is."
)
_NEEDS_KEY = (
    "Asset `{table}` is {article} and needs `key:`: list the columns that identify one row "
    "(usually the grain's columns), or write `key: none` and say in `grain` why no columns are "
    "unique."
)
_DIMENSION_KEY = (
    "Asset `{table}` is a dimension and needs `key:`; `key: none` is not allowed for a "
    "dimension, because nothing could refer to it."
)
_ARTICLE = {
    "fact": "a fact",
    "dimension": "a dimension",
    "wide": "a wide table",
    "feature": "a feature table",
}
_FAMILY_UNUSED = (
    "`checks: {family}` sets how the {what} checks fail, but the asset declares no `{field}:`; "
    "declare `{field}:`, or remove `checks: {family}`"
)
EMPTY_KEY_COLUMN = "a key column must not be empty; write the name of a column of the asset"
KEY_COLUMN_MESSAGE = f"a key column {IDENTIFIER_MESSAGE}"
WATERMARK_MESSAGE = f"watermark {IDENTIFIER_MESSAGE}"


@dataclass(frozen=True)
class ResolvedReference:
    """One declared reference, with its target resolved.

    Parameters
    ----------
    column
        The referencing column of the asset.
    target
        The dotted name of the table it points at.
    target_column
        The column of the target it must match: the named one (long form), or the target's
        single key column (short form).
    at
        The referencing table's time column (`at:`) for a target that keeps history; `None`
        otherwise.
    """

    column: str
    target: str
    target_column: str
    at: str | None = None


def key_columns(key: Sequence[str] | str) -> tuple[str, ...]:
    """Read a declared key as its columns.

    Parameters
    ----------
    key
        A tuple of columns, or `KEY_NONE`.

    Returns
    -------
    tuple of str
        The columns; empty for `KEY_NONE` and for no key.
    """
    return () if isinstance(key, str) else tuple(key)


def history_columns_issue(column: str) -> str:
    """Refuse a header text for a column `write: history` adds and describes itself.

    Parameters
    ----------
    column
        The column, as `columns:` spells it.

    Returns
    -------
    str
        The message.
    """
    return (
        f"`columns: {column}`: `write: history` adds this column and describes it itself; remove "
        "it from `columns:`"
    )


def _unstored_valid_from_issues(metadata: AssetMetadata) -> list[str]:
    """Refuse a `columns:` text or a `references:` entry for a history asset's `valid_from:` column.

    The column is not stored: its value becomes each version's `valid_from`, so a text would
    describe a column the table does not have, and a reference check could never read it.

    Parameters
    ----------
    metadata
        The merged metadata of an asset with `write: history`.

    Returns
    -------
    list of str
        One message per field that names the column; empty without `valid_from:`.
    """
    column = metadata.valid_from
    if column is None:
        return []
    what = (
        f"`{column}` is the `valid_from:` column, which `write: history` does not store (its "
        "value becomes each version's `valid_from`"
    )
    issues: list[str] = []
    if column in metadata.columns:
        issues.append(
            f"`columns: {column}`: {what}, which Lakana describes itself); remove it from "
            "`columns:`"
        )
    if column in metadata.references:
        issues.append(
            f"`references: {column}`: {what}), so no check can read it; remove it from "
            "`references:`"
        )
    return issues


def _time_issues(metadata: AssetMetadata, *, table: str) -> list[str]:
    """Check a feature table's time and key, and `time:` on any kind.

    Parameters
    ----------
    metadata
        The asset's merged metadata.
    table
        Its dotted table name, for the messages.

    Returns
    -------
    list of str
        In this order: a feature table without `time:` or `write: history`, a feature table's
        `key: none`, `time:` on a kind outside `TIME_KINDS`, a feature table's `time:` with
        `write: history`, in its key, or with `write: merge`; empty when they agree.
    """
    kind, time, write = metadata.kind, metadata.time, metadata.write
    feature = kind == "feature"
    issues: list[str] = []
    if feature and time is None and write != "history":
        issues.append(FEATURE_NEEDS_TIME.format(table=table))
    if feature and metadata.key == KEY_NONE:
        issues.append(FEATURE_KEY_NONE.format(table=table))
    if time is None:
        return issues
    if kind not in TIME_KINDS:
        issues.append(TIME_NEEDS_KIND)
    if feature and write == "history":
        issues.append(TIME_WITH_HISTORY)
    if feature and time.casefold() in {c.casefold() for c in key_columns(metadata.key)}:
        issues.append(TIME_IN_KEY.format(time=time))
    if feature and write == "merge":
        issues.append(FEATURE_NO_MERGE.format(time=time))
    return issues


def model_issues(metadata: AssetMetadata, *, table: str) -> list[str]:
    """Check an asset's model fields against the rules of its kind.

    Parameters
    ----------
    metadata
        The asset's merged metadata.
    table
        Its dotted table name, for the messages.

    Returns
    -------
    list of str
        The spec's fixed texts for a missing grain or key, a dimension's `key: none`, a
        `key: none` without a kind that allows it, `_time_issues`' texts, `write: history` on a
        kind outside `HISTORY_KINDS`, a `columns:` text for a column history adds, a `columns:`
        text or a `references:` entry for its unstored `valid_from:` column, a `checks:` family
        the asset has nothing for, and `measure_issues`' texts; empty when the fields agree.
    """
    kind, key = metadata.kind, metadata.key
    issues: list[str] = []
    if kind in _ARTICLE and not metadata.grain:
        issues.append(_NEEDS_GRAIN.format(table=table, article=_ARTICLE[kind]))
    if kind == "dimension" and key == KEY_NONE:
        issues.append(_DIMENSION_KEY.format(table=table))
    elif kind == "feature" and not key:
        issues.append(FEATURE_NEEDS_KEY.format(table=table))
    elif kind in _ARTICLE and not key:
        issues.append(_NEEDS_KEY.format(table=table, article=_ARTICLE[kind]))
    elif key == KEY_NONE and kind not in ("fact", "wide", "feature"):
        issues.append(KEY_NONE_NEEDS_KIND)
    issues.extend(_time_issues(metadata, table=table))
    if "key" in metadata.checks and not key_columns(key):
        issues.append(_FAMILY_UNUSED.format(family="key", what="key", field="key"))
    if "references" in metadata.checks and not metadata.references:
        issues.append(
            _FAMILY_UNUSED.format(family="references", what="reference", field="references")
        )
    if "measures" in metadata.checks and not metadata.measures:
        issues.append(_FAMILY_UNUSED.format(family="measures", what="measure", field="measures"))
    if metadata.write == "history":
        if kind not in HISTORY_KINDS:
            issues.append(HISTORY_NEEDS_DIMENSION)
        reserved = {name.casefold() for name in added_columns(table)}
        issues.extend(
            history_columns_issue(name)
            for name in sorted(metadata.columns)
            if name.casefold() in reserved
        )
        issues.extend(_unstored_valid_from_issues(metadata))
    issues.extend(measure_issues(kind, key, metadata.measures, table=table))
    return issues


def write_choice_message(write: str) -> str:
    """Say that a `write` value is not one of `WRITE_CHOICES`.

    Parameters
    ----------
    write
        The value the file gave, already made safe to show.

    Returns
    -------
    str
        The message, naming the choices and the value.
    """
    return f"write must be one of {', '.join(WRITE_CHOICES)}; got '{write}'"


def key_issues(key: Sequence[str] | str) -> list[str]:
    """Check the columns of a key on their own.

    Parameters
    ----------
    key
        The key columns as given, or `KEY_NONE`.

    Returns
    -------
    list of str
        One message for a column with an unsafe character (the first), one for an empty column,
        one per column listed twice, and one for more than `MAX_KEY_COLUMNS` columns, a merge
        key's included (its generated checks partition by every column); empty when the key is
        fine.
    """
    if key == KEY_NONE:
        return []
    issues = [KEY_COLUMN_MESSAGE] if any(unsafe_identifier(column) for column in key) else []
    if any(not column for column in key):
        issues.append(EMPTY_KEY_COLUMN)
    seen: set[str] = set()
    for column in key:
        if column in seen and column and not unsafe_identifier(column):
            issues.append(f"key column `{column}` is listed twice")
        seen.add(column)
    if len(key) > MAX_KEY_COLUMNS:
        issues.append(
            f"a key has at most {MAX_KEY_COLUMNS} columns, and `key:` lists {len(key)}; shorten "
            "it to the columns that identify one row"
        )
    return issues


def write_rule_issues(
    write: str | None,
    key: Sequence[str] | str,
    watermark: str | None,
    *,
    materialize: str | None,
    evolve_schema: bool | None,
    valid_from: str | None = None,
    close_missing: bool | None = None,
) -> list[str]:
    """Check an asset's write model against itself, for a SQL block and a decorator alike.

    The values themselves (a `write` outside `WRITE_CHOICES`, an unsafe or repeated column) are
    checked where they are read; this checks how they go together.

    Parameters
    ----------
    write
        ``replace``, ``append``, ``merge``, ``history``, or `None` when the asset does not say.
    key
        The key columns, `KEY_NONE`, or empty when not given.
    watermark
        The watermark column, or `None`.
    materialize
        The asset's merged `materialize`.
    evolve_schema
        The asset's `evolve_schema`, or `None` when not given.
    valid_from
        The asset's `valid_from`, or `None` when not given.
    close_missing
        The asset's `close_missing`, or `None` when not given.

    Returns
    -------
    list of str
        The messages; empty when the model is consistent.
    """
    key_none = key == KEY_NONE
    columns = key_columns(key)
    history_only: list[str] = []
    if write != "history":
        if valid_from is not None:
            history_only.append(VALID_FROM_NEEDS_HISTORY)
        if close_missing is not None:
            history_only.append(CLOSE_MISSING_NEEDS_HISTORY)
    issues: list[str] = []
    if materialize == "view":
        if write is not None:
            issues.append(VIEW_TAKES_NO_WRITE)
        if evolve_schema is not None:
            issues.append(VIEW_TAKES_NO_EVOLVE)
        return [*issues, *history_only]
    if materialize == "incremental":
        if write is not None or watermark is not None:
            issues.append(USE_ONE_SPELLING)
        return [*issues, *history_only]
    mode = write or "replace"
    if mode == "append" and watermark is None:
        issues.append(APPEND_NEEDS_WATERMARK)
    if mode == "merge" and key_none:
        issues.append(MERGE_KEY_NONE)
    elif mode == "merge" and not columns:
        issues.append(MERGE_NEEDS_KEY)
    if mode == "replace" and watermark is not None:
        issues.append(REPLACE_TAKES_NO_WATERMARK)
    if mode == "history" and watermark is not None:
        issues.append(HISTORY_TAKES_NO_WATERMARK)
    if mode == "history" and valid_from is not None and valid_from in columns:
        issues.append(valid_from_key_message(valid_from))
    if evolve_schema is not None and mode not in ("replace", "append"):
        issues.append(EVOLVE_NEEDS_REPLACE_OR_APPEND)
    return [*issues, *history_only]


def normalized_write(
    metadata: AssetMetadata,
) -> tuple[str, tuple[str, ...], str | None, str | None]:
    """Read an asset's write model in the one spelling the manifest records.

    Parameters
    ----------
    metadata
        The asset's merged, consistent metadata.

    Returns
    -------
    tuple
        ``(write, key, watermark, hint)``. ``materialize: incremental`` with
        ``incremental_key: k`` is ``("append", key, k, <hint>)``, the hint saying how it is now
        written; a `write` given is returned as written with no hint; neither is
        ``("replace", key, None, None)``. `key` is the declared key's columns in every case.
    """
    if metadata.write is not None:
        return metadata.write, key_columns(metadata.key), metadata.watermark, None
    if metadata.materialize == "incremental":
        column = metadata.incremental_key
        hint = (
            f"`materialize: incremental` is now written `write: append` with "
            f"`watermark: {column}`; both work"
        )
        return "append", key_columns(metadata.key), column, hint
    return "replace", key_columns(metadata.key), None, None


def deploy_hints(assets: Sequence[ParsedAsset]) -> tuple[str, ...]:
    """Collect the hints a deploy prints about how its assets are written.

    Parameters
    ----------
    assets
        The parsed assets.

    Returns
    -------
    tuple of str
        ``<table>: <hint>`` for each asset that uses an older spelling, sorted by table.
    """
    hints = []
    for asset in sorted(assets, key=lambda asset: asset.table):
        hint = normalized_write(asset.metadata)[3]
        if hint is not None:
            hints.append(f"{asset.table}: {hint}")
    return tuple(hints)


@dataclass(frozen=True)
class TrainingSetDecl:
    """A training set a Python asset declares as an input, as the decorator wrote it.

    Parameters
    ----------
    spine
        The dotted name of the table or view with one row per example.
    features
        Feature tables (``ns.table``) and feature columns (``ns.table.column``), in the order
        given; which is which is decided when the deploy resolves them.
    time
        The spine's column that holds each row's time; `None` for the time the spine's asset
        declares.
    """

    spine: str
    features: tuple[str, ...]
    time: str | None = None


# The deploy's reading of `lakana.assets.ScoringSet`: the SDK cannot import core, and the parity
# test of `lakana-worker` keeps the two the same.
# jscpd:ignore-start
@dataclass(frozen=True)
class ScoringSetDecl:
    """A scoring set a Python asset declares as an input (`lakana.scoring_set`).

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
    # jscpd:ignore-end


@dataclass(frozen=True, kw_only=True)
class OutcomeSetDecl:
    """An outcome set a Python asset declares as an input (`lakana.outcome_set`).

    Parameters
    ----------
    spine
        The dotted name of the table or view whose rows get an outcome.
    outcome
        The dotted name of the table that holds the outcomes.
    within
        The window after each spine row's time, as written (``"30d"``); `None` in `at` mode.
    at
        The spine's column whose time an outcome row must have; `None` in `within` mode.
    key
        The entity key columns both tables have; `None` for the spine's split or declared key.
    time
        The spine's time column; `None` for its ``scored_at`` column or its declared time.
    columns
        The outcome table's columns taken, in order.
    name
        The prefix of the columns the outcome adds.
    settle
        How long after a window's end an outcome may still arrive, as written.
    """

    spine: str
    outcome: str
    within: str | None = None
    at: str | None = None
    key: tuple[str, ...] | None = None
    time: str | None = None
    columns: tuple[str, ...] = ()
    name: str = "outcome"
    settle: str = "1d"


@dataclass(frozen=True)
class ModelSelector:
    """Which versions of a model a model input reads, as its code declares them.

    Written ``"gold.churn_model@7"`` (`version`), ``"gold.churn_model@champion"`` (`act`) or
    ``lakana.model_input(name, act=..., version=..., shadow=[...])``. A plain name has none.

    Parameters
    ----------
    parameter
        The input's parameter; its plain name is in `ParsedAsset.inputs`.
    act
        The pointer whose version scores the rows to act on; `None` for none.
    version
        The version it pins; `None` for none.
    shadow
        The pointers also scored, in order; only with `act`.
    split
        The key columns that put each entity in an arm of the model's A/B test; only with
        `act`, empty when the input takes part in no test.
    """

    parameter: str
    act: str | None = None
    version: int | None = None
    shadow: tuple[str, ...] = ()
    split: tuple[str, ...] = ()

    def pointers(self) -> tuple[str, ...]:
        """Name every pointer the input reads, the acted-on one first.

        Returns
        -------
        tuple of str
            `act` and then `shadow`; empty without `act`.
        """
        return () if self.act is None else (self.act, *self.shadow)


DEFAULT_TEST_COLUMN = "ab_test"
"""The column of the A/B test's name an asset with ``split=`` gets unless it renames it, a promise
(#966); `lakana.assets` has the same."""
DEFAULT_GROUP_COLUMN = "ab_group"
"""The column of the entity's arm an asset with ``split=`` gets unless it renames it."""


# The deploy's reading of `lakana.assets.PredictionColumns`: the SDK cannot import core, and the
# parity test of `lakana-worker` keeps the two the same.
# jscpd:ignore-start
@dataclass(frozen=True)
class PredictionsDecl:
    """The columns Lakana adds to a scoring asset's rows (`lakana.prediction_columns`).

    Parameters
    ----------
    version
        The column of the model version; `None` leaves it out.
    pointer
        The column of the pointer the version was read by; `None` leaves it out.
    act
        The column that marks the rows to act on; `None` leaves it out.
    scored_at
        The column of the run's time; `None` leaves it out.
    test
        The column of the A/B test's name; `None` adds it only with ``split=`` (as
        ``ab_test``).
    group
        The column of the entity's arm; `None` adds it only with ``split=`` (as ``ab_group``).
    model
        The parameter of the model input the rows come from, as written; `None` when left out.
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
        # jscpd:ignore-end


@dataclass(frozen=True)
class BatchedDecl:
    """The one input of a Python asset that arrives in batches (`lakana.batched`).

    Parameters
    ----------
    parameter
        The input's parameter; its source is in `ParsedAsset.inputs`,
        `ParsedAsset.training_sets`, `ParsedAsset.scoring_sets` or `ParsedAsset.outcome_sets`
        as if it were not batched.
    rows
        The most rows of one batch, from `MIN_BATCH_ROWS` to `MAX_BATCH_ROWS`
        (`lakana_core.batches`).
    """

    parameter: str
    rows: int


@dataclass(frozen=True)
class ParsedAsset:
    """One asset, parsed and ready for DAG validation.

    Parameters
    ----------
    table
        Dotted table name.
    path
        Repository-relative path.
    block_line
        Line of the front-matter block (SQL) or of the decorator (Python), or `None`.
    body_line
        Line on which the SQL body starts, or of the `def` (Python).
    metadata
        Front-matter or decorator arguments merged over `lakana.yaml` defaults.
    sql
        The SQL body, stripped; empty for a Python asset.
    normalized_sql
        `sql` regenerated by sqlglot without comments, for the diff; for a
        Python asset ``python:sha256:<digest of the file>``.
    references
        Every distinct table the asset reads, sorted.
    columns
        Output column names of an explicit projection (``""`` for an
        unnamed expression), or `None` when unknown (a star, or Python).
    lineage
        Column lineage, `extract_lineage`'s shape; empty for a Python asset.
    kind
        ``sql`` or ``python``.
    inputs
        A Python asset's plain ``(parameter, table)`` pairs in parameter order; a training set
        is in `training_sets` instead.
    output
        ``table`` or, for a Python asset declared with ``output="artifact"``, ``artifact``.
    keep_versions
        An artifact asset's retention (live versions to keep); `None` keeps all.
    decimals
        ``float`` or ``exact``: how a SQL decimal reaches a Python asset's function.
    connections
        The connections of the environment a Python asset declares, in the order given.
    training_sets
        A Python asset's ``(parameter, training set)`` pairs in parameter order. Its spine is
        in `references`; its feature names are not, since ``ns.t.c`` may be a table or a column
        until the deploy resolves it.
    batched
        A Python asset's input that arrives in batches; `None` when every input arrives whole.
    yields
        Whether a Python asset's function yields its result in batches (a generator).
    scoring_sets
        A Python asset's ``(parameter, scoring set)`` pairs in parameter order. Its spine is in
        `references`; the feature tables are added once the deploy resolves them.
    model_selectors
        The model inputs written with ``@`` or `lakana.model_input`, in parameter order.
    predictions
        The columns Lakana adds to the asset's rows (`lakana.prediction_columns`); `None` for
        none.
    outcome_sets
        A Python asset's ``(parameter, outcome set)`` pairs in parameter order. Its spine and its
        outcome table are in `references`.
    """

    table: str
    path: str
    block_line: int | None
    body_line: int
    metadata: AssetMetadata
    sql: str
    normalized_sql: str
    references: tuple[str, ...]
    columns: tuple[str, ...] | None
    lineage: dict[str, list[dict[str, str]]]
    kind: str = "sql"
    inputs: tuple[tuple[str, str], ...] = ()
    output: str = "table"
    keep_versions: int | None = None
    decimals: str = DEFAULT_DECIMALS
    connections: tuple[str, ...] = ()
    training_sets: tuple[tuple[str, TrainingSetDecl], ...] = ()
    batched: BatchedDecl | None = None
    yields: bool = False
    scoring_sets: tuple[tuple[str, ScoringSetDecl], ...] = ()
    model_selectors: tuple[ModelSelector, ...] = ()
    predictions: PredictionsDecl | None = None
    outcome_sets: tuple[tuple[str, OutcomeSetDecl], ...] = ()


def predicted_split(asset: ParsedAsset) -> bool:
    """Say whether the model input a scoring asset's rows come from has ``split=``.

    Parameters
    ----------
    asset
        A parsed Python asset.

    Returns
    -------
    bool
        True when `predictions` names (or, left out, the asset has one) a model input with
        ``split=``.
    """
    if asset.predictions is None:
        return False
    model = asset.predictions.model
    return any(
        selector.split and model in (None, selector.parameter) for selector in asset.model_selectors
    )
