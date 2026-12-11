"""The project version manifest: everything M5c needs to run a commit, as JSON."""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

import pydantic

from lakana_core import bounds
from lakana_core.batches import MAX_BATCH_ROWS, MIN_BATCH_ROWS
from lakana_core.connections.kinds import NAME
from lakana_core.identifiers import NOTIFY_FORMATS
from lakana_core.languages import canonical_language
from lakana_core.projects.asset_model import (
    CHECK_FAMILIES,
    CHECK_MODES,
    DEFAULT_DECIMALS,
    KEY_NONE,
    MAX_KEEP_VERSIONS,
    MODEL_KINDS,
    VERSIONED_OUTPUTS,
    ModelSelector,
    PredictionsDecl,
    ResolvedReference,
    key_columns,
    normalized_write,
    predicted_split,
    stores_artifact,
    tracking_names,
)
from lakana_core.projects.dag import ProjectGraph
from lakana_core.projects.drift import entry_drift
from lakana_core.projects.health import resolve_effects
from lakana_core.projects.history_columns import HistorySpec, added_column_descriptions
from lakana_core.projects.layers import LayersConfig
from lakana_core.projects.measures import MeasureEntry, measure_entries, read_measure_entries
from lakana_core.projects.outcome_sets import (
    MAX_OUTCOME_COLUMNS,
    MAX_OUTCOME_KEY,
    MAX_OUTCOME_SECONDS,
    OUTCOME_NAME,
    ResolvedOutcomeSet,
)
from lakana_core.projects.parse import ParsedAsset
from lakana_core.projects.point_in_time import FeatureJoin
from lakana_core.projects.project_config import (
    POINTER_PATTERN,
    RESERVED_POINTERS,
    SUPPORTED_TASK_PYTHONS,
    JobConfig,
    ModelsConfig,
    ResolvedProjectConfig,
)
from lakana_core.projects.run_policy import RunCaps, resolve_run_policy
from lakana_core.projects.scoring_sets import ResolvedScoringSet
from lakana_core.projects.training_sets import ResolvedTrainingSet

if TYPE_CHECKING:
    from lakana_core.projects.checks import ParsedCheck
    from lakana_core.projects.frontmatter import AssetMetadata

MANIFEST_VERSION = 17
"""Bumped when the manifest's shape changes. Version 2 adds `kind` per asset and
`lock_sha256`; a version-1 manifest is read as all-SQL. Version 3 adds `output`,
`keep_versions` and `input_kinds` per Python asset; versions 1 and 2 are read as all-table.
Version 4 adds the `checks` list, and is written only for a project that has checks
(`VERSION_WITHOUT_CHECKS` otherwise), so that a worker of the previous release refuses a manifest
whose checks it would skip. Version 5 adds `jobs` and is written only for a project that
declares jobs, so that a worker of an earlier release refuses a manifest whose jobs it would
ignore; it then always carries a `checks` list, empty if need be, so that reading "version 5
without `checks`" stays a damaged manifest. A project with checks and no jobs stays version 4.
Version 6 is written only when a job declares `notify` in the environment the manifest is built
for, so that a worker of an earlier release refuses a manifest whose notifications it would
never send; any other project keeps its version.
Version 7 is written only when an asset declares connections (`CONNECTIONS_VERSION`), so that a
worker of an earlier release refuses it; every Python entry carries `connections`, empty if need
be, and a version 7 manifest always carries a `checks` list, as versions 5 and 6 do.
Version 8 is written only when an asset uses `write: append` or `merge` in the new spelling
(`WRITES_VERSION`), so that a worker of an earlier release refuses it instead of running a
merge or an append as a replace; it also carries a `checks` list. Every entry carries `write`,
`key` and `watermark` (read with `entry_write`), beside the older `materialize`, `write_mode`,
`first_write_mode` and `incremental_key`; an entry without them reads from those.
Version 9 is written only when an asset declares a model field (`kind`, `grain`, `key`,
`references` or `checks`; `MODEL_VERSION`), so that a worker of an earlier release refuses it; such
an entry carries `model` (read with `entry_model`), and the manifest a `checks` list.
Version 10 is written only when an asset declares measures (`MEASURES_VERSION`); such an entry's
`model` carries `measures`, and its `measures` check entry carries `not_over` and `aggregations`.
Version 11 is written only when the project declares `main_language`, a label or a translation
(`TEXTS_VERSION`); such a manifest has a top-level `main_language` when declared, and its entries'
`metadata` may carry `label`, `column_labels` and `translations`.
Version 12 is written only when an asset uses `write: history` or a reference declares `at:`
(`HISTORY_VERSION`); such an entry carries `history` (read with `entry_history`), and a reference
in its `model` may carry `at`.
The `decimals` key is optional and read with a default (`entry_decimals`), so it needed
no bump: an entry without it means ``float``. The `package_indexes` key is optional in
the same way: a manifest without it uses no registered package index. The `python` key is
optional too: a manifest without it runs on the worker's Python, and a worker of an earlier
release ignores it and does the same.
Version 13 is written only when the project has a `glossary/` folder (`GLOSSARY_VERSION`); such
a manifest has a top-level `glossary` (read with `lakana_core.projects.glossary.manifest_glossary`)
and a `checks` list.
Version 14 is written only when a table asset's resolved `health:` (the asset's over
`lakana.yaml`'s) is not empty (`HEALTH_VERSION`); such an entry carries `health`, the flat map read
with `lakana_core.projects.health.entry_effects`.
Version 15 is written only when an asset declares `kind: feature` or `time:`, or a Python asset
declares a training set (`FEATURES_VERSION`); such an entry's `model` carries `time` when declared
(read with `entry_model`), its generated key checks carry `generated.time`, a Python entry with a
training set carries `training_sets` (read with `entry_training_sets`), and the manifest has a
`checks` list.
Version 16 is written only when a Python asset reads an input in batches (`lakana.batched`) or its
function yields its result in batches (`BATCHES_VERSION`); such an entry carries `batched`
(``{"<parameter>": {"rows": int}}``, read with `entry_batched`) and `yields` (``true``, read with
`entry_yields`), each only when used, and the manifest has a `checks` list.
Version 17 is written only when a Python asset declares ``output="model"`` or `lakana.yaml`'s
`models:` is not empty (`ML_MODELS_VERSION`); such an entry carries ``output: "model"`` (read with
`entry_output`) and `tracking` (``{"params": "<model>__params", "metrics": "<model>__metrics"}``,
the two tables Lakana writes the model's params and metrics to, read with `entry_tracking`), the
manifest has a top-level `models` when `models:` is not empty (read with `manifest_models_config`;
its `pointers` and `ab_tests` only when set, each A/B share written as in `lakana.yaml`, such as
``"10%"``) and a `checks` list. A Python asset that reads a model is version 17 too: its
`input_kinds` say ``model`` for the model input (read with `entry_input_kinds`), one written with
``@`` or `lakana.model_input` is in `model_selectors` (``{"<parameter>": {"act", "version",
"shadow"}}``, and ``split`` only for one that splits, read with `entry_model_selectors`, which
still reads the `model_pins` of a manifest written before them as versions), a scoring set is in
`scoring_sets` (``{"<parameter>": {"spine", "time", "model", "features"}}``, read with
`entry_scoring_sets`; its features are the producer's training set's, and an optional `pointed`
lists the other recorded tables of every version a pointer of the model names), and the columns
Lakana adds to its rows in `predictions` (``{"model": "<parameter>", "columns": {"version",
"pointer", "act", "scored_at"}}``, and ``test`` and ``group`` only when added, read with
`entry_predictions`). An asset that declares `drift:` is version 17 as well (`DRIFT_VERSION`): its
entry carries `drift` (``{"columns": [...] | "all", "reference", "threshold", "every", "by"}``, read
with `lakana_core.projects.drift.entry_drift_config`). So is a Python asset that reads an outcome
set (`lakana.outcome_set`): its entry carries `outcome_sets` (``{"<parameter>": {"spine",
"outcome", "key", "time", "outcome_time", "within", "at", "settle", "columns", "name"}}``, the
durations in seconds, read with `entry_outcome_sets`).
"""

VERSION_WITHOUT_CHECKS = 3
"""The version of a manifest that has no `checks` list: a project without `checks/` is unchanged."""

CHECKS_VERSION = 4
"""The version of a manifest that has checks but no jobs."""

JOBS_VERSION = 5
"""The version of a manifest that has jobs and no notification."""

NOTIFY_VERSION = 6
"""The version of a manifest in which a job notifies."""

CONNECTIONS_VERSION = 7
"""The version of a manifest in which an asset declares connections and none uses the new write
spelling; a worker of an earlier release refuses it instead of running the asset without its
connections."""

WRITES_VERSION = 8
"""The version of a manifest in which an asset uses `write: append` or `merge` in the new
spelling (with or without connections); a worker of an earlier release refuses it instead of
running the asset as a replace."""

MODEL_VERSION = 9
"""The version of a manifest in which an asset declares a model field: `kind`, `grain`, `key`
(``none`` too), `references` or `checks`. `key:` alone counts, so every project with a merge asset
is version 9. Written only then, so that a worker of an earlier release refuses it instead of
running the project without the checks its model generates."""

MEASURES_VERSION = 10
"""The version of a manifest in which an asset declares measures; a worker of an earlier release
refuses it instead of reading its `measures` check as damaged."""

TEXTS_VERSION = 11
"""The version of a manifest whose project declares `main_language`, a label or a translation; a
worker of an earlier release refuses it instead of creating tables without their texts."""

HISTORY_VERSION = 12
"""The version of a manifest in which an asset uses `write: history` or a reference declares
`at:`; a worker of an earlier release refuses it instead of running a dimension as something
else, or a reference check without its time."""

GLOSSARY_VERSION = 13
"""The version of a manifest whose project has a `glossary/` folder; a worker of an earlier
release refuses it, so only a project with a glossary needs the workers upgraded first."""

HEALTH_VERSION = 14
"""The version of a manifest in which a table asset's resolved `health:` is not empty; a worker of
an earlier release refuses it, because it would neither block nor skip what it says. Only a project
that declares `health:` needs the workers upgraded first."""

FEATURES_VERSION = 15
"""The version of a manifest in which an asset declares `kind: feature` or `time:`, or a Python
asset declares a training set; a worker of an earlier release refuses it, because it would run a
feature table's key checks without its time, or a Python asset without its training sets. Only a
project that declares a feature table, a `time:` or a training set needs the workers upgraded
first."""

BATCHES_VERSION = 16
"""The version of a manifest in which a Python asset reads an input in batches or yields its result
in batches; a worker of an earlier release refuses it, because it would hand the function a whole
DataFrame, or upload a generator. Only a project that uses batches needs the workers upgraded
first."""

ML_MODELS_VERSION = 17
"""The version of a manifest in which a Python asset trains a model (``output="model"``) or reads
one (a model input, a pin or a scoring set), or `lakana.yaml` says what models the project trusts
(`models:`); a worker of an earlier release refuses it, because it would run a model asset
without storing its training record, or hand a scoring asset a path instead of its model. Only
a project that trains, reads or configures models needs the workers upgraded first."""

DRIFT_VERSION = ML_MODELS_VERSION
"""The version of a manifest in which an asset declares `drift:`; such an entry carries `drift`
(read with `lakana_core.projects.drift.entry_drift_config`). Release 0.25.0, which first writes
version 17, is not out yet, so the key comes under that version rather than a new one; a worker
of an earlier release refuses the manifest instead of leaving the table unprofiled."""

LISTS_CHECKS = (4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17)
"""The versions whose manifest always carries a `checks` list (version 4 a non-empty one). A
tuple, not a set: a stored version may be any JSON value, a list too, and must not raise."""

SHA256_HEX = bounds.SHA256_HEX

WRITE_MODES: dict[str, tuple[str, str]] = {
    "table": ("replace", "create"),
    "view": ("view", "view"),
    "incremental": ("append", "create"),
    "merge": ("merge", "create"),
    "history": ("history", "create"),
}
"""Materialization (or ``merge``, ``history``) → (write mode, write mode when the table does not
exist yet).

An incremental asset's first run creates its table with every row its SELECT returns;
the runs after it append the rows past the watermark. A merge or history asset's first run
creates its table too, with the same key checks as every later run.
"""


def _policy(asset: ParsedAsset, caps: RunCaps) -> dict[str, int]:
    """Serialize an asset's resolved run policy.

    Parameters
    ----------
    asset
        The parsed asset.
    caps
        Supplies the default timeout.

    Returns
    -------
    dict
        ``retries``, ``retry_delay_seconds``, ``timeout_seconds``.
    """
    policy = resolve_run_policy(asset.metadata, caps)
    return {
        "retries": policy.retries,
        "retry_delay_seconds": policy.retry_delay_seconds,
        "timeout_seconds": policy.timeout_seconds,
    }


def declares_model(metadata: AssetMetadata) -> bool:
    """Say whether an asset declares a model field.

    Parameters
    ----------
    metadata
        The asset's merged metadata.

    Returns
    -------
    bool
        `True` for a `kind`, `grain`, `time`, `references`, `checks`, `measures`, or a `key`
        (columns or ``none``).
    """
    return bool(
        metadata.kind
        or metadata.grain
        or metadata.time
        or metadata.references
        or metadata.checks
        or metadata.measures
        or key_columns(metadata.key)
        or metadata.key == KEY_NONE
    )


def _columns(asset: ParsedAsset, write: str, key: Sequence[str]) -> dict[str, str]:
    """Collect the column descriptions an entry records.

    Parameters
    ----------
    asset
        The parsed asset.
    write
        Its write mode.
    key
        Its key columns.

    Returns
    -------
    dict
        The header's descriptions; for a history asset first the fixed descriptions of the four
        columns it adds (a header may not describe them).
    """
    own = asset.metadata.column_descriptions()
    if write != "history":
        return own
    return {**added_column_descriptions(asset.table, key), **own}


def _entry(
    asset: ParsedAsset,
    caps: RunCaps,
    artifacts: frozenset[str],
    references: Sequence[ResolvedReference] = (),
    translations: Mapping[str, Any] | None = None,
    health: Mapping[str, str] | None = None,
    training_sets: Sequence[ResolvedTrainingSet] = (),
    models: frozenset[str] = frozenset(),
    scoring_sets: Sequence[ResolvedScoringSet] = (),
    outcome_sets: Sequence[ResolvedOutcomeSet] = (),
) -> dict[str, Any]:
    """Serialize one asset.

    Parameters
    ----------
    asset
        The parsed asset.
    caps
        Supplies the default timeout.
    artifacts
        Names of every artifact the asset may read, for `input_kinds`.
    references
        The asset's resolved references, recorded in `model`.
    translations
        Language → the table's texts in it, recorded as `metadata.translations` when there are
        any.
    health
        The asset's resolved `health:` (`resolve_effects`); recorded as `health` when not empty.
    training_sets
        The asset's resolved training sets, in parameter order; recorded as `training_sets` on a
        Python entry that has any.
    models
        Names of every model the asset may read: its input of one is of kind ``model``.
    scoring_sets
        The asset's resolved scoring sets, in parameter order; recorded as `scoring_sets` on a
        Python entry that has any.
    outcome_sets
        The asset's resolved outcome sets, in parameter order; recorded as `outcome_sets` on a
        Python entry that has any.

    Returns
    -------
    dict
        The manifest entry.
    """
    write, key, watermark, _ = normalized_write(asset.metadata)
    materialize = asset.metadata.materialize or "table"
    if write == "append":
        materialize = "incremental"
    write_mode, first_write_mode = WRITE_MODES[
        write if write in ("merge", "history") else materialize
    ]
    entry: dict[str, Any] = {
        "table": asset.table,
        "path": asset.path,
        "kind": asset.kind,
        "materialize": materialize,
        "write_mode": write_mode,
        "first_write_mode": first_write_mode,
        "incremental_key": watermark,
        "evolve_schema": bool(asset.metadata.evolve_schema),
        "write": write,
        "key": list(key),
        "watermark": watermark,
        **_policy(asset, caps),
        "metadata": {
            "description": asset.metadata.description,
            "owner": asset.metadata.owner,
            "tags": list(asset.metadata.tags),
            "columns": _columns(asset, write, key),
        },
        "sql": asset.sql,
        "normalized_sql": asset.normalized_sql,
        "references": list(asset.references),
        "columns": list(asset.columns) if asset.columns is not None else None,
        "lineage": asset.lineage,
    }
    if write == "history":
        entry["history"] = {
            "valid_from": asset.metadata.valid_from,
            "close_missing": bool(asset.metadata.close_missing),
        }
    if asset.metadata.label is not None:
        entry["metadata"]["label"] = asset.metadata.label
    labels = asset.metadata.column_labels()
    if labels:
        entry["metadata"]["column_labels"] = labels
    if translations:
        entry["metadata"]["translations"] = dict(translations)
    if asset.kind == "python":
        entry["inputs"] = dict(asset.inputs)
        entry["output"] = asset.output
        entry["keep_versions"] = asset.keep_versions if stores_artifact(asset.output) else None
        entry["decimals"] = asset.decimals
        entry["connections"] = list(asset.connections)
        entry["input_kinds"] = {
            parameter: "model" if table in models else "artifact" if table in artifacts else "table"
            for parameter, table in asset.inputs
        }
        if asset.model_selectors:
            entry["model_selectors"] = {
                selector.parameter: {
                    "act": selector.act,
                    "version": selector.version,
                    "shadow": list(selector.shadow),
                    # only when set, so an entry without a split keeps its shape
                    **({"split": list(selector.split)} if selector.split else {}),
                }
                for selector in asset.model_selectors
            }
        if asset.predictions is not None:
            entry["predictions"] = _predictions_entry(asset, models)
        if scoring_sets:
            entry["scoring_sets"] = {s.parameter: _scoring_set_entry(s) for s in scoring_sets}
        if stores_artifact(asset.output):
            entry["materialize"] = entry["write_mode"] = entry["first_write_mode"] = "artifact"
        if asset.output == "model":
            params, metrics = tracking_names(asset.table)
            entry["tracking"] = {"params": params, "metrics": metrics}
        if training_sets:
            entry["training_sets"] = {t.parameter: _training_set_entry(t) for t in training_sets}
        if outcome_sets:
            entry["outcome_sets"] = {o.parameter: _outcome_set_entry(o) for o in outcome_sets}
        if asset.batched is not None:
            entry["batched"] = {asset.batched.parameter: {"rows": asset.batched.rows}}
        if asset.yields:
            entry["yields"] = True
    if health:
        entry["health"] = dict(health)
    if asset.metadata.drift is not None:
        entry["drift"] = entry_drift(
            asset.metadata.drift, predictions=asset.predictions is not None
        )
    if declares_model(asset.metadata):
        model: dict[str, Any] = {
            "kind": asset.metadata.kind,
            "grain": asset.metadata.grain,
            "key_none": asset.metadata.key == KEY_NONE,
            "references": [
                {
                    "column": r.column,
                    "target": r.target,
                    "target_column": r.target_column,
                    **({"at": r.at} if r.at is not None else {}),
                }
                for r in references
            ],
            "checks": dict(sorted(asset.metadata.checks.items())),
        }
        if asset.metadata.time is not None:
            model["time"] = asset.metadata.time
        if asset.metadata.measures:
            model["measures"] = measure_entries(asset.metadata.measures)
        entry["model"] = model
    return entry


def _predictions_entry(asset: ParsedAsset, models: frozenset[str]) -> dict[str, Any]:
    """Serialize the columns Lakana adds to a scoring asset's rows.

    Parameters
    ----------
    asset
        The parsed asset, with `predictions`.
    models
        Names of every model the asset may read.

    Returns
    -------
    dict
        ``{"model": <parameter>, "columns": {"version", "pointer", "act", "scored_at"}}``: the
        parameter `prediction_columns(model=...)` names, else the asset's one model input
        (the deploy refuses an asset with none or several). The columns gain ``test`` and
        ``group`` under the names a run adds them by when either is added (`PredictionsDecl.names`
        with the model input's ``split=``).
    """
    declared = cast("PredictionsDecl", asset.predictions)
    model = declared.model or next(
        (parameter for parameter, table in asset.inputs if table in models), None
    )
    columns: dict[str, str | None] = {
        "version": declared.version,
        "pointer": declared.pointer,
        "act": declared.act,
        "scored_at": declared.scored_at,
    }
    added = declared.names(split=predicted_split(asset))
    if "test" in added or "group" in added:
        columns.update({"test": added.get("test"), "group": added.get("group")})
    return {"model": model, "columns": columns}


def _feature_entries(features: Sequence[FeatureJoin]) -> list[dict[str, Any]]:
    """Serialize the feature tables of a training or a scoring set.

    Parameters
    ----------
    features
        The joins.

    Returns
    -------
    list of dict
        One ``{table, key, time, columns}`` per feature table.
    """
    return [
        {
            "table": feature.table,
            "key": list(feature.key),
            "time": feature.time,
            "columns": list(feature.columns) if feature.columns is not None else None,
        }
        for feature in features
    ]


def _scoring_set_entry(scoring: ResolvedScoringSet) -> dict[str, Any]:
    """Serialize one resolved scoring set, without its parameter (the entry's key).

    Parameters
    ----------
    scoring
        The resolved scoring set.

    Returns
    -------
    dict
        ``spine``, ``time`` (null for the run's time), ``model`` (the model input's parameter)
        and the producer's feature tables, frozen; ``pointed`` (the other tables of the versions
        the model input's pointers name) only when there are any; ``drift: false`` only when
        feature drift is switched off.
    """
    entry: dict[str, Any] = {
        "spine": scoring.spine,
        "time": scoring.time,
        "model": scoring.model_parameter,
        "features": _feature_entries(scoring.features),
    }
    if scoring.pointed:
        entry["pointed"] = list(scoring.pointed)
    if not scoring.drift:
        entry["drift"] = False
    return entry


def _training_set_entry(training_set: ResolvedTrainingSet) -> dict[str, Any]:
    """Serialize one resolved training set, without its parameter (the entry's key).

    Parameters
    ----------
    training_set
        The resolved training set.

    Returns
    -------
    dict
        ``spine``, ``time`` and one ``{table, key, time, columns}`` per feature table.
    """
    return {
        "spine": training_set.spine,
        "time": training_set.time,
        "features": _feature_entries(training_set.features),
    }


def _outcome_set_entry(outcome: ResolvedOutcomeSet) -> dict[str, Any]:
    """Serialize one resolved outcome set, without its parameter (the entry's key).

    Parameters
    ----------
    outcome
        The resolved outcome set.

    Returns
    -------
    dict
        ``spine``, ``outcome``, ``key``, ``time`` (null in `at` mode), ``outcome_time``,
        ``within`` (seconds; null in `at` mode), ``at`` (null in `within` mode), ``settle``
        (seconds), ``columns`` and ``name``.
    """
    return {
        "spine": outcome.spine,
        "outcome": outcome.outcome,
        "key": list(outcome.key),
        "time": outcome.time,
        "outcome_time": outcome.outcome_time,
        "within": outcome.within,
        "at": outcome.at,
        "settle": outcome.settle,
        "columns": list(outcome.columns),
        "name": outcome.name,
    }


def asset_health(asset: ParsedAsset, config: ResolvedProjectConfig) -> dict[str, str]:
    """Resolve the health effects of one asset, for a table that has snapshots to watch.

    Parameters
    ----------
    asset
        The parsed asset.
    config
        `lakana.yaml` resolved for the target environment.

    Returns
    -------
    dict
        `resolve_effects` of the project's `health:` and the asset's; empty for a view and an
        artifact, whose task runs gain no checks.
    """
    if asset.output != "table" or asset.metadata.materialize == "view":
        return {}
    return resolve_effects(config.health, asset.metadata.health)


def _unset_fields(job: JobConfig) -> set[str]:
    """Name the job fields a manifest entry leaves out.

    Parameters
    ----------
    job
        The job.

    Returns
    -------
    set of str
        ``notify`` when the job has none, so that a manifest of a project without notifications
        keeps the shape of version 5, and ``on_deploy`` when it is off, so that a project that does
        not use it keeps its manifest as it was.
    """
    unset = set() if job.notify is not None else {"notify"}
    return unset if job.on_deploy else unset | {"on_deploy"}


def _version(
    config: ResolvedProjectConfig,
    *,
    has_checks: bool,
    uses_connections: bool,
    uses_new_writes: bool = False,
    uses_model: bool = False,
    uses_measures: bool = False,
    uses_texts: bool = False,
    uses_history: bool = False,
    uses_glossary: bool = False,
    uses_health: bool = False,
    uses_features: bool = False,
    uses_batches: bool = False,
    uses_ml_models: bool = False,
    uses_drift: bool = False,
) -> int:
    """Pick the lowest manifest version that carries everything the project declares.

    Parameters
    ----------
    config
        `lakana.yaml` resolved for the target environment.
    has_checks
        Whether the project has checks.
    uses_connections
        Whether an asset declares a connection.
    uses_new_writes
        Whether an asset spells `write: append` or `merge`.
    uses_model
        Whether an asset declares a model field.
    uses_measures
        Whether an asset declares measures.
    uses_texts
        Whether the project declares `main_language`, a label or a translation.
    uses_history
        Whether an asset uses `write: history` or a reference declares `at:`.
    uses_glossary
        Whether the project has a `glossary/` folder.
    uses_health
        Whether a table asset's resolved `health:` is not empty.
    uses_features
        Whether an asset declares `kind: feature` or `time:`, or a training set.
    uses_batches
        Whether a Python asset reads an input in batches or yields its result.
    uses_ml_models
        Whether a Python asset trains a model, or `models:` is not empty.
    uses_drift
        Whether an asset declares `drift:`.

    Returns
    -------
    int
        `DRIFT_VERSION` when an asset declares `drift:`, else
        `ML_MODELS_VERSION` when a Python asset trains a model or `models:` is not empty, else
        `BATCHES_VERSION` when a Python asset uses batches, else
        `FEATURES_VERSION` when an asset declares `kind: feature`, `time:` or a training set,
        else
        `HEALTH_VERSION` when a table's `health:` is not empty, else
        `GLOSSARY_VERSION` when the project has a glossary, else
        `HISTORY_VERSION` when the project uses history, else `TEXTS_VERSION` when the project
        uses texts, else `MEASURES_VERSION` when an asset
        declares measures, else `MODEL_VERSION` when an asset
        declares a model field, else `WRITES_VERSION` when an
        asset uses the new write spelling, else `CONNECTIONS_VERSION`
        when an asset declares a connection, `NOTIFY_VERSION` when a job notifies,
        `JOBS_VERSION` with jobs, `CHECKS_VERSION` with checks, `VERSION_WITHOUT_CHECKS`
        otherwise.
    """
    if uses_drift:
        return DRIFT_VERSION
    if uses_ml_models:
        return ML_MODELS_VERSION
    if uses_batches:
        return BATCHES_VERSION
    if uses_features:
        return FEATURES_VERSION
    if uses_health:
        return HEALTH_VERSION
    if uses_glossary:
        return GLOSSARY_VERSION
    if uses_history:
        return HISTORY_VERSION
    if uses_texts:
        return TEXTS_VERSION
    if uses_measures:
        return MEASURES_VERSION
    if uses_model:
        return MODEL_VERSION
    if uses_new_writes:
        return WRITES_VERSION
    if uses_connections:
        return CONNECTIONS_VERSION
    if any(job.notify is not None for job in config.jobs.values()):
        return NOTIFY_VERSION
    if config.jobs:
        return JOBS_VERSION
    return CHECKS_VERSION if has_checks else VERSION_WITHOUT_CHECKS


def _check_entry(check: ParsedCheck) -> dict[str, Any]:
    """Write one check's manifest entry.

    Parameters
    ----------
    check
        The validated check, hand-written or generated.

    Returns
    -------
    dict
        Its entry. A generated check also has ``generated``, the header field it comes from;
        a hand-written one keeps the shape older readers know.
    """
    entry: dict[str, Any] = {
        "name": check.name,
        "table": check.table,
        "check": check.check,
        "path": check.path,
        "on_failure": check.on_failure,
        "description": check.description,
        "sql": check.sql,
        "references": list(check.references),
    }
    if check.generated is not None:
        generated: dict[str, str | bool | list[str] | None] = {
            "family": check.generated.family,
            "columns": list(check.generated.columns),
            "target": check.generated.target,
            "target_column": check.generated.target_column,
        }
        if check.generated.family == "measures":
            generated["not_over"] = list(check.generated.not_over)
            generated["aggregations"] = list(check.generated.aggregations)
        if check.generated.history:
            generated["history"] = True
        if check.generated.at is not None:
            generated["at"] = check.generated.at
        if check.generated.time is not None:
            generated["time"] = check.generated.time
        entry["generated"] = generated
    return entry


def build_manifest(
    assets: Sequence[ParsedAsset],
    graph: ProjectGraph,
    config: ResolvedProjectConfig,
    *,
    caps: RunCaps | None = None,
    lock_sha256: str | None = None,
    artifacts: frozenset[str] = frozenset(),
    package_indexes: Sequence[str] = (),
    checks: Sequence[ParsedCheck] = (),
    python: str | None = None,
    references: Mapping[str, Sequence[ResolvedReference]] | None = None,
    main_language: str | None = None,
    translations: Mapping[str, Mapping[str, Any]] | None = None,
    layers: LayersConfig | None = None,
    glossary: Mapping[str, Mapping[str, Any]] | None = None,
    training_sets: Mapping[str, Sequence[ResolvedTrainingSet]] | None = None,
    models: frozenset[str] = frozenset(),
    scoring_sets: Mapping[str, Sequence[ResolvedScoringSet]] | None = None,
    outcome_sets: Mapping[str, Sequence[ResolvedOutcomeSet]] | None = None,
) -> dict[str, Any]:
    """Build the manifest stored on a project version.

    Parameters
    ----------
    assets
        The validated assets.
    graph
        Their DAG.
    config
        `lakana.yaml` resolved for the target environment.
    caps
        Operator maximums; `RunCaps()` when `None`.
    lock_sha256
        SHA-256 of `uv.lock`; given exactly when a Python asset exists.
    artifacts
        Inputs from the catalog that are artifacts; the project's own artifact
        assets are added to it.
    package_indexes
        Names of the registered package indexes the lock takes packages from;
        recorded so that a project version shows what it depends on.
    checks
        The validated checks; the manifest has a `checks` list, sorted by name, and version
        `CHECKS_VERSION` (`JOBS_VERSION` with jobs), only when there are any. A manifest with
        jobs, connections, the new write spelling or a model carries the list even when it is
        empty.
    python
        `lakana.yaml`'s `python:`; recorded as `python` only when set, so a project without it
        keeps its manifest.
    references
        Table → its resolved references, recorded in the `model` of an asset that declares a
        model field; `None` when there are none.
    main_language
        `lakana.yaml`'s `main_language:`; recorded as `main_language` only when set.
    translations
        Table → language → its texts (`translation_entries`), recorded as each entry's
        `metadata.translations`; `None` when the project has no translation files. With
        `main_language`, a label or a translation the manifest is `TEXTS_VERSION`, or
        `HISTORY_VERSION` when an asset uses `write: history`.
    layers
        `lakana.yaml`'s `layers:`; recorded as `layers` (`LayersConfig.model_dump(mode="json")`)
        only when declared, so every other project keeps its manifest byte for byte. No version
        bump: the rules are enforced while a deploy is validated, never when a run executes.
    glossary
        Term id → its manifest form (`glossary_entries`); `None` when the project has no
        `glossary/`. Recorded as `glossary` and makes the manifest `GLOSSARY_VERSION`, even
        when empty.
    training_sets
        Table → its resolved training sets (`resolve_training_sets`); `None` when there are
        none. Recorded as `training_sets` on each Python entry that has any, which makes the
        manifest `FEATURES_VERSION`.
    models
        Inputs from the catalog or another repository that are models; the project's own model
        assets are added to it. An input of one is of kind ``model``, which makes the manifest
        `ML_MODELS_VERSION`, as a pin does.
    scoring_sets
        Table → its resolved scoring sets (`resolve_scoring_sets`); `None` when there are none.
        Recorded as `scoring_sets` on each Python entry that has any (`ML_MODELS_VERSION`).
    outcome_sets
        Table → its resolved outcome sets (`resolve_outcome_sets`); `None` when there are none.
        Recorded as `outcome_sets` on each Python entry that has any (`ML_MODELS_VERSION`).

    Returns
    -------
    dict
        JSON-serializable manifest, assets sorted by table.
    """
    caps = caps or RunCaps()
    resolved = references or {}
    known = artifacts | {asset.table for asset in assets if stores_artifact(asset.output)}
    texts = translations or {}
    uses_texts = (
        main_language is not None
        or bool(texts)
        or any(a.metadata.label is not None or a.metadata.column_labels() for a in assets)
    )
    health = {a.table: asset_health(a, config) for a in assets}
    # Only a Python asset reads a training set; a set handed in for any other table is dropped.
    sets = training_sets or {}
    trained = {a.table: tuple(sets.get(a.table, ())) for a in assets if a.kind == "python"}
    scored = {
        a.table: tuple((scoring_sets or {}).get(a.table, ())) for a in assets if a.kind == "python"
    }
    judged = {
        a.table: tuple((outcome_sets or {}).get(a.table, ())) for a in assets if a.kind == "python"
    }
    known_models = models | {a.table for a in assets if a.kind == "python" and a.output == "model"}
    reads_models = any(
        a.model_selectors or scored.get(a.table) or any(t in known_models for _, t in a.inputs)
        for a in assets
        if a.kind == "python"
    )
    version = _version(
        config,
        has_checks=bool(checks),
        uses_connections=any(asset.connections for asset in assets),
        uses_new_writes=any(asset.metadata.write in ("append", "merge") for asset in assets),
        uses_model=any(declares_model(asset.metadata) for asset in assets),
        uses_measures=any(asset.metadata.measures for asset in assets),
        uses_texts=uses_texts,
        uses_history=any(asset.metadata.write == "history" for asset in assets)
        or any(r.at is not None for refs in resolved.values() for r in refs),
        uses_glossary=glossary is not None,
        uses_health=any(health.values()),
        uses_features=any(
            asset.metadata.kind == "feature" or asset.metadata.time is not None for asset in assets
        )
        or any(trained.values()),
        uses_batches=any(
            asset.kind == "python" and (asset.batched is not None or asset.yields)
            for asset in assets
        ),
        uses_ml_models=not config.models.is_default()
        or reads_models
        or any(judged.values())
        or any(asset.kind == "python" and asset.output == "model" for asset in assets),
        uses_drift=any(asset.metadata.drift is not None for asset in assets),
    )
    manifest: dict[str, Any] = {
        "version": version,
        "assets": [
            _entry(
                asset,
                caps,
                known,
                resolved.get(asset.table, ()),
                texts.get(asset.table),
                health[asset.table],
                trained.get(asset.table, ()),
                known_models,
                scored.get(asset.table, ()),
                judged.get(asset.table, ()),
            )
            for asset in sorted(assets, key=lambda a: a.table)
        ],
        "edges": [list(edge) for edge in graph.edges],
        "external_inputs": list(graph.external_inputs),
        "config": config.model_dump(
            mode="json", exclude={"jobs", "health", "secrets_scan", "models"}
        ),
    }
    if config.jobs:
        manifest["jobs"] = {
            # `notify` and `on_deploy` only when set, so a project without them keeps its shape
            name: job.model_dump(mode="json", exclude=_unset_fields(job))
            for name, job in sorted(config.jobs.items())
        }
    if lock_sha256 is not None:
        manifest["lock_sha256"] = lock_sha256
    if python is not None:
        manifest["python"] = python
    if package_indexes:
        manifest["package_indexes"] = sorted(package_indexes)
    if main_language is not None:
        manifest["main_language"] = main_language
    if layers is not None:
        manifest["layers"] = layers.model_dump(mode="json")
    if glossary is not None:
        manifest["glossary"] = {k: dict(v) for k, v in sorted(glossary.items())}
    if not config.models.is_default():
        # `pointers` and `ab_tests` only when set, so a project without them keeps the shape
        # slice 3 wrote
        manifest["models"] = config.models.model_dump(
            mode="json",
            exclude={
                key
                for key, value in (
                    ("pointers", config.models.pointers),
                    ("ab_tests", config.models.ab_tests),
                )
                if not value
            },
        )
    lists_empty = (
        CONNECTIONS_VERSION,
        WRITES_VERSION,
        MODEL_VERSION,
        MEASURES_VERSION,
        TEXTS_VERSION,
        HISTORY_VERSION,
        GLOSSARY_VERSION,
        HEALTH_VERSION,
        FEATURES_VERSION,
        BATCHES_VERSION,
        ML_MODELS_VERSION,
    )
    if checks or config.jobs or version in lists_empty:
        manifest["checks"] = [_check_entry(check) for check in sorted(checks, key=lambda c: c.name)]
    return manifest


logger = logging.getLogger(__name__)


def manifest_assets(manifest: object) -> dict[str, dict[str, Any]]:
    """Index a manifest's assets by table name.

    A stored manifest is untrusted: another repository's damaged one must never
    break this deploy, so whatever is not a well-formed entry is skipped; one
    WARNING per call says how many were.

    Parameters
    ----------
    manifest
        A manifest.

    Returns
    -------
    dict
        Table → entry, for each entry that is a mapping with a string `table`;
        empty when the manifest is not a mapping or its `assets` is not a list.
    """
    assets = manifest.get("assets") if isinstance(manifest, Mapping) else None
    entries = assets if isinstance(assets, list) else []
    well_formed = [
        entry
        for entry in entries
        if isinstance(entry, dict) and isinstance(entry.get("table"), str)
    ]
    if len(well_formed) < len(entries):
        logger.warning(
            "A stored deploy manifest has %d malformed asset entries, which are skipped; deploy "
            "the repository again to replace it.",
            len(entries) - len(well_formed),
        )
    return {entry["table"]: entry for entry in well_formed}


def manifest_jobs(manifest: object) -> dict[str, dict[str, Any]]:
    """Index a manifest's jobs by name.

    Parameters
    ----------
    manifest
        A manifest; untrusted, like a stored one.

    Returns
    -------
    dict
        Name → entry, for each entry that is a mapping under a string name; empty for a manifest
        from before jobs or one whose `jobs` is not a mapping.
    """
    jobs = manifest.get("jobs") if isinstance(manifest, Mapping) else None
    if not isinstance(jobs, dict):
        return {}
    return {
        name: job for name, job in jobs.items() if isinstance(name, str) and isinstance(job, dict)
    }


def job_schedule(entry: Mapping[str, Any]) -> tuple[str, str] | None:
    """Read the cron expression and zone of a manifest's job entry.

    Parameters
    ----------
    entry
        The job's entry.

    Returns
    -------
    tuple of (str, str) or None
        The expression and the zone (``UTC`` when the zone is missing or not a string); `None`
        for a job without a schedule.
    """
    schedule = entry.get("schedule")
    if isinstance(schedule, dict) and isinstance(schedule.get("cron"), str):
        zone = schedule.get("timezone")
        return schedule["cron"], zone if isinstance(zone, str) else "UTC"
    return None


def job_on_deploy(entry: Mapping[str, Any]) -> bool:
    """Say whether a manifest's job entry starts after each deploy.

    Parameters
    ----------
    entry
        The job's entry; untrusted, like a stored one.

    Returns
    -------
    bool
        `True` only for the boolean ``on_deploy: true``; anything else, a damaged value included,
        is off.
    """
    return entry.get("on_deploy") is True


@dataclass(frozen=True)
class JobNotify:
    """Where a job of a deployed manifest reports a failed or recovered run.

    Parameters
    ----------
    webhook
        The name of the secret of the environment that holds the URL.
    format
        ``json``, ``slack`` or ``teams``.
    """

    webhook: str
    format: str


def job_notify(manifest: object, job: str) -> JobNotify | None:
    """Read the notification of one job from a stored manifest.

    Parameters
    ----------
    manifest
        A manifest; untrusted, like a stored one.
    job
        The job's name.

    Returns
    -------
    JobNotify or None
        The notification; `None` for a job that is not in the manifest, has none, or has one
        that is damaged (a webhook that is not text, or a format Lakana does not send).
    """
    entry = manifest_jobs(manifest).get(job)
    raw = entry.get("notify") if entry is not None else None
    if not isinstance(raw, dict):
        return None
    webhook, notify_format = raw.get("webhook"), raw.get("format")
    if not isinstance(webhook, str) or notify_format not in NOTIFY_FORMATS:
        return None
    return JobNotify(webhook, cast("str", notify_format))


def manifest_tables(manifest: object) -> set[str]:
    """List the tables a manifest produces.

    Parameters
    ----------
    manifest
        A manifest.

    Returns
    -------
    set of str
        Dotted table names: each asset's, and the tables its models write their params and
        metrics to (`manifest_tracking`).
    """
    return set(manifest_assets(manifest)) | set(manifest_tracking(manifest))


def manifest_artifacts(manifest: object) -> set[str]:
    """List the artifacts a manifest produces.

    Parameters
    ----------
    manifest
        A manifest; untrusted.

    Returns
    -------
    set of str
        Dotted names of its artifact assets; empty for a manifest from an older release.
    """
    return {
        table
        for table, entry in manifest_assets(manifest).items()
        if entry_output(entry) in VERSIONED_OUTPUTS
    }


def asset_kind(entry: object) -> str:
    """Read an asset's kind from a stored manifest entry.

    Parameters
    ----------
    entry
        One element of `manifest_json["assets"]`; anything that is not a mapping
        reads as ``sql``.

    Returns
    -------
    str
        ``python`` for a Python asset; ``sql`` otherwise, including for an
        entry deployed by an older release, which has no `kind`.
    """
    return "python" if isinstance(entry, Mapping) and entry.get("kind") == "python" else "sql"


def entry_inputs(entry: object) -> dict[str, str]:
    """Read a Python asset's declared inputs from a stored manifest entry.

    Parameters
    ----------
    entry
        One element of `manifest_json["assets"]`; anything that is not a mapping
        reads as having none.

    Returns
    -------
    dict
        Parameter to table; empty when the entry has none or they are malformed.
    """
    raw = entry.get("inputs") if isinstance(entry, Mapping) else None
    if not isinstance(raw, dict):
        return {}
    inputs: dict[str, str] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not isinstance(value, str):
            return {}
        inputs[key] = value
    return inputs


def python_entry(manifest: object, asset: str) -> Mapping[str, object] | None:
    """Find a Python asset's entry in a stored manifest.

    Parameters
    ----------
    manifest
        the `manifest_json` of a project version; untrusted.
    asset
        The dotted table name.

    Returns
    -------
    Mapping or None
        The first entry whose `table` is `asset`, if it is a mapping of kind
        ``python``; `None` for no such entry, a malformed manifest or an
        entry of another kind.
    """
    assets = manifest.get("assets") if isinstance(manifest, dict) else None
    for entry in assets if isinstance(assets, list) else []:
        if isinstance(entry, dict) and entry.get("table") == asset:
            return entry if entry.get("kind") == "python" else None
    return None


def entry_output(entry: object) -> str:
    """Read what an asset produces from a stored manifest entry.

    Parameters
    ----------
    entry
        One element of `manifest_json["assets"]`; untrusted.

    Returns
    -------
    str
        ``artifact`` for a Python asset declared with ``output="artifact"``, ``model`` for one
        declared with ``output="model"``; ``table`` otherwise, including for an entry deployed
        by an older release.
    """
    output = entry.get("output") if isinstance(entry, Mapping) else None
    if asset_kind(entry) == "python" and isinstance(output, str) and output in VERSIONED_OUTPUTS:
        return output
    return "table"


def entry_tracking(entry: object) -> tuple[str, ...]:
    """Read the tables a model asset's params and metrics are written to.

    Parameters
    ----------
    entry
        One element of `manifest_json["assets"]`; untrusted.

    Returns
    -------
    tuple of str
        ``<model>__params`` and ``<model>__metrics`` for a Python asset declared with
        ``output="model"``, named from its `table` (`tracking_names`), never from its stored
        `tracking`; empty for every other entry.
    """
    if entry_output(entry) != "model":
        return ()
    assert isinstance(entry, Mapping)  # nosec B101 -- `entry_output` read a mapping
    table = entry.get("table")
    return tracking_names(table) if isinstance(table, str) else ()


def manifest_tracking(manifest: object) -> dict[str, str]:
    """Map the tables a manifest's models write their params and metrics to, to the model.

    Parameters
    ----------
    manifest
        A manifest; untrusted.

    Returns
    -------
    dict
        Dotted tracking table to the dotted model; empty for a manifest without a model.
    """
    return {
        name: table
        for table, entry in manifest_assets(manifest).items()
        for name in entry_tracking(entry)
    }


def entry_keep_versions(entry: object) -> int | None:
    """Read an artifact asset's retention from a stored manifest entry.

    Parameters
    ----------
    entry
        One element of `manifest_json["assets"]`; untrusted.

    Returns
    -------
    int or None
        How many live versions to keep; `None` (keep all) unless the entry is
        an artifact asset whose `keep_versions` is an integer from 1 to
        `MAX_KEEP_VERSIONS` (2**31 - 1). A larger value, like any other
        malformed one, reads as "keep all".
    """
    value = entry.get("keep_versions") if isinstance(entry, Mapping) else None
    if (
        entry_output(entry) not in VERSIONED_OUTPUTS
        or isinstance(value, bool)
        or not isinstance(value, int)
    ):
        return None
    return value if 1 <= value <= MAX_KEEP_VERSIONS else None


def entry_decimals(entry: object) -> str:
    """Read how SQL decimals reach a Python asset from a stored manifest entry.

    Parameters
    ----------
    entry
        One element of `manifest_json["assets"]`; untrusted.

    Returns
    -------
    str
        ``exact`` for a Python entry that says so; ``float`` for every other
        entry, including one deployed before the option existed and one whose
        value is anything but ``exact``.
    """
    value = entry.get("decimals") if isinstance(entry, Mapping) else None
    return "exact" if asset_kind(entry) == "python" and value == "exact" else DEFAULT_DECIMALS


def entry_write(entry: object) -> tuple[str, tuple[str, ...], str | None]:
    """Read how a run writes an asset's table from a stored manifest entry.

    Parameters
    ----------
    entry
        One element of `manifest_json["assets"]`; untrusted.

    Returns
    -------
    tuple
        ``(write, key, watermark)``. An entry with a string `write` returns it as stored, also
        one that is not ``replace``, ``append`` or ``merge``, so that a reader refuses what it
        does not know rather than replace the table; `key` is the strings of a list of strings
        (empty otherwise) and `watermark` a string or `None`. An entry from before `write`
        reads ``("append", (), incremental_key)`` for ``materialize: incremental`` and
        ``("replace", (), None)`` otherwise.
    """
    if not isinstance(entry, Mapping):
        return "replace", (), None
    write = entry.get("write")
    if not isinstance(write, str):
        if entry.get("materialize") != "incremental":
            return "replace", (), None
        column = entry.get("incremental_key")
        return "append", (), column if isinstance(column, str) else None
    raw_key = entry.get("key")
    key = (
        tuple(raw_key)
        if isinstance(raw_key, list) and all(isinstance(column, str) for column in raw_key)
        else ()
    )
    watermark = entry.get("watermark")
    return write, key, watermark if isinstance(watermark, str) else None


def entry_history(entry: object) -> HistorySpec | None:
    """Read how a history asset's run writes, from a stored manifest entry.

    Parameters
    ----------
    entry
        One element of `manifest_json["assets"]`; untrusted.

    Returns
    -------
    HistorySpec or None
        The spec of an entry whose `write` is ``history`` with a key and a readable `history`
        mapping; `None` otherwise, which a reader treats as "not a history entry" (the worker
        refuses a history write without it).
    """
    if not isinstance(entry, Mapping):
        return None
    write, key, _ = entry_write(entry)
    raw = entry.get("history")
    if write != "history" or not isinstance(raw, Mapping):
        return None
    return HistorySpec.from_json(
        {
            "key": list(key),
            "valid_from": raw.get("valid_from"),
            "close_missing": raw.get("close_missing"),
        }
    )


@dataclass(frozen=True)
class EntryModel:
    """What a stored manifest entry says about the asset's model.

    Parameters
    ----------
    kind
        One of `MODEL_KINDS`, or `None`.
    grain
        The grain, or `None`.
    key
        The key columns (`entry_write`'s key).
    key_none
        Whether the asset declares `key: none`.
    references
        The resolved references.
    checks
        Check family → failure mode.
    measures
        The readable measures, sorted by column; empty for an entry without them.
    time
        The feature or fact's `time:` column, or `None`.
    """

    kind: str | None
    grain: str | None
    key: tuple[str, ...]
    key_none: bool
    references: tuple[ResolvedReference, ...]
    checks: dict[str, str]
    measures: tuple[MeasureEntry, ...] = ()
    time: str | None = None


def entry_model(entry: object) -> EntryModel | None:
    """Read an asset's model from a stored manifest entry.

    Parameters
    ----------
    entry
        One element of `manifest_json["assets"]`; untrusted.

    Returns
    -------
    EntryModel or None
        `None` for an entry without a `model` mapping. Otherwise each value that is not what a
        deploy writes reads as absent: a `kind` outside `MODEL_KINDS`, a `grain` that is not a
        string, a `key_none` other than `true`, a reference that is not a mapping of three
        strings, a check family or mode Lakana does not know, a measure
        `read_measure_entries` cannot read, and a `time` that is not a non-empty string.
    """
    raw = entry.get("model") if isinstance(entry, Mapping) else None
    if not isinstance(raw, Mapping):
        return None
    kind, grain, time = raw.get("kind"), raw.get("grain"), raw.get("time")
    items = raw.get("references")
    references = tuple(
        ResolvedReference(
            item["column"],
            item["target"],
            item["target_column"],
            item["at"] if isinstance(item.get("at"), str) else None,
        )
        for item in (items if isinstance(items, list) else [])
        if isinstance(item, Mapping)
        and all(isinstance(item.get(k), str) for k in ("column", "target", "target_column"))
    )
    checks = raw.get("checks")
    return EntryModel(
        kind=kind if isinstance(kind, str) and kind in MODEL_KINDS else None,
        grain=grain if isinstance(grain, str) else None,
        key=entry_write(entry)[1],
        key_none=raw.get("key_none") is True,
        references=references,
        checks={
            family: mode
            for family, mode in (checks.items() if isinstance(checks, Mapping) else ())
            if family in CHECK_FAMILIES and isinstance(mode, str) and mode in CHECK_MODES
        },
        measures=read_measure_entries(raw.get("measures")),
        time=time if isinstance(time, str) and time else None,
    )


@dataclass(frozen=True)
class EntryConnections:
    """What a stored manifest entry says about connections.

    Parameters
    ----------
    names
        Every distinct string the entry names as a connection, in order; for a malformed value
        too (a bare string counts as one name), so that a reader that must fail safe can treat
        them as declared.
    readable
        Whether the value is what a deploy writes: absent, or a list of distinct valid names.
    """

    names: tuple[str, ...]
    readable: bool


def read_entry_connections(entry: object) -> EntryConnections:
    """Read the connections a Python asset declares from a stored manifest entry, failing safe.

    Parameters
    ----------
    entry
        One element of `manifest_json["assets"]`; untrusted.

    Returns
    -------
    EntryConnections
        Nothing (and readable) for an entry that is not a Python asset or has no
        `connections`; otherwise the string names and whether the value is well-formed.
    """
    raw = (
        entry.get("connections")
        if asset_kind(entry) == "python" and isinstance(entry, Mapping)
        else None
    )
    if raw is None:
        return EntryConnections((), readable=True)
    if isinstance(raw, str):
        return EntryConnections((raw,), readable=False)
    if not isinstance(raw, list):
        return EntryConnections((), readable=False)
    names = tuple(dict.fromkeys(name for name in raw if isinstance(name, str)))
    readable = len(names) == len(raw) and all(NAME.match(name) for name in names)
    return EntryConnections(names, readable)


def entry_connections(entry: object) -> tuple[str, ...]:
    """Read the connections a Python asset declares from a stored manifest entry.

    Parameters
    ----------
    entry
        One element of `manifest_json["assets"]`; untrusted.

    Returns
    -------
    tuple of str
        The names; empty for an entry that is not a Python asset, one deployed before
        connections, and one whose value is not a list of distinct valid connection names
        (logged once per such entry, without its content). A reader that must fail safe uses
        `read_entry_connections`.
    """
    read = read_entry_connections(entry)
    if read.readable:
        return read.names
    logger.warning(
        "A stored deploy manifest has an asset entry whose connections cannot be read; it is "
        "read as declaring none. Deploy the repository again to replace it."
    )
    return ()


def entry_input_kinds(entry: object) -> dict[str, str]:
    """Read the kind of each declared input from a stored manifest entry.

    Parameters
    ----------
    entry
        One element of `manifest_json["assets"]`; untrusted.

    Returns
    -------
    dict
        Parameter to ``table``, ``artifact`` or ``model``, for exactly the parameters
        of `entry_inputs`. Anything but the string ``artifact`` or ``model`` reads as
        ``table``.
    """
    raw = entry.get("input_kinds") if isinstance(entry, Mapping) else None
    kinds = raw if isinstance(raw, dict) else {}
    return {
        parameter: kind if (kind := kinds.get(parameter)) in ("artifact", "model") else "table"
        for parameter in entry_inputs(entry)
    }


def _strings(raw: object) -> tuple[str, ...] | None:
    """Read a stored list of strings.

    Parameters
    ----------
    raw
        The stored value; untrusted.

    Returns
    -------
    tuple of str or None
        Its strings in order; `None` unless it is a list of strings only.
    """
    if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
        return None
    return tuple(raw)


_TRAINING_SET_KEYS = frozenset({"spine", "time", "features"})
_FEATURE_KEYS = frozenset({"table", "key", "time", "columns"})


def _stored_feature(raw: object) -> FeatureJoin | None:
    """Read one stored feature table of a training set.

    Parameters
    ----------
    raw
        One element of a stored training set's `features`; untrusted.

    Returns
    -------
    FeatureJoin or None
        The join; `None` unless it is a mapping of exactly `table` (a string), `key` (a
        non-empty list of strings), `time` (a string or null) and `columns` (a list of strings
        or null), with no empty string anywhere: an empty key would join every spine row to
        every feature row.
    """
    if not isinstance(raw, dict) or raw.keys() != _FEATURE_KEYS:
        return None
    table, time, raw_columns = raw["table"], raw["time"], raw["columns"]
    key = _strings(raw["key"])
    columns = None if raw_columns is None else _strings(raw_columns)
    if (
        not isinstance(table, str)
        or key is None
        or not (time is None or isinstance(time, str))
        or (raw_columns is not None and columns is None)
    ):
        return None
    if not table or not key or time == "" or "" in key or "" in (columns or ()):
        return None
    return FeatureJoin(table, key, time, columns)


def _stored_training_set(parameter: object, raw: object) -> ResolvedTrainingSet | None:
    """Read one stored training set.

    Parameters
    ----------
    parameter
        Its key in `training_sets`; untrusted.
    raw
        Its value; untrusted.

    Returns
    -------
    ResolvedTrainingSet or None
        The training set; `None` unless `parameter` is a string and `raw` a mapping of exactly
        `spine` and `time` (non-empty strings) and `features` (a non-empty list of stored
        features).
    """
    if not isinstance(parameter, str) or not isinstance(raw, dict):
        return None
    if raw.keys() != _TRAINING_SET_KEYS:
        return None
    spine, time, stored = raw["spine"], raw["time"], raw["features"]
    if not isinstance(spine, str) or not isinstance(time, str) or not spine or not time:
        return None
    if not isinstance(stored, list) or not stored:
        return None
    features = tuple(_stored_feature(item) for item in stored)
    if any(feature is None for feature in features):
        return None
    return ResolvedTrainingSet(parameter, spine, time, cast("tuple[FeatureJoin, ...]", features))


def entry_training_sets(entry: object) -> dict[str, ResolvedTrainingSet] | None:
    """Read a Python asset's training sets from a stored manifest entry.

    What the task's token may read is decided from this, so it reads all or nothing: a value
    that is not exactly the shape `build_manifest` writes is never read in part.

    Parameters
    ----------
    entry
        One element of `manifest_json["assets"]`; untrusted.

    Returns
    -------
    dict or None
        Parameter → its training set; `{}` for an entry without the key (and for anything that
        is not a mapping); `None` when the key is there but not exactly this shape (every
        string a non-empty string, every list a list of them, at least one feature and one key
        column per feature).
    """
    if not isinstance(entry, Mapping) or "training_sets" not in entry:
        return {}
    raw = entry["training_sets"]
    if not isinstance(raw, dict):
        return None
    read: dict[str, ResolvedTrainingSet] = {}
    for parameter, stored in raw.items():
        training_set = _stored_training_set(parameter, stored)
        if training_set is None:
            return None
        read[training_set.parameter] = training_set
    return read


_OUTCOME_SET_KEYS = frozenset(
    {"spine", "outcome", "key", "time", "outcome_time", "within", "at", "settle", "columns", "name"}
)


def _seconds(raw: object, low: int) -> int | None:
    """Read a stored duration in seconds.

    Parameters
    ----------
    raw
        The stored value; untrusted.
    low
        The fewest seconds allowed.

    Returns
    -------
    int or None
        The seconds; `None` unless an integer from `low` to `MAX_OUTCOME_SECONDS`.
    """
    if isinstance(raw, bool) or not isinstance(raw, int):
        return None
    return raw if low <= raw <= MAX_OUTCOME_SECONDS else None


def _named(raw: object) -> bool:
    """Say whether a stored value is a non-empty string.

    Parameters
    ----------
    raw
        The stored value; untrusted.

    Returns
    -------
    bool
        The answer.
    """
    return isinstance(raw, str) and bool(raw)


def _stored_outcome_set(parameter: object, raw: object) -> ResolvedOutcomeSet | None:
    """Read one stored outcome set.

    Parameters
    ----------
    parameter
        Its key in `outcome_sets`; untrusted.
    raw
        Its value; untrusted.

    Returns
    -------
    ResolvedOutcomeSet or None
        The outcome set; `None` unless `parameter` is a string and `raw` a mapping of exactly the
        keys `_outcome_set_entry` writes: `spine`, `outcome`, `outcome_time` and `name` non-empty
        strings (`name` as `outcome_set` accepts it), `key` 1 to `MAX_OUTCOME_KEY` non-empty
        strings, `columns` at most `MAX_OUTCOME_COLUMNS` of them, `settle` whole seconds from 0
        to 3660 days, and either `within` (1 s to 3660 days) with a `time`, or `at` without a
        `time`.
    """
    if not isinstance(parameter, str) or not isinstance(raw, dict):
        return None
    if raw.keys() != _OUTCOME_SET_KEYS:
        return None
    key, columns = _strings(raw["key"]), _strings(raw["columns"])
    within, settle = raw["within"], _seconds(raw["settle"], 0)
    at, time, name = raw["at"], raw["time"], raw["name"]
    named = all(_named(raw[field]) for field in ("spine", "outcome", "outcome_time"))
    if (
        not named
        or not isinstance(name, str)
        or OUTCOME_NAME.fullmatch(name) is None
        or key is None
        or not 1 <= len(key) <= MAX_OUTCOME_KEY
        or columns is None
        or len(columns) > MAX_OUTCOME_COLUMNS
        or "" in (*key, *columns)
        or settle is None
    ):
        return None
    if within is not None:
        if _seconds(within, 1) is None or at is not None or not _named(time):
            return None
    elif not _named(at) or time is not None:
        return None
    return ResolvedOutcomeSet(
        parameter=parameter,
        spine=raw["spine"],
        outcome=raw["outcome"],
        key=key,
        time=time,
        outcome_time=raw["outcome_time"],
        within=within,
        at=at,
        settle=settle,
        columns=columns,
        name=name,
    )


def entry_outcome_sets(entry: object) -> dict[str, ResolvedOutcomeSet] | None:
    """Read a Python asset's outcome sets from a stored manifest entry.

    What the task's token may read is decided from this, so it reads all or nothing, as
    `entry_training_sets` does.

    Parameters
    ----------
    entry
        One element of `manifest_json["assets"]`; untrusted.

    Returns
    -------
    dict or None
        Parameter → its outcome set; `{}` for an entry without the key (and for anything that
        is not a mapping); `None` when the key is there but not exactly the shape
        `build_manifest` writes (`_stored_outcome_set`).
    """
    if not isinstance(entry, Mapping) or "outcome_sets" not in entry:
        return {}
    raw = entry["outcome_sets"]
    if not isinstance(raw, dict):
        return None
    read: dict[str, ResolvedOutcomeSet] = {}
    for parameter, stored in raw.items():
        outcome = _stored_outcome_set(parameter, stored)
        if outcome is None:
            return None
        read[outcome.parameter] = outcome
    return read


_SELECTOR_KEYS = frozenset({"act", "version", "shadow"})
_SPLIT_SELECTOR_KEYS = _SELECTOR_KEYS | {"split"}
_MAX_SHADOWS = 15
_MAX_SPLIT_COLUMNS = 4


def _pointer_name(value: object) -> bool:
    """Say whether a stored value is a pointer's name.

    Parameters
    ----------
    value
        The stored value; untrusted.

    Returns
    -------
    bool
        True for a string `POINTER_PATTERN` matches that is no reserved name.
    """
    return (
        isinstance(value, str)
        and POINTER_PATTERN.match(value) is not None
        and value not in RESERVED_POINTERS
    )


def _stored_split(act: object, split: object) -> bool:
    """Say whether a stored selector's ``split`` reads.

    Parameters
    ----------
    act
        The selector's stored ``act``; untrusted.
    split
        Its stored ``split``; untrusted.

    Returns
    -------
    bool
        True for 1 to 4 distinct non-empty column names on a selector with `act`.
    """
    return (
        act is not None
        and isinstance(split, list)
        and 1 <= len(split) <= _MAX_SPLIT_COLUMNS
        and all(isinstance(column, str) and column for column in split)
        and len(set(split)) == len(split)
    )


def _stored_selector(parameter: str, raw: object) -> ModelSelector | None:
    """Read one stored model selector.

    Parameters
    ----------
    parameter
        Its parameter.
    raw
        Its value; untrusted.

    Returns
    -------
    ModelSelector or None
        The selector; `None` unless `raw` is exactly ``{"act", "version", "shadow"}`` with a
        pointer name or null, a version from 1 to 2147483647 or null (not both set), and a list
        of at most 15 distinct pointer names other than `act`, empty without `act`; and, with
        `act`, perhaps ``split``: 1 to 4 distinct column names.
    """
    if not isinstance(raw, dict) or raw.keys() not in (_SELECTOR_KEYS, _SPLIT_SELECTOR_KEYS):
        return None
    split = raw.get("split", [])
    if "split" in raw and not _stored_split(raw["act"], split):
        return None
    act, version, shadow = raw["act"], raw["version"], raw["shadow"]
    if act is not None and not _pointer_name(act):
        return None
    if version is not None and (
        isinstance(version, bool)
        or not isinstance(version, int)
        or not 1 <= version <= bounds.MAX_INT32
    ):
        return None
    if act is not None and version is not None:
        return None
    if not isinstance(shadow, list) or len(shadow) > _MAX_SHADOWS:
        return None
    if (shadow and act is None) or not all(_pointer_name(name) for name in shadow):
        return None
    if len({act, *shadow}) != len(shadow) + 1:
        return None
    return ModelSelector(
        parameter, act=act, version=version, shadow=tuple(shadow), split=tuple(split)
    )


def entry_model_selectors(entry: object) -> dict[str, ModelSelector] | None:
    """Read which version or pointers each model input of a Python asset reads.

    What a pointer resolves to decides which model a task loads and which tables its scoring
    set reads, so it reads all or nothing. A manifest written before `model_selectors` keeps
    its pins in `model_pins` (``{"<parameter>": <version>}``), read as version selectors.

    Parameters
    ----------
    entry
        One element of `manifest_json["assets"]`; untrusted.

    Returns
    -------
    dict or None
        Parameter → its selector; `{}` for an entry with neither key (and for anything that is
        not a mapping); `None` when a key is there but is not exactly a mapping of model inputs
        of the entry (`entry_input_kinds` says ``model``) to the shape `build_manifest` writes,
        or both keys are, so a damaged entry never reads another version than it says.
    """
    if not isinstance(entry, Mapping):
        return {}
    if "model_selectors" in entry and "model_pins" in entry:
        return None
    kinds = entry_input_kinds(entry)
    if "model_pins" in entry:
        pins = entry["model_pins"]
        if not isinstance(pins, dict):
            return None
        raw: object = {
            parameter: {"act": None, "version": version, "shadow": []}
            for parameter, version in pins.items()
        }
    elif "model_selectors" in entry:
        raw = entry["model_selectors"]
    else:
        return {}
    if not isinstance(raw, dict):
        return None
    read: dict[str, ModelSelector] = {}
    for parameter, stored in raw.items():
        if kinds.get(parameter) != "model":
            return None
        selector = _stored_selector(parameter, stored)
        if selector is None:
            return None
        read[parameter] = selector
    return read


_PREDICTIONS_KEYS = frozenset({"model", "columns"})
_PREDICTION_ROLES = frozenset({"version", "pointer", "act", "scored_at"})
_TEST_PREDICTION_ROLES = _PREDICTION_ROLES | {"test", "group"}


def entry_predictions(entry: object) -> tuple[bool, PredictionsDecl | None]:
    """Read the columns Lakana adds to a scoring asset's rows.

    Parameters
    ----------
    entry
        One element of `manifest_json["assets"]`; untrusted.

    Returns
    -------
    tuple
        Whether the entry reads, and its columns (`None` without the key, or when it does not
        read). The key reads only as exactly ``{"model", "columns"}`` with a model input of the
        entry and ``version``, ``pointer``, ``act`` and ``scored_at`` (and perhaps both ``test``
        and ``group``, not both null) each a non-empty string or null, distinct and not all
        null.
    """
    if not isinstance(entry, Mapping) or "predictions" not in entry:
        return True, None
    raw = entry["predictions"]
    if not isinstance(raw, dict) or raw.keys() != _PREDICTIONS_KEYS:
        return False, None
    model, columns = raw["model"], raw["columns"]
    if not isinstance(model, str) or entry_input_kinds(entry).get(model) != "model":
        return False, None
    if not isinstance(columns, dict) or columns.keys() not in (
        _PREDICTION_ROLES,
        _TEST_PREDICTION_ROLES,
    ):
        return False, None
    if columns.keys() == _TEST_PREDICTION_ROLES and columns["test"] is columns["group"] is None:
        return False, None
    named = [name for name in columns.values() if name is not None]
    if not named or not all(isinstance(name, str) and name for name in named):
        return False, None
    if len(set(named)) != len(named):
        return False, None
    return True, PredictionsDecl(
        version=columns["version"],
        pointer=columns["pointer"],
        act=columns["act"],
        scored_at=columns["scored_at"],
        test=columns.get("test"),
        group=columns.get("group"),
        model=model,
    )


_SCORING_SET_KEYS = frozenset({"spine", "time", "model", "features"})


def _stored_scoring_set(
    parameter: object, raw: object, entry: Mapping[str, object]
) -> ResolvedScoringSet | None:
    """Read one stored scoring set.

    Parameters
    ----------
    parameter
        Its key in `scoring_sets`; untrusted.
    raw
        Its value; untrusted.
    entry
        The entry, whose `inputs` and `input_kinds` name the model.

    Returns
    -------
    ResolvedScoringSet or None
        The scoring set; `None` unless `parameter` is a string that is no input of the entry and
        `raw` a mapping of exactly `spine` (a non-empty string), `time` (one or null), `model`
        (an input of kind ``model``) and `features` (a non-empty list of stored features), and
        optionally `pointed` (a non-empty list of distinct non-empty strings) and `drift`
        (``false``).
    """
    if not isinstance(parameter, str) or not isinstance(raw, dict):
        return None
    inputs = entry_inputs(entry)
    if set(raw.keys()) - {"pointed", "drift"} != _SCORING_SET_KEYS or parameter in inputs:
        return None
    if "drift" in raw and raw["drift"] is not False:
        return None
    pointed = raw.get("pointed", [])
    if "pointed" in raw and not (
        isinstance(pointed, list)
        and pointed
        and all(isinstance(table, str) and table for table in pointed)
        and len(set(pointed)) == len(pointed)
    ):
        return None
    spine, time, model, stored = raw["spine"], raw["time"], raw["model"], raw["features"]
    if not isinstance(spine, str) or not spine or not (time is None or isinstance(time, str)):
        return None
    if time == "" or not isinstance(model, str) or entry_input_kinds(entry).get(model) != "model":
        return None
    if not isinstance(stored, list) or not stored:
        return None
    features = tuple(_stored_feature(item) for item in stored)
    if any(feature is None for feature in features):
        return None
    return ResolvedScoringSet(
        parameter,
        spine,
        time,
        model,
        inputs[model],
        cast("tuple[FeatureJoin, ...]", features),
        tuple(sorted(pointed)),
        drift="drift" not in raw,
    )


def entry_scoring_sets(entry: object) -> dict[str, ResolvedScoringSet] | None:
    """Read a Python asset's scoring sets from a stored manifest entry.

    What the task's token may read is decided from this, so it reads all or nothing, as
    `entry_training_sets` does.

    Parameters
    ----------
    entry
        One element of `manifest_json["assets"]`; untrusted.

    Returns
    -------
    dict or None
        Parameter → its scoring set; `{}` for an entry without the key (and for anything that
        is not a mapping); `None` when the key is there but not exactly the shape
        `build_manifest` writes.
    """
    if not isinstance(entry, Mapping) or "scoring_sets" not in entry:
        return {}
    raw = entry["scoring_sets"]
    if not isinstance(raw, dict):
        return None
    read: dict[str, ResolvedScoringSet] = {}
    for parameter, stored in raw.items():
        scoring = _stored_scoring_set(parameter, stored, entry)
        if scoring is None:
            return None
        read[scoring.parameter] = scoring
    return read


def entry_batched(entry: object) -> dict[str, int] | None:
    """Read the input a Python asset reads in batches from a stored manifest entry.

    Parameters
    ----------
    entry
        One element of `manifest_json["assets"]`; untrusted.

    Returns
    -------
    dict or None
        The parameter to the rows of one batch; `{}` for an entry without the key (and for
        anything that is not a mapping); `None` when the key is there but is not exactly one
        parameter that is an input, a training, scoring or outcome set of the entry, to
        ``{"rows": int}`` from `MIN_BATCH_ROWS` to `MAX_BATCH_ROWS`.
    """
    if not isinstance(entry, Mapping) or "batched" not in entry:
        return {}
    raw = entry["batched"]
    training_sets = entry_training_sets(entry)
    scoring_sets = entry_scoring_sets(entry)
    outcome_sets = entry_outcome_sets(entry)
    if (
        not isinstance(raw, dict)
        or len(raw) != 1
        or training_sets is None
        or scoring_sets is None
        or outcome_sets is None
    ):
        return None
    ((parameter, stored),) = raw.items()
    rows = stored.get("rows") if isinstance(stored, dict) and stored.keys() == {"rows"} else None
    if (
        parameter not in {*entry_inputs(entry), *training_sets, *scoring_sets, *outcome_sets}
        or isinstance(rows, bool)
        or not isinstance(rows, int)
        or not MIN_BATCH_ROWS <= rows <= MAX_BATCH_ROWS
    ):
        return None
    return {parameter: rows}


def entry_yields(entry: object) -> bool | None:
    """Read whether a Python asset's function yields its result in batches.

    Parameters
    ----------
    entry
        One element of `manifest_json["assets"]`; untrusted.

    Returns
    -------
    bool or None
        `False` for an entry without the key (and for anything that is not a mapping); `None`
        when the key is not a boolean, or is true on an artifact asset or with a write other
        than ``replace`` or ``append``, which only a damaged entry can say.
    """
    if not isinstance(entry, Mapping) or "yields" not in entry:
        return False
    yields = entry["yields"]
    if not isinstance(yields, bool):
        return None
    if yields and (
        (isinstance(entry.get("output"), str) and entry["output"] in VERSIONED_OUTPUTS)
        or entry_write(entry)[0] not in ("replace", "append")
    ):
        return None
    return yields


def manifest_models_config(manifest: object) -> ModelsConfig | None:
    """Read what a project trusts about models from a stored manifest.

    Parameters
    ----------
    manifest
        A manifest; untrusted.

    Returns
    -------
    ModelsConfig or None
        The top-level `models`, or the default (nothing trusted) when absent; `None` when the
        manifest is not a mapping or its `models` does not validate, so a caller treats the
        project version as damaged rather than trusting more than it declared.
    """
    if not isinstance(manifest, Mapping):
        return None
    raw = manifest.get("models")
    if raw is None:
        return ModelsConfig()
    try:
        return ModelsConfig.model_validate(raw)
    except pydantic.ValidationError:
        return None


def manifest_lock_sha256(manifest: Mapping[str, object]) -> str | None:
    """Read the lock digest from a stored manifest.

    Parameters
    ----------
    manifest
        A manifest.

    Returns
    -------
    str or None
        The digest, or `None` when absent or not a lower-case SHA-256 hex
        string (it becomes a directory name in the venv cache).
    """
    value = manifest.get("lock_sha256")
    return value if isinstance(value, str) and SHA256_HEX.match(value) else None


def manifest_python(manifest: Mapping[str, object]) -> str | None:
    """Read the Python a project's tasks run on from a stored manifest.

    Parameters
    ----------
    manifest
        A manifest.

    Returns
    -------
    str or None
        One of `SUPPORTED_TASK_PYTHONS`; `None` when absent or anything else (no release writes
        another value), which means the worker's own Python.
    """
    value = manifest.get("python")
    return value if isinstance(value, str) and value in SUPPORTED_TASK_PYTHONS else None


_SUBJECT_FIELDS = {
    "table": ("label", "description", "grain"),
    "column": ("label", "description"),
    "measure": ("label", "description"),
}
_MAX_NAME_BYTES = 1024


@dataclass(frozen=True)
class EntryText:
    """One translated text of a manifest entry.

    Parameters
    ----------
    subject
        ``table``, ``column`` or ``measure``.
    name
        ``""`` for the table, else the column.
    field
        ``label``, ``description`` or ``grain`` (the table only).
    text
        The text.
    """

    subject: str
    name: str
    field: str
    text: str


def _entry_texts(subject: str, name: str, form: object) -> list[EntryText]:
    """Read the texts of one subject from an untrusted mapping.

    Parameters
    ----------
    subject
        ``table``, ``column`` or ``measure``.
    name
        Its name.
    form
        What the manifest holds for it.

    Returns
    -------
    list of EntryText
        The non-blank string texts of the subject's fields; anything else left out.
    """
    if not isinstance(form, Mapping) or len(name.encode()) > _MAX_NAME_BYTES:
        return []
    return [
        EntryText(subject, name, field, text)
        for field in _SUBJECT_FIELDS[subject]
        if isinstance(text := form.get(field), str) and text.strip()
    ]


def entry_translations(entry: object) -> dict[str, tuple[EntryText, ...]]:
    """Read an entry's translations back, failing safe on untrusted values.

    Parameters
    ----------
    entry
        One manifest entry.

    Returns
    -------
    dict
        Canonical language → its texts: the table's, then each column's, then each measure's,
        in the manifest's order. A non-canonical language, a non-mapping, a non-string or blank
        text, or a name over 1,024 bytes reads as absent.
    """
    metadata = entry.get("metadata") if isinstance(entry, Mapping) else None
    raw = metadata.get("translations") if isinstance(metadata, Mapping) else None
    if not isinstance(raw, Mapping):
        return {}
    result: dict[str, tuple[EntryText, ...]] = {}
    for language, form in raw.items():
        if not isinstance(language, str) or canonical_language(language) != language:
            continue
        if not isinstance(form, Mapping):
            continue
        texts = _entry_texts("table", "", form)
        for part, subject in (("columns", "column"), ("measures", "measure")):
            pairs = form.get(part)
            for name, pair in pairs.items() if isinstance(pairs, Mapping) else ():
                if isinstance(name, str):
                    texts += _entry_texts(subject, name, pair)
        if texts:
            result[language] = tuple(texts)
    return result


def manifest_main_language(manifest: object) -> str | None:
    """Read a manifest's declared main language.

    Parameters
    ----------
    manifest
        A stored manifest; untrusted.

    Returns
    -------
    str or None
        The canonical tag, or `None` when absent or not canonical.
    """
    value = manifest.get("main_language") if isinstance(manifest, Mapping) else None
    return value if isinstance(value, str) and canonical_language(value) == value else None


def manifest_layers(manifest: object) -> LayersConfig | None:
    """Read a manifest's declared layer rules back, failing safe.

    Parameters
    ----------
    manifest
        A stored manifest; untrusted.

    Returns
    -------
    LayersConfig or None
        The rules; `None` when the manifest has none or they do not validate as `lakana.yaml`
        would have them (a missing layer or rule, an unknown value, `kinds: []` or `any`).
    """
    raw = manifest.get("layers") if isinstance(manifest, Mapping) else None
    if raw is None:
        return None
    try:
        return LayersConfig.model_validate(raw)
    except pydantic.ValidationError:
        return None
