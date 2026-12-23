"""Resolve a Python asset's scoring sets and model pins against the project, at deploy.

A scoring set (`lakana.scoring_set`) names a spine and the parameter of a model input. Its
features are not written in the scoring asset: they are the features of the model's training
set, so the deploy takes the producer's declared training set (from the project's own resolved
training sets, or from another repository's current manifest) and freezes its feature tables into
the consumer's manifest. Grants, lineage, the DAG and the task token's scope stay what the deploy
decided; at run time the worker checks that the model version it loads was trained on those
tables (`lakana_worker.python_tasks`).

It imports nothing from `deploys`: the caller hands in what it knows.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass

from lakana_core.projects.asset_model import ParsedAsset
from lakana_core.projects.model import TargetInfo
from lakana_core.projects.point_in_time import FeatureJoin, whole_table_columns
from lakana_core.projects.training_sets import ResolvedTrainingSet

NOT_A_MODEL = (
    "Scoring set `{parameter}`: input `{model_parameter}` reads `{model}`, which is not a model, "
    'or you may not read it; name the input of an asset declared with output="model" in model=, '
    "or ask for READ_TABLE on it."
)
NOT_TRAINED = (
    "Scoring set `{parameter}`: `{model}` is not trained from a training set, so Lakana cannot "
    "join its features; read the rows to score as a plain input and select model.feature_names."
)
TRAINED_TWICE = (
    "Scoring set `{parameter}`: `{model}` is trained from {count} training sets, so Lakana cannot "
    "tell which features to join; read the rows to score as a plain input and select "
    "model.feature_names."
)
SPINE_MISSING = (
    "Scoring set `{parameter}`: spine `{spine}` does not exist in environment `{environment}`, or "
    "you may not read it; build it first, or ask for READ_TABLE on it."
)
SPINE_ARTIFACT = (
    "Scoring set `{parameter}`: `{spine}` is an artifact, not a table; name a table or a view."
)
SPINE_NO_TIME = (
    "Scoring set `{parameter}`: `{spine}` has no column `{time}`; name one of its columns in "
    "`time=`."
)
SPINE_NO_KEY = (
    "Scoring set `{parameter}`: `{spine}` has no column `{column}`, the key of the feature table "
    "`{table}` that `{model}` was trained on; give the spine the column."
)
FEATURES_UNREADABLE = (
    "Scoring set `{parameter}`: you may not read every feature table `{model}` was trained on; "
    "ask for READ_TABLE on the tables of its training set."
)
"""Refuses a scoring set whose model's feature tables the deployer may not all read; names none."""
POINTED_UNREADABLE = (
    "Scoring set `{parameter}`: you may not read every feature table the versions of `{model}` "
    "its pointers name were trained on; ask for READ_TABLE on the tables of their training sets."
)
"""Refuses a scoring set when a pointed version's feature tables are not all readable."""
SPINE_CLASH = (
    "Scoring set `{parameter}`: `{spine}` has a column `{column}`, and so do the features of "
    "`{model}`; the scoring set would hold it twice: rename the column in the spine's asset, or "
    "score from a spine without it."
)
"""Refuses a spine that has a column named like one of the model's features, ignoring case."""
READS_OWN_PREDICTIONS = (
    "`{model}` is trained on `{table}`, the table this asset writes (training set `{parameter}`); "
    "a model's own predictions cannot be its features: stop reading `{model}` here, or ask its "
    "owners to remove `{table}` from its training set."
)
"""The consumer's side of `training_sets.OWN_PREDICTIONS`: the training set is in another
repository, which this deploy cannot change, so the fix is to stop reading the model, or to ask
its owners to drop the table."""
PIN_NOT_A_MODEL = (
    "Input `{parameter}` pins version {version} of `{name}`, which is not a model, or you may not "
    'read it; only a model input may be pinned: remove "@{version}".'
)
PIN_MISSING = (
    "Input `{parameter}` pins version {version} of `{name}`, which `{environment}` does not have "
    "as a live model version; `lakana artifact versions list {name} --env {environment}` shows "
    "which exist. Version numbers belong to one environment."
)


@dataclass(frozen=True)
class Refusal:
    """One refusal of a scoring set or a model input, with what it tells of.

    Parameters
    ----------
    message
        The refusal.
    targets
        The tables it tells of: the model, once it tells that the input is one, and a feature
        table it names. A reader of the failed deploy who may not read one is shown `withheld`
        instead (`lakana_core.projects.issues.error_for_reader`, #1049).
    withheld
        The line such a reader is shown: the one a name that is not a model gets, or empty for
        none. Set exactly when `targets` is.
    parameter
        The scoring set it refuses, so the refusals of one asset stay in their parameters'
        order, as a reader who is shown `withheld` would see them for an input that is no
        model; `None` for a refusal of no scoring set.
    """

    message: str
    targets: tuple[str, ...] = ()
    withheld: str | None = None
    parameter: str | None = None


def _of_model(
    message: str, model: str, not_a_model: str, *tables: str, parameter: str | None = None
) -> Refusal:
    """Make a refusal that tells something of a model, withheld as for a name that is not one.

    Parameters
    ----------
    message
        The refusal.
    model
        The model.
    not_a_model
        What a name that is not a model (or one the reader may not read) gets instead.
    *tables
        Other tables it tells of.
    parameter
        The scoring set it refuses, if any.

    Returns
    -------
    Refusal
        The refusal, with the model and the tables as its targets.
    """
    return Refusal(message, (model, *tables), not_a_model, parameter)


@dataclass(frozen=True)
class ResolvedScoringSet:
    """One scoring set, resolved: what the worker joins at run time.

    Parameters
    ----------
    parameter
        The function parameter that receives it.
    spine
        The spine's dotted name.
    time
        The spine's time column; `None` scores every row as of the run's time.
    model_parameter
        The parameter of the model input.
    model
        The model's dotted name.
    features
        The feature tables of the producer's declared training set, frozen at this deploy.
    pointed
        The other feature tables of the versions the model input's pointers name in the
        environment, frozen at this deploy, sorted: a champion trained on older features still
        scores.
    drift
        Whether each run compares the scoring set with the training data of the model version
        that scores it (`lakana.scoring_set(drift=...)`).
    """

    parameter: str
    spine: str
    time: str | None
    model_parameter: str
    model: str
    features: tuple[FeatureJoin, ...]
    pointed: tuple[str, ...] = ()
    drift: bool = True

    def tables(self) -> tuple[str, ...]:
        """Name every table the scoring set may read.

        Returns
        -------
        tuple of str
            The spine, the feature tables and the pointed versions' tables, sorted, each once.
        """
        return tuple(
            sorted({self.spine, *(feature.table for feature in self.features), *self.pointed})
        )


def _spine_problem(
    parameter: str,
    spine: str,
    time: str | None,
    lookup: Callable[[str], TargetInfo | None],
    environment: str,
) -> tuple[str, ...] | str:
    """Check a scoring set's spine and its time column.

    Parameters
    ----------
    parameter
        The scoring set's parameter.
    spine
        The spine.
    time
        Its time column, or `None`.
    lookup
        Finds a table's info.
    environment
        The environment's name.

    Returns
    -------
    tuple of str or str
        The spine's columns (empty when not known), or the problem.
    """
    info = lookup(spine)
    if info is None:
        return SPINE_MISSING.format(parameter=parameter, spine=spine, environment=environment)
    if info.artifact:
        return SPINE_ARTIFACT.format(parameter=parameter, spine=spine)
    columns = info.columns or ()
    folded = {column.casefold() for column in columns}
    if time is not None and columns and time.casefold() not in folded:
        return SPINE_NO_TIME.format(parameter=parameter, spine=spine, time=time)
    return tuple(columns)


def _clash(
    spine: Sequence[str],
    features: Sequence[FeatureJoin],
    lookup: Callable[[str], TargetInfo | None],
) -> tuple[str, tuple[str, ...]] | None:
    """Find a spine column that a feature table would give again, ignoring case.

    Parameters
    ----------
    spine
        The spine's columns; empty when not known.
    features
        The feature tables, each readable by the deployer.
    lookup
        Finds a table's info, for the columns of a table taken whole.

    Returns
    -------
    tuple or None
        The first spine column a feature table gives too, and the tables taken whole that give
        it (their columns now, which need not be the model's features); `None` when there is
        none or the columns are not known.
    """
    given: dict[str, list[str]] = {}
    for feature in features:
        columns = feature.columns
        whole = columns is None
        if columns is None:
            info = lookup(feature.table)
            known = None if info is None else info.columns
            columns = () if known is None else whole_table_columns(feature, known)
        for column in columns:
            tables = given.setdefault(column.casefold(), [])
            if whole and feature.table not in tables:
                tables.append(feature.table)
    for column in spine:
        if column.casefold() in given:
            return column, tuple(given[column.casefold()])
    return None


def own_prediction_issues(
    asset: ParsedAsset,
    is_model: Callable[[str], bool],
    producer_training_sets: Callable[[str], Sequence[ResolvedTrainingSet] | None],
) -> list[Refusal]:
    """Refuse an asset that reads a model whose training set reads this asset's own table.

    The consumer's side of the own-predictions rule, for every model input (a plain one or the
    model of a scoring set); the producer's side is in `training_sets`.

    Parameters
    ----------
    asset
        The asset.
    is_model
        Whether a dotted name is a model.
    producer_training_sets
        A model's declared training sets; `None` when the deploy knows none.

    Returns
    -------
    list of Refusal
        One per such model input, in parameter order, with the model as its target: a reader
        who may not read it is shown no line, as a plain input that is no model gets none.
    """
    problems: list[Refusal] = []
    for _, model in asset.inputs:
        if not is_model(model):
            continue
        for training in producer_training_sets(model) or ():
            if asset.table in training.tables():
                text = READS_OWN_PREDICTIONS.format(
                    parameter=training.parameter, model=model, table=asset.table
                )
                problems.append(_of_model(text, model, ""))
    return problems


def resolve_scoring_sets(
    asset: ParsedAsset,
    lookup: Callable[[str], TargetInfo | None],
    producer_training_sets: Callable[[str], Sequence[ResolvedTrainingSet] | None],
    is_model: Callable[[str], bool],
    environment: str,
    *,
    own: Collection[str] = frozenset(),
) -> tuple[tuple[ResolvedScoringSet, ...], list[Refusal]]:
    """Resolve one asset's scoring sets.

    Parameters
    ----------
    asset
        The asset.
    lookup
        Finds the info of a table the deployer may read; `None` otherwise.
    producer_training_sets
        A model's declared training sets; `None` when the deploy knows none.
    is_model
        Whether a dotted name is a model.
    environment
        The environment's name, for the messages.
    own
        The project's own tables: a refusal does not withhold what it tells of them, which the
        project version holds anyway.

    Returns
    -------
    tuple
        The resolved scoring sets in parameter order, and one refusal per problem: a model input
        that is not a model, a producer without exactly one training set, a feature table the
        deployer may not read (checked before any text names one), a spine that is missing, an
        artifact or lacks the time column or a feature table's key column, and a spine column a
        feature table gives too. Every refusal after the input proved a model tells of the model
        (`Refusal.targets`), and of the spine and feature tables it describes, but the
        project's own; a reader who may not read one is shown `NOT_A_MODEL` instead.
    """

    def told(*tables: str) -> tuple[str, ...]:
        """Keep the tables a refusal tells of that are not the project's own.

        Parameters
        ----------
        *tables
            Dotted names.

        Returns
        -------
        tuple of str
            Those of them that are not in `own`, each once, in their order.
        """
        return tuple(dict.fromkeys(table for table in tables if table not in own))

    inputs = dict(asset.inputs)
    found: list[ResolvedScoringSet] = []
    problems: list[Refusal] = []
    for parameter, declared in asset.scoring_sets:
        model = inputs.get(declared.model)
        if model is None:
            continue  # the parser refused it already
        not_a_model = NOT_A_MODEL.format(
            parameter=parameter, model_parameter=declared.model, model=model
        )
        if not is_model(model):
            problems.append(Refusal(not_a_model, parameter=parameter))
            continue

        sets = producer_training_sets(model)
        if not sets:
            text = NOT_TRAINED.format(parameter=parameter, model=model)
            problems.append(_of_model(text, model, not_a_model, parameter=parameter))
            continue
        if len(sets) > 1:
            text = TRAINED_TWICE.format(parameter=parameter, model=model, count=len(sets))
            problems.append(_of_model(text, model, not_a_model, parameter=parameter))
            continue
        (training,) = sets
        # Before any check whose text names a feature table, its key or its columns.
        if any(lookup(feature.table) is None for feature in training.features):
            text = FEATURES_UNREADABLE.format(parameter=parameter, model=model)
            # A feature table dropped since training reads as one the deployer may not read.
            tables = told(*(feature.table for feature in training.features))
            problems.append(_of_model(text, model, not_a_model, *tables, parameter=parameter))
            continue
        # Every refusal from here on tells that each feature table exists (checked just now).
        features = tuple(feature.table for feature in training.features)
        spine = _spine_problem(parameter, declared.spine, declared.time, lookup, environment)
        if isinstance(spine, str):
            # Missing too: a reader who may not read the spine cannot tell that from the others,
            # which tell what it is or lacks.
            tables = told(declared.spine, *features)
            problems.append(_of_model(spine, model, not_a_model, *tables, parameter=parameter))
            continue
        folded = {column.casefold() for column in spine}
        missing = [
            (feature.table, column)
            for feature in training.features
            for column in feature.key
            if spine and column.casefold() not in folded
        ]
        if missing:
            table, column = missing[0]
            text = SPINE_NO_KEY.format(
                parameter=parameter,
                spine=declared.spine,
                column=column,
                table=table,
                model=model,
            )
            tables = told(declared.spine, table, *features)
            problems.append(_of_model(text, model, not_a_model, *tables, parameter=parameter))
            continue
        clash = _clash(spine, training.features, lookup)
        if clash is not None:
            column, whole = clash
            text = SPINE_CLASH.format(
                parameter=parameter, spine=declared.spine, column=column, model=model
            )
            tables = told(declared.spine, *whole, *features)
            problems.append(_of_model(text, model, not_a_model, *tables, parameter=parameter))
            continue
        found.append(
            ResolvedScoringSet(
                parameter,
                declared.spine,
                declared.time,
                declared.model,
                model,
                training.features,
                drift=declared.drift,
            )
        )
    return tuple(found), problems


def with_scoring_set_reads(
    assets: Sequence[ParsedAsset], resolved: Mapping[str, Sequence[ResolvedScoringSet]]
) -> list[ParsedAsset]:
    """Add the tables each asset's scoring sets read to its `references`.

    So the DAG orders them before the asset, cycles through them are refused, and the layer
    rules judge them.

    Parameters
    ----------
    assets
        The parsed assets.
    resolved
        Table → its resolved scoring sets.

    Returns
    -------
    list of ParsedAsset
        The assets in their order, each with its scoring sets' tables in `references`.
    """
    widened: list[ParsedAsset] = []
    for asset in assets:
        sets = resolved.get(asset.table, ())
        if not sets:
            widened.append(asset)
            continue
        tables = {table for scoring in sets for table in scoring.tables()}
        references = tuple(sorted({*asset.references, *tables}))
        widened.append(dataclasses.replace(asset, references=references))
    return widened


def with_pointed_tables(
    scoring: ResolvedScoringSet,
    versions: Sequence[int],
    version_tables: Callable[[int], Sequence[str]],
    readable: Callable[[str], bool],
) -> ResolvedScoringSet | Refusal:
    """Add the feature tables of the versions a model input's pointers name to a scoring set.

    Parameters
    ----------
    scoring
        The resolved scoring set.
    versions
        The versions the model input's pointers name in the environment (a pointer the
        environment does not set names none).
    version_tables
        The feature tables a version of the model was trained on.
    readable
        Whether the deployer may read a table.

    Returns
    -------
    ResolvedScoringSet or Refusal
        The scoring set with `pointed` set; `POINTED_UNREADABLE` when the deployer may not read
        one of the tables (checked before any text names one), with the model as its target.
    """
    known = set(scoring.tables())
    extra = {table for version in versions for table in version_tables(version)} - known
    if not all(readable(table) for table in extra):
        return _of_model(
            POINTED_UNREADABLE.format(parameter=scoring.parameter, model=scoring.model),
            scoring.model,
            NOT_A_MODEL.format(
                parameter=scoring.parameter,
                model_parameter=scoring.model_parameter,
                model=scoring.model,
            ),
            parameter=scoring.parameter,
        )
    return dataclasses.replace(scoring, pointed=tuple(sorted(extra)))
