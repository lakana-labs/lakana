"""Resolve a Python asset's training sets against the project and the environment, at deploy.

A training set names a spine and feature names (`TrainingSetDecl`); a feature ``ns.t.c`` is the
column ``c`` of the feature table ``ns.t``, or the table itself, which only the tables decide. This
module reads each name as `split_reference` does, checks it against what a `lookup` the caller
hands in knows (the project, and the tables the deployer may read), and turns a training set that
passes into the spine, its time and one `FeatureJoin` per feature table, for
`point_in_time_sql`. It imports nothing from `deploys`.

Column names are compared case-folded, as `point_in_time_sql` and DuckDB bind them. Checks that
need a table's columns run only when its columns are known (an explicit SELECT, or the catalog);
otherwise the run checks them.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

from lakana_core.projects.asset_model import MAX_FEATURE_TABLES, ParsedAsset, TrainingSetDecl
from lakana_core.projects.history_columns import added_columns
from lakana_core.projects.issues import ProjectIssue
from lakana_core.projects.model import (
    AmbiguousReference,
    TargetInfo,
    ambiguity_text,
    split_reference,
)
from lakana_core.projects.point_in_time import FeatureJoin

OWN_PREDICTIONS = (
    "Training set `{parameter}` of `{model}` reads `{table}`, which scores with this model; a "
    "model's own predictions cannot be its features: remove `{table}` from the training set."
)
"""The refusal of a model whose training set reads a table that scores with that model."""


@dataclass(frozen=True)
class ResolvedTrainingSet:
    """One training set, resolved: what `point_in_time_sql` joins.

    Parameters
    ----------
    parameter
        The function parameter that receives it.
    spine
        The spine's dotted name.
    time
        The spine's time column: the one `time=` names, or the spine's declared `time:`.
    features
        One join per feature table, in the order the table is first named.
    """

    parameter: str
    spine: str
    time: str
    features: tuple[FeatureJoin, ...]

    def tables(self) -> tuple[str, ...]:
        """Name every table the training set reads.

        Returns
        -------
        tuple of str
            The spine and the feature tables, sorted, each once.
        """
        return tuple(sorted({self.spine, *(feature.table for feature in self.features)}))


@dataclass(frozen=True)
class _Told:
    """One problem of a training set.

    Parameters
    ----------
    message
        The message.
    targets
        The tables it says something of (empty when it says nothing a missing table would not).
    missing
        The text a missing name of it gives (`ProjectIssue.withheld` for the first problem of
        that name), or empty when there is none.
    """

    message: str
    targets: tuple[str, ...] = ()
    missing: str = ""


@dataclass
class _Table:
    """A feature table, as the training set names it.

    Parameters
    ----------
    table
        Its dotted name.
    info
        What the lookup knows of it.
    missing
        The missing text of the first name that named it.
    usable
        Whether it is a feature table the training set may join.
    whole
        Whether a name takes the whole table.
    columns
        The columns names take from it, in order, as written.
    """

    table: str
    info: TargetInfo
    missing: str
    usable: bool
    whole: bool = False
    columns: list[str] = field(default_factory=list)


def _has(columns: Sequence[str], column: str) -> bool:
    """Say whether a column is among the columns, ignoring case.

    Parameters
    ----------
    columns
        The columns.
    column
        The column.

    Returns
    -------
    bool
        Whether one of `columns` case-folds to what `column` does.
    """
    folded = column.casefold()
    return any(c.casefold() == folded for c in columns)


def _spine_missing(parameter: str, spine: str, environment: str) -> str:
    """Say that a spine is missing or unreadable, without saying which.

    Parameters
    ----------
    parameter
        The training set's parameter.
    spine
        The spine as written.
    environment
        The environment's name.

    Returns
    -------
    str
        The text.
    """
    return (
        f"Training set `{parameter}`: spine `{spine}` does not exist in environment "
        f"`{environment}`, or you may not read it; build it first, or ask for READ_TABLE on it."
    )


def _feature_missing(parameter: str, raw: str, environment: str) -> str:
    """Say that a feature name names no table the deployer may read.

    Parameters
    ----------
    parameter
        The training set's parameter.
    raw
        The feature name as written.
    environment
        The environment's name.

    Returns
    -------
    str
        The text.
    """
    return (
        f"Training set `{parameter}`: feature `{raw}` names no table in environment "
        f"`{environment}` that you may read; build it first, or ask for READ_TABLE on it."
    )


def _own_table(asset: ParsedAsset, name: str) -> bool:
    """Say whether a spine or feature name reads the asset's own table.

    Parameters
    ----------
    asset
        The asset.
    name
        The name as written: a table, or for a feature also a table and a column.

    Returns
    -------
    bool
        Whether `name` is the asset's table or a column of it.
    """
    return name == asset.table or name.rpartition(".")[0] == asset.table


def _own_output_issues(
    asset: ParsedAsset,
    parameter: str,
    declared: TrainingSetDecl,
    scorers: Mapping[str, frozenset[str]],
) -> list[str]:
    """Refuse a training set that reads the table its own asset writes, or the model's scores.

    Parameters
    ----------
    asset
        The asset.
    parameter
        The training set's parameter.
    declared
        The training set.
    scorers
        A model's dotted name → the tables whose asset reads it (a model input or a scoring
        set), in this project and one hop into other repositories' current manifests.

    Returns
    -------
    list of str
        One message when the spine or a feature reads the asset's table; for a model asset, one
        per table that scores with the model; empty otherwise.
    """
    if any(_own_table(asset, name) for name in (declared.spine, *declared.features)):
        return [
            f"Training set `{parameter}` reads `{asset.table}`, the table this asset writes; an "
            "asset's own output can be neither its spine nor its feature: remove "
            f"`{asset.table}` from the training set."
        ]
    readers = scorers.get(asset.table, frozenset()) if asset.output == "model" else frozenset()
    told: list[str] = []
    for name in (declared.spine, *declared.features):
        table = next((t for t in (name, name.rpartition(".")[0]) if t in readers), None)
        if table is not None:
            message = OWN_PREDICTIONS.format(parameter=parameter, model=asset.table, table=table)
            if message not in told:
                told.append(message)
    return told


def _spine(
    parameter: str,
    declared: TrainingSetDecl,
    lookup: Callable[[str], TargetInfo | None],
    environment: str,
) -> tuple[TargetInfo, str] | _Told:
    """Find the spine and its time column.

    Parameters
    ----------
    parameter
        The training set's parameter.
    declared
        The training set.
    lookup
        Finds a table's info.
    environment
        The environment's name.

    Returns
    -------
    tuple or _Told
        The spine's info and its time column, or the problem.
    """
    spine = declared.spine
    missing = _spine_missing(parameter, spine, environment)
    info = lookup(spine)
    if info is None:
        return _Told(missing)
    where = f"Training set `{parameter}`"
    if info.artifact:
        return _Told(
            f"{where}: `{spine}` is an artifact, not a table; name a table or a view.",
            (spine,),
            missing,
        )
    time = declared.time or info.time
    if time is None:
        return _Told(
            f"{where}: say which column of `{spine}` holds each row's time: declare `time:` in "
            'its asset, or write `lakana.training_set(..., time="<column>")`.',
            (spine,),
            missing,
        )
    if info.columns is not None and not _has(info.columns, time):
        return _Told(
            f"{where}: `{spine}` has no column `{time}`; name one of its columns in `time=`.",
            (spine,),
            missing,
        )
    return info, time


def _split_feature(
    parameter: str,
    raw: str,
    lookup: Callable[[str], TargetInfo | None],
    is_table: Callable[[str], bool],
    environment: str,
) -> tuple[str, str | None, TargetInfo] | _Told:
    """Read one feature name as a table, or as a table and a column.

    Parameters
    ----------
    parameter
        The training set's parameter.
    raw
        The feature name as written.
    lookup
        Finds a table's info.
    is_table
        Whether a dotted name is a table the training set may read.
    environment
        The environment's name.

    Returns
    -------
    tuple or _Told
        The table, the column (`None` for the whole table) and the table's info, or the problem.
    """
    missing = _feature_missing(parameter, raw, environment)
    try:
        split = split_reference(raw, is_table)
    except AmbiguousReference as exc:
        text = ambiguity_text(raw, exc, lookup, what="feature")
        if text is not None:
            return _Told(
                f"Training set `{parameter}`: feature `{raw}`: {text}", (raw, exc.prefix), missing
            )
        split = raw, None
    if split is None:
        return _Told(missing)
    table, column = split
    info = lookup(table)
    if info is None:
        return _Told(missing)
    return table, column, info


def _history_warn(asset: ParsedAsset, parameter: str, table: str, info: TargetInfo) -> str:
    """Refuse a history feature whose key checks run in `warn`, with advice that fits the case.

    Parameters
    ----------
    asset
        The asset.
    parameter
        The training set's parameter.
    table
        The history feature table.
    info
        What the lookup knows of it; its effective key-check mode is `warn`.

    Returns
    -------
    str
        The message. "Remove the setting" is advised only when the table set `warn` itself and
        the mode it would fall back to is known not to be `warn`.
    """
    could = (
        f"so overlapping versions could add rows to the training set of `{asset.table}`. Set "
        f"`checks: key: block` for `{table}`"
    )
    if info.key_checks == "warn":
        remove = info.key_checks_default not in (None, "warn")
        return (
            f"Training set `{parameter}`: the history feature `{table}` sets "
            f"`checks: key: warn`, {could}{', or remove the setting,' if remove else ''} and "
            "deploy again."
        )
    return (
        f"Training set `{parameter}`: the key checks of the history feature `{table}` run in "
        f"`warn`, its project's `checks.on_failure`, {could} and deploy again."
    )


def _table_problem(asset: ParsedAsset, parameter: str, table: str, info: TargetInfo) -> str | None:
    """Find what keeps a table from being joined as a feature table.

    Parameters
    ----------
    asset
        The asset.
    parameter
        The training set's parameter.
    table
        The table.
    info
        What the lookup knows of it.

    Returns
    -------
    str or None
        The message, or `None` when it is a feature table the training set may join.
    """
    where = f"Training set `{parameter}`"
    if info.artifact:
        return f"{where}: `{table}` is an artifact, not a table; name a table or a view."
    if info.kind != "feature" or not info.key or (info.time is None and not info.history):
        return (
            f"{where}: `{table}` is not a feature table; declare `kind: feature` with its key "
            "and time in its asset, or build a feature table from it."
        )
    if info.history and (info.key_checks or info.key_checks_default) == "warn":
        return _history_warn(asset, parameter, table, info)
    return None


def _column_problem(parameter: str, table: _Table, column: str) -> str | None:
    """Find what keeps a column from being taken from a feature table.

    Parameters
    ----------
    parameter
        The training set's parameter.
    table
        The feature table.
    column
        The column, as written.

    Returns
    -------
    str or None
        The message, or `None` when the column may be taken.
    """
    where = f"Training set `{parameter}`"
    info = table.info
    if info.columns is not None and not _has(info.columns, column):
        return f"{where}: `{table.table}` has no column `{column}`; name one of its columns."
    joined_on = (*info.key, *(() if info.time is None else (info.time,)))
    if _has(joined_on, column):
        return (
            f"{where}: `{table.table}.{column}` is its entity key or time, which the spine "
            "already holds; name a value column."
        )
    return None


def _named_again(parameter: str, table: _Table, column: str) -> str | None:
    """Refuse a column of a feature table that an earlier name took in another case.

    The same name twice is refused when the decorator is read; ``gold.f.a`` and ``gold.f.A``
    are one column too, as DuckDB binds names.

    Parameters
    ----------
    parameter
        The training set's parameter.
    table
        The feature table, with the columns taken so far.
    column
        The column, as written.

    Returns
    -------
    str or None
        The message, or `None` when no earlier name took the column.
    """
    folded = column.casefold()
    first = next((c for c in table.columns if c.casefold() == folded), None)
    if first is None:
        return None
    return (
        f"Training set `{parameter}`: `{table.table}.{first}` and `{table.table}.{column}` name "
        f"one column of `{table.table}` (names are compared ignoring case); list it once."
    )


def _taken(table: _Table) -> tuple[str, ...]:
    """Name the columns a feature table adds to the result, as far as they are known.

    Parameters
    ----------
    table
        The feature table.

    Returns
    -------
    tuple of str
        The named columns; for a whole table, its known columns but its key, its time and a
        history table's added columns (empty when its columns are not known).
    """
    if not table.whole:
        return tuple(table.columns)
    info = table.info
    left_out = (*info.key, *(added_columns(table.table) if info.history else (info.time or "",)))
    return tuple(c for c in info.columns or () if not _has(left_out, c))


def _joined_problems(
    parameter: str, spine: str, spine_info: TargetInfo, time: str, tables: Sequence[_Table]
) -> list[_Told]:
    """Check the feature tables against the spine and against each other.

    Parameters
    ----------
    parameter
        The training set's parameter.
    spine
        The spine's dotted name.
    spine_info
        What the lookup knows of the spine.
    time
        The spine's time column.
    tables
        The usable feature tables, in order.

    Returns
    -------
    list of _Told
        A key column the spine lacks (when its columns are known), then each column that two
        sources give, compared case-folded as `point_in_time_sql` does.
    """
    where = f"Training set `{parameter}`"
    told: list[_Told] = []
    if spine_info.columns is not None:
        for table in tables:
            told.extend(
                _Told(
                    f"{where}: the spine `{spine}` has no column `{column}`, the entity key of "
                    f"`{table.table}`; add it to the spine.",
                    (spine, table.table),
                    table.missing,
                )
                for column in table.info.key
                if not _has(spine_info.columns, column)
            )
    spine_columns = (
        spine_info.columns
        if spine_info.columns is not None
        else (time, *(c for table in tables for c in table.info.key))
    )
    sources = {c.casefold(): spine for c in spine_columns}
    sources.update({c.casefold(): spine for table in tables for c in table.info.key})
    for table in tables:
        for column in _taken(table):
            first = sources.setdefault(column.casefold(), table.table)
            if first != table.table:
                told.append(
                    _Told(
                        f"{where}: column `{column}` comes from both `{first}` and "
                        f"`{table.table}`; take the one you need by name (`{table.table}.<column>` "
                        f"or `{first}.<column>`), or rename it in its asset.",
                        (first, table.table),
                        table.missing,
                    )
                )
    return told


def _resolve_one(
    asset: ParsedAsset,
    parameter: str,
    declared: TrainingSetDecl,
    lookup: Callable[[str], TargetInfo | None],
    is_table: Callable[[str], bool],
    environment: str,
    scorers: Mapping[str, frozenset[str]],
) -> tuple[ResolvedTrainingSet | None, list[_Told]]:
    """Resolve one training set of an asset.

    Parameters
    ----------
    asset
        The asset.
    parameter
        The training set's parameter.
    declared
        The training set.
    lookup
        Finds a table's info.
    is_table
        Whether a dotted name is a table the training set may read.
    environment
        The environment's name.
    scorers
        A model → the tables that score with it (`_own_output_issues`).

    Returns
    -------
    tuple
        The resolved training set (`None` when it has a problem) and its problems: the asset's
        own table (or a model's own predictions), then the spine, then each feature name in
        order (each table judged once), then a spine that is also a feature table, the tables
        listed whole and by column, the tables too many, and what the tables give together.
    """
    told = [_Told(message) for message in _own_output_issues(asset, parameter, declared, scorers)]
    spine: tuple[TargetInfo, str] | None = None
    if not _own_table(asset, declared.spine):
        found = _spine(parameter, declared, lookup, environment)
        if isinstance(found, _Told):
            told.append(found)
        else:
            spine = found
    tables: dict[str, _Table] = {}
    for raw in declared.features:
        if _own_table(asset, raw):
            continue
        split = _split_feature(parameter, raw, lookup, is_table, environment)
        if isinstance(split, _Told):
            told.append(split)
            continue
        name, column, info = split
        missing = _feature_missing(parameter, raw, environment)
        table = tables.get(name)
        if table is None:
            problem = _table_problem(asset, parameter, name, info)
            if problem is not None:
                told.append(_Told(problem, (name,), missing))
            table = tables[name] = _Table(name, info, missing, usable=problem is None)
        if not table.usable:
            continue
        if column is None:
            table.whole = True
            continue
        problem = _column_problem(parameter, table, column)
        if problem is None:
            problem = _named_again(parameter, table, column)
        if problem is not None:
            told.append(_Told(problem, (name,), missing))
        else:
            table.columns.append(column)
    usable = [table for table in tables.values() if table.usable]
    itself = tables.get(declared.spine)
    if itself is not None and itself.usable:
        # The spine keeps every column it has: as a feature it would give each one twice.
        told.append(
            _Told(
                f"Training set `{parameter}`: `{declared.spine}` is both its spine and a feature "
                f"table; the spine already gives every column it has, so remove "
                f"`{declared.spine}` from `features`.",
                (declared.spine,),
                itself.missing,
            )
        )
        usable = [table for table in usable if table is not itself]
    told.extend(
        _Told(
            f"Training set `{parameter}`: `{table.table}` is listed whole and by column; list it "
            "once.",
            (table.table,),
            table.missing,
        )
        for table in usable
        if table.whole and table.columns
    )
    if len(tables) > MAX_FEATURE_TABLES:
        told.append(
            _Told(
                f"Training set `{parameter}` joins {len(tables)} feature tables; at most "
                f"{MAX_FEATURE_TABLES} can be joined in one training set: combine some of them in "
                "one feature asset."
            )
        )
    if spine is not None:
        told.extend(_joined_problems(parameter, declared.spine, *spine, usable))
    if told or spine is None:
        return None, told
    features = tuple(
        FeatureJoin(
            table.table,
            table.info.key,
            None if table.info.history else table.info.time,
            None if table.whole else tuple(table.columns),
        )
        for table in usable
    )
    return ResolvedTrainingSet(parameter, declared.spine, spine[1], features), []


def resolve_training_sets(
    assets: Sequence[ParsedAsset],
    lookup: Callable[[str], TargetInfo | None],
    *,
    environment: str,
    is_table: Callable[[str], bool] | None = None,
    scorers: Mapping[str, frozenset[str]] | None = None,
) -> tuple[dict[str, tuple[ResolvedTrainingSet, ...]], list[ProjectIssue]]:
    """Resolve every asset's training sets against what `lookup` knows.

    Parameters
    ----------
    assets
        The parsed assets.
    lookup
        Finds the info of a table a training set may read; `None` for a name that is no such
        table, or one the deployer may not read.
    environment
        The environment's name, for the messages.
    is_table
        Whether a dotted name is a table a training set may read; by default, whether `lookup`
        finds it.
    scorers
        A model's dotted name → the tables whose asset reads it, in this project and in other
        repositories' current manifests; a model asset's training set that reads one is
        refused. `None` knows none.

    Returns
    -------
    tuple
        Table → its resolved training sets in parameter order (only tables that have one), and
        one issue per problem, at the asset's decorator, in path and parameter order. An issue
        that tells of a table the lookup described carries it (`ProjectIssue.targets`) and the
        text of the missing name (`ProjectIssue.withheld`); the second and later problems of
        one name carry an empty text, as a missing name makes one line.
    """
    test = is_table if is_table is not None else (lambda name: lookup(name) is not None)
    resolved: dict[str, tuple[ResolvedTrainingSet, ...]] = {}
    issues: list[ProjectIssue] = []
    for asset in sorted(assets, key=lambda a: a.path):
        line = asset.block_line or asset.body_line
        found: list[ResolvedTrainingSet] = []
        for parameter, declared in asset.training_sets:
            training_set, problems = _resolve_one(
                asset, parameter, declared, lookup, test, environment, scorers or {}
            )
            shown: set[str] = set()
            for told in problems:
                withheld = None
                if told.targets:
                    withheld = "" if told.missing in shown else told.missing
                    shown.add(told.missing)
                issues.append(
                    ProjectIssue(
                        asset.path, line, told.message, targets=told.targets, withheld=withheld
                    )
                )
            if training_set is not None:
                found.append(training_set)
        if found:
            resolved[asset.table] = tuple(found)
    return resolved, issues


def with_training_set_reads(
    assets: Sequence[ParsedAsset], resolved: Mapping[str, Sequence[ResolvedTrainingSet]]
) -> list[ParsedAsset]:
    """Add the tables each asset's training sets read to its `references`.

    So the DAG orders a training set's tables before the asset, and cycles through them are
    refused.

    Parameters
    ----------
    assets
        The parsed assets.
    resolved
        Table → its resolved training sets (`resolve_training_sets`).

    Returns
    -------
    list of ParsedAsset
        The assets in their order; one with a resolved training set has every table of it in
        `references`, sorted and each once, the others are returned as they are.
    """
    widened: list[ParsedAsset] = []
    for asset in assets:
        sets = resolved.get(asset.table, ())
        if not sets:
            widened.append(asset)
            continue
        tables = {table for training_set in sets for table in training_set.tables()}
        references = tuple(sorted({*asset.references, *tables}))
        widened.append(dataclasses.replace(asset, references=references))
    return widened
