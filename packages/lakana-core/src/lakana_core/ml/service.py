"""The model registry: model versions in the artifact store, with their training record.

A model is an artifact whose versions each carry an `MlModelVersion` row: what it was trained on
(the snapshots of the tables its training reads saw, its training sets and features), how it is
stored (the format, and whether loading it runs code) and its params and metrics. There is no
separate store: the version is an artifact version, added by the artifact service's own commit
(`ArtifactService._commit_version`), and the row is written in the same transaction.

**Who may store a version.** Only the bound task token of a running attempt of the asset that
declares ``output="model"`` for this name (`lakana_core.ml.identity.model_task`), and only through
`commit_model`. Everyone else is refused after the artifact's own authorization, so a caller who
may not write the name learns nothing more; the plain artifact upload and commit refuse a model
(`ArtifactService._refuse_model`).

**The record is untrusted.** The task's code made it. `parse_model_record` bounds it; the query
runs it names must each be a read of this very attempt (`MODEL_READ_NOT_YOURS`), and only their
own stored `read_snapshots` and `restricted_tables` reach the row and the lineage; a training set
must name the tables the deployed project version records for it. `runs_code` is the server's
word, from the format.

**Params and metrics in SQL.** After the version's transaction, the commit appends the version's
params and metrics to ``<model>__params`` and ``<model>__metrics`` (`lakana_core.ml.tracking`),
as the model's task. A failure there leaves the version stored with ``tracked`` false; a repeated
commit writes what is missing, and nothing twice.

**What a reader sees.** A version's record names tables (the training sets, the inputs and the
base tables behind a view an input read) and says where a row filter or column mask applied to
the trainer. Every read filters it for its reader (`_Shown`): a table is named only to a reader
with `READ_TABLE` on it, without a placeholder or a count, and `restricted` lists a table only to
a reader who may see policies (`MANAGE_POLICY`) and may read that table, the rule of the metadata
graph's policy nodes. Anyone else gets an empty `restricted`, the same answer as when no policy
applied, so a reader never learns that a filter or mask exists.
"""

from __future__ import annotations

import dataclasses
import logging
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from lakana_core.ab import read as ab_read
from lakana_core.ab.read import AbTestHistoryEntry, AbTestRunPage, AbTestStatus, AbTestView
from lakana_core.artifacts.service import (
    ArtifactService,
    ArtifactSource,
    VersionView,
    environment_artifacts,
)
from lakana_core.artifacts.store import run_input_version
from lakana_core.audit.service import AuditService
from lakana_core.auth import (
    Action,
    AuthorizationService,
    BoundTask,
    PrincipalRef,
    Securable,
    permits_each,
)
from lakana_core.catalog.graph_service import GraphService
from lakana_core.catalog.identity import resolve_environment_id, resolve_table_id
from lakana_core.catalog.service import CatalogService
from lakana_core.db import db_now
from lakana_core.drift.alerts import model_result_alert
from lakana_core.drift.queue import mark_training_due, training_reads
from lakana_core.drift.read import (
    DriftFilter,
    DriftSummary,
    ModelDriftView,
    ModelProfileView,
    drift_summaries,
    list_model_drift,
    model_drift_summaries,
    model_drift_view,
    stored_snapshot_tables,
    training_profile_view,
)
from lakana_core.errors import (
    ConflictError,
    LakanaError,
    NotFoundError,
    PermissionDenied,
    StorageRefusedError,
    StorageUnavailableError,
    ValidationError,
)
from lakana_core.identifiers import NamespacePath, TableRef, shown
from lakana_core.identity.task_tokens import tables_behind
from lakana_core.ml.comparisons import ComparisonPage, find_comparisons
from lakana_core.ml.formats import RUNS_CODE_FORMATS
from lakana_core.ml.identity import declared_models, is_model, model_task
from lakana_core.ml.pointers import (
    POINTER_NOT_FOUND,
    PointerHistoryEntry,
    PointerView,
    keyed_history,
    pointer_view,
    standing_by_artifact,
)
from lakana_core.ml.record import FeatureColumn, ModelRecord, TrainingRecord, TrainingTable
from lakana_core.ml.tracking import (
    TRACKING_REFUSED,
    TRACKING_REFUSED_CODE,
    check_tracking,
    is_tracked,
    tracked_state,
    write_tracking,
)
from lakana_core.models import (
    ArtifactUpload,
    ArtifactVersion,
    AuditEventType,
    JobVersion,
    MlModelPointer,
    MlModelVersion,
    Namespace,
    Principal,
    QueryRun,
    Run,
    Table,
    TaskRun,
    TaskToken,
)
from lakana_core.models.query_run import QueryOrigin, QueryRunStatus
from lakana_core.pagination import (
    LIST_LIMIT_DEFAULT,
    PAGE_LIMIT_MAX,
    Page,
    check_list_limit,
    page_in_order,
)
from lakana_core.projects.definition import DefiningFile, deployed_entries, owned_by_git
from lakana_core.projects.manifest import (
    entry_input_kinds,
    entry_inputs,
    entry_outcome_sets,
    entry_scoring_sets,
    entry_training_sets,
    python_entry,
)
from lakana_core.projects.point_in_time import FeatureJoin, whole_table_columns
from lakana_core.projects.training_sets import ResolvedTrainingSet
from lakana_core.storage.unavailable import TABLE_STORAGE_REFUSED, storage_failure

logger = logging.getLogger(__name__)

MODEL_COMMIT_TASK_ONLY = (
    'A model version is stored by a run of the asset that trains it (@asset(output="model")), '
    "which records what it was trained on; it cannot be stored by hand."
)
MODEL_READ_NOT_YOURS = (
    "Query run {run_id} is not a read of this task attempt; a model records only what its own "
    "task read."
)
MODEL_READ_NOT_AN_INPUT = (
    "Parameter `{parameter}` is not an input or a training set the deployed asset declares; a "
    "model records only the reads of its own inputs."
)
MODEL_READ_OUTSIDE_INPUT = (
    "Query run {run_id} read {table}, which input `{parameter}` does not read; record each read "
    "under the input it read."
)
MODEL_TRAINING_SET_CHANGED = (
    "Training set `{parameter}` names other tables than the deployed project version records "
    "for it; deploy again and rerun."
)
MODEL_FEATURE_COLUMNS = (
    "Training set `{parameter}`: feature table `{table}` gave its read other columns than the "
    "record names for it; a model records the columns its training read took."
)
MODEL_FEATURE_COLUMNS_ADDED = (
    "Training set `{parameter}`: feature table `{table}` got new columns after this task started, "
    "and the record does not name them; run the asset again."
)
MODEL_FEATURE_COLUMNS_UNKNOWN = (
    "Training set `{parameter}`: the columns feature table `{table}` had when this task read it "
    "cannot be found (its snapshot is gone, or no read of this task saw it); run the asset again."
)
MODEL_COLUMNS_STORAGE = (
    "The columns of feature table `{table}` could not be read (storage error); run the asset again."
)
NOT_A_MODEL = "{name} is an artifact, not a model; see lakana artifact versions list."
NO_MODEL_VERSION_YET = "{name} has no model version yet; run the asset that trains it."
NO_RECORD = (
    "Version {version} of {name} was stored before {name} became a model and has no training "
    "record; `lakana artifact versions list {name}` shows it."
)


@dataclass(frozen=True)
class ModelCommitResult:
    """A committed model version.

    Parameters
    ----------
    version
        The artifact version, with its files.
    model
        Its record's row.
    deleted_versions
        The numbers of the versions the commit pruned (`keep_versions`); their records stay.
    """

    version: VersionView
    model: MlModelVersion
    deleted_versions: tuple[int, ...]


@dataclass(frozen=True)
class ModelInfo:
    """One model as a listing shows it.

    Parameters
    ----------
    ref
        Its name.
    id
        Its artifact's id.
    current_version
        The highest live model version; `None` when it has none.
    versions
        How many model versions it has had, deleted ones included.
    latest_format
        The format of its newest model version, deleted or not; `None` before the first.
    runs_code_versions
        How many of its live versions run code when loaded (format ``pickle``).
    defined_by
        The deployed project file that declares it; `None` when none does.
    pointers
        Each pointer that stands in its environment, by name, to the version it names.
    trained_at
        When its current version was stored; `None` when it has no live version.
    drift
        How the newest scoring runs of its pointed versions compared, the one that most needs
        a look (with no pointer standing, its current version's); `None` when none has any.
    """

    ref: TableRef
    id: uuid.UUID
    current_version: int | None
    versions: int
    latest_format: str | None
    runs_code_versions: int
    defined_by: DefiningFile | None = None
    pointers: Mapping[str, int] = field(default_factory=dict)
    trained_at: datetime | None = None
    drift: DriftSummary | None = None


@dataclass(frozen=True)
class ModelInput:
    """What one input of the training asset was, as its reader may see it.

    Parameters
    ----------
    parameter
        The function parameter.
    name
        The input's dotted name: a table, an artifact, or a training set's spine.
    kind
        ``table``, ``artifact`` or ``training_set``.
    snapshots
        Each Iceberg table its reads saw, directly or behind a view, to its snapshot; only the
        tables the reader may read.
    version
        The artifact version read, for an artifact input that named one.
    """

    parameter: str
    name: str
    kind: str
    snapshots: Mapping[str, int | None]
    version: int | None = None


@dataclass(frozen=True)
class ModelVersionView:
    """One model version with its training record, filtered for its reader.

    Parameters
    ----------
    version
        The artifact version.
    format
        How the file is stored.
    runs_code
        Whether loading it runs code the file carries.
    library
        The library that made it.
    library_version
        That library's version.
    model_class
        The model's class.
    features
        The columns it takes, in order; empty in a listing.
    training_sets
        Its training sets, without those whose spine the reader may not read, and without the
        feature tables the reader may not read.
    inputs
        The asset's inputs, without those the reader may not read.
    restricted
        The tables on which a row filter or column mask applied to a training read; empty
        unless the reader may see policies and read the table.
    params
        Its params.
    metrics
        Its metrics.
    tracked
        Whether its params and metrics are rows of ``<model>__params`` and
        ``<model>__metrics``: `False` until the model commit has written them, `None` for a
        version stored before they went to tables, whose rows are never written.
    pointers
        The pointers that name it now, by name.
    drift
        How its newest scoring run compared with its training data and earlier runs; `None`
        when it has no drift results, and for a commit's answer.
    """

    version: VersionView
    format: str
    runs_code: bool
    library: str | None
    library_version: str | None
    model_class: str | None
    features: tuple[FeatureColumn, ...]
    training_sets: tuple[TrainingRecord, ...]
    inputs: tuple[ModelInput, ...]
    restricted: tuple[str, ...]
    params: Mapping[str, str | int | float | bool]
    metrics: Mapping[str, float]
    tracked: bool | None = None
    pointers: tuple[str, ...] = ()
    drift: DriftSummary | None = None


@dataclass(frozen=True, kw_only=True)
class PointerDetail:
    """A pointer with the version it names.

    Parameters
    ----------
    pointer
        The pointer.
    version
        The version it names, with its record filtered for the reader and without features.
    """

    pointer: PointerView
    version: ModelVersionView


def _table_names(row: MlModelVersion) -> set[str]:
    """Collect every table a stored record names.

    Parameters
    ----------
    row
        The record.

    Returns
    -------
    set of str
        Dotted names, unchecked.
    """
    names: set[str] = set()
    for training in row.training_json:
        names.add(training["spine"])
        names.update(table["table"] for table in training["tables"])
    for value in row.inputs_json.values():
        names.add(value["name"])
        names.update(value["snapshots"])
    names.update(row.restricted_json)
    return {name for name in names if isinstance(name, str)}


class _Shown:
    """What one reader may see of the tables records name, decided in one batch.

    Parameters
    ----------
    readable
        The dotted names the reader may read.
    sees_policies
        Whether the reader may see policies at all (`MANAGE_POLICY`).
    """

    def __init__(self, readable: set[str], sees_policies: bool) -> None:
        self._readable = readable
        self._sees_policies = sees_policies

    def training_sets(self, row: MlModelVersion) -> tuple[TrainingRecord, ...]:
        """Show the training sets of a record.

        Parameters
        ----------
        row
            The record.

        Returns
        -------
        tuple of TrainingRecord
            Those whose spine the reader may read, each with only the feature tables the reader
            may read.
        """
        return tuple(
            TrainingRecord(
                parameter=training["parameter"],
                spine=training["spine"],
                time=training["time"],
                tables=tuple(
                    TrainingTable(
                        table["table"], tuple(table["key"]), table["time"], tuple(table["columns"])
                    )
                    for table in training["tables"]
                    if table["table"] in self._readable
                ),
            )
            for training in row.training_json
            if training["spine"] in self._readable
        )

    def inputs(self, row: MlModelVersion) -> tuple[ModelInput, ...]:
        """Show the inputs of a record.

        Parameters
        ----------
        row
            The record.

        Returns
        -------
        tuple of ModelInput
            Those the reader may read, ordered by parameter, each with only the snapshots of
            tables the reader may read.
        """
        return tuple(
            ModelInput(
                parameter=parameter,
                name=value["name"],
                kind=value["kind"],
                snapshots={
                    table: snapshot
                    for table, snapshot in sorted(value["snapshots"].items())
                    if table in self._readable
                },
                version=value["version"],
            )
            for parameter, value in sorted(row.inputs_json.items())
            if value["name"] in self._readable
        )

    def restricted(self, row: MlModelVersion) -> tuple[str, ...]:
        """Show where a policy applied to the training reads.

        Parameters
        ----------
        row
            The record.

        Returns
        -------
        tuple of str
            The tables, sorted; empty unless the reader may see policies, and then only the
            tables the reader may read.
        """
        if not self._sees_policies:
            return ()
        return tuple(sorted(name for name in row.restricted_json if name in self._readable))


class MlModelService:
    """Store and read model versions.

    Parameters
    ----------
    session
        Database session; every method commits on it or reads only.
    artifacts
        The artifact service on the same session, which stores the version itself.
    authz
        Authorization.
    catalog
        The catalog on the same session, which describes a feature table taken whole; one on
        the artifact service's storage when `None`.
    """

    def __init__(
        self,
        session: Session,
        artifacts: ArtifactService,
        authz: AuthorizationService,
        catalog: CatalogService | None = None,
    ) -> None:
        self._session = session
        self._artifacts = artifacts
        self._authz = authz
        self._catalog = catalog or CatalogService(session, artifacts.storage, authz)

    def _entry(self, p: PrincipalRef) -> Mapping[str, object]:
        """Read the manifest entry of the asset the committing attempt runs.

        Parameters
        ----------
        p
            The model task; its run context names the attempt.

        Returns
        -------
        Mapping
            The entry; empty when the manifest has none for the asset.
        """
        context = p.run_context
        assert context is not None  # nosec B101 -- `model_task` checked the attempt
        task = self._session.get(TaskRun, context.task_run_id)
        assert task is not None  # nosec B101 -- the bound token resolved this running attempt
        run = self._session.get(Run, task.run_id)
        assert run is not None  # nosec B101 -- a foreign key holds the run
        version = self._session.get(JobVersion, run.job_version_id)
        assert version is not None  # nosec B101 -- a foreign key holds the project version
        return python_entry(version.manifest_json, task.asset) or {}

    def _attempt_reads(self, p: PrincipalRef) -> list[QueryRun]:
        """Find every read of the committing attempt, whatever the record names.

        Parameters
        ----------
        p
            The model task.

        Returns
        -------
        list of QueryRun
            The succeeded, non-writing `TASK` query runs this principal submitted with a token of
            this attempt (its task run and claim), oldest first.
        """
        context = p.run_context
        assert context is not None  # nosec B101 -- `model_task` checked the attempt
        return list(
            self._session.scalars(
                select(QueryRun)
                .join(TaskToken, TaskToken.id == QueryRun.task_token_id)
                .where(
                    TaskToken.task_run_id == context.task_run_id,
                    TaskToken.claim == context.claim,
                    QueryRun.principal_id == p.id,
                    QueryRun.origin == QueryOrigin.TASK,
                    QueryRun.status == QueryRunStatus.SUCCEEDED,
                    QueryRun.write_mode.is_(None),
                )
                .order_by(QueryRun.created_at, QueryRun.id)
            )
        )

    @staticmethod
    def _filed_reads(
        record: ModelRecord,
        attempt: Sequence[QueryRun],
        reach: Mapping[str, frozenset[str]],
    ) -> dict[str, list[QueryRun]]:
        """File each read of the attempt under the input it read.

        A run the record names must be one of the attempt's reads, filed under a declared
        parameter whose reach holds every table it read. A read the record leaves out is filed
        under the one parameter whose reach holds every table it read, when exactly one does.

        Parameters
        ----------
        record
            The record.
        attempt
            Every read of the attempt (`_attempt_reads`).
        reach
            Each declared parameter to the tables its reads may reach: a table input and the
            tables behind it, or a training set's spine and feature tables and those behind
            them; nothing for an artifact input.

        Returns
        -------
        dict
            Parameter to its query runs.

        Raises
        ------
        ValidationError
            `MODEL_READ_NOT_AN_INPUT` for a parameter the asset does not declare;
            `MODEL_READ_NOT_YOURS` for a run that is not a read of this attempt;
            `MODEL_READ_OUTSIDE_INPUT` for a run that read a table outside its parameter's reach.
        """
        runs = {run.id: run for run in attempt}
        filed: dict[str, list[QueryRun]] = {}
        named: set[uuid.UUID] = set()
        for parameter, ids in record.reads.items():
            if parameter not in reach:
                raise ValidationError(
                    MODEL_READ_NOT_AN_INPUT.format(parameter=shown(parameter)),
                    code="model_read_not_an_input",
                )
            for run_id in ids:
                run = runs.get(run_id)
                if run is None:
                    raise ValidationError(
                        MODEL_READ_NOT_YOURS.format(run_id=run_id), code="model_read_not_yours"
                    )
                outside = sorted(set(run.read_snapshots or {}) - reach[parameter])
                if outside:
                    raise ValidationError(
                        MODEL_READ_OUTSIDE_INPUT.format(
                            run_id=run_id, table=shown(outside[0]), parameter=shown(parameter)
                        ),
                        code="model_read_outside_input",
                    )
                filed.setdefault(parameter, []).append(run)
                named.add(run_id)
        for run in attempt:
            tables = set(run.read_snapshots or {})
            if run.id in named or not tables:
                continue
            fits = [parameter for parameter, reached in reach.items() if tables <= reached]
            if len(fits) == 1:
                filed.setdefault(fits[0], []).append(run)
        return filed

    def _reach(
        self,
        environment: str,
        entry: Mapping[str, object],
        deployed: Mapping[str, ResolvedTrainingSet],
    ) -> dict[str, frozenset[str]]:
        """Name the tables each declared parameter's reads may reach.

        Parameters
        ----------
        environment
            The environment.
        entry
            The asset's manifest entry.
        deployed
            Its training sets.

        Returns
        -------
        dict
            A table input: itself and the tables behind it; an artifact or a model input:
            nothing; a training or a scoring set: its spine and feature tables and the tables
            behind them; an outcome set: its spine and outcome table and the tables behind them.
        """
        kinds = entry_input_kinds(entry)
        reach = {
            parameter: (
                frozenset()
                if kinds[parameter] in ("artifact", "model")
                else tables_behind(self._session, environment, (table,))
            )
            for parameter, table in entry_inputs(entry).items()
        }
        for parameter, training in deployed.items():
            reach[parameter] = tables_behind(self._session, environment, training.tables())
        for parameter, scoring in (entry_scoring_sets(entry) or {}).items():
            reach[parameter] = tables_behind(self._session, environment, scoring.tables())
        for parameter, judged in (entry_outcome_sets(entry) or {}).items():
            reach[parameter] = tables_behind(self._session, environment, judged.tables())
        return reach

    @staticmethod
    def _check_training_sets(
        record: ModelRecord, deployed: Mapping[str, ResolvedTrainingSet]
    ) -> None:
        """Refuse a training set that names other tables than the deployed manifest.

        Parameters
        ----------
        record
            The record.
        deployed
            The asset's training sets, as the attempt's project version resolved them.

        Raises
        ------
        ValidationError
            `MODEL_TRAINING_SET_CHANGED` when a recorded training set's parameter is not a
            deployed training set, or its spine, its time, its feature tables or a feature
            table's key or time column differ.
        """
        for training in record.training_sets:
            found = deployed.get(training.parameter)
            joins = (
                sorted((f.table, f.key, f.time) for f in found.features)
                if found is not None
                else None
            )
            if (
                found is None
                or found.spine != training.spine
                or found.time != training.time
                or joins != sorted((t.table, t.key, t.time) for t in training.tables)
            ):
                raise ValidationError(
                    MODEL_TRAINING_SET_CHANGED.format(parameter=shown(training.parameter)),
                    code="model_training_set_changed",
                )

    def _read_columns(
        self,
        p: PrincipalRef,
        environment: str,
        parameter: str,
        join: FeatureJoin,
        snapshots: Mapping[str, int | None],
    ) -> tuple[str, ...]:
        """Name the columns a model task's read took from one deployed feature table.

        Parameters
        ----------
        p
            The model task, as whom a table taken whole is described.
        environment
            The environment.
        parameter
            The training set's parameter, for the messages.
        join
            The feature table as the deployed manifest records it.
        snapshots
            Every table the attempt's reads saw, to the snapshot they saw.

        Returns
        -------
        tuple of str
            The columns the training set names. For a table taken whole, the columns it had at
            the snapshot the attempt's read saw (or, when the read saw it without a snapshot or
            through no snapshot because it is a view, as it is now), without its key and time
            (`whole_table_columns`, as the worker built the read): a column added since the
            read does not count.

        Raises
        ------
        ConflictError
            `MODEL_FEATURE_COLUMNS_UNKNOWN` when those columns cannot be found: the snapshot is
            gone from the table's metadata, no read of the attempt saw the table, or the task
            may no longer describe it. Another attempt reads again.
        StorageUnavailableError
            When the table's metadata cannot be read from storage; another attempt may succeed.
        StorageRefusedError
            When the storage refused the environment's credentials (`TABLE_STORAGE_REFUSED`).
        """
        if join.columns is not None:
            return join.columns
        unknown = ConflictError(
            MODEL_FEATURE_COLUMNS_UNKNOWN.format(
                parameter=shown(parameter), table=shown(join.table)
            ),
            code="model_feature_columns_unknown",
        )
        ref = TableRef.from_dotted(environment, join.table)
        snapshot = snapshots.get(join.table)
        try:
            if snapshot is not None:
                columns = self._catalog.columns_at_snapshot(p, ref, snapshot)
            else:
                described = self._catalog.describe_table(p, ref, with_actions=False)
                read = join.table in snapshots or described.kind == "VIEW"
                columns = [column.name for column in described.columns] if read else None
        except (NotFoundError, PermissionDenied, ValidationError):
            raise unknown from None
        except Exception as exc:
            # The catalog words a storage that did not answer; the error it met says whether
            # that was a refusal of the credentials.
            worded = isinstance(exc, StorageUnavailableError)
            failure = storage_failure((exc.__context__ or exc) if worded else exc)
            if failure == "refused":
                raise StorageRefusedError(
                    TABLE_STORAGE_REFUSED.format(environment=shown(environment))
                ) from exc
            if worded or (failure is None and not isinstance(exc, OSError)):
                raise
            raise StorageUnavailableError(
                MODEL_COLUMNS_STORAGE.format(table=shown(join.table))
            ) from exc
        if columns is None:
            raise unknown
        return whole_table_columns(join, columns)

    def _check_training_columns(
        self,
        p: PrincipalRef,
        environment: str,
        record: ModelRecord,
        deployed: Mapping[str, ResolvedTrainingSet],
        snapshots: Mapping[str, int | None],
    ) -> None:
        """Refuse a feature table whose recorded columns are not those the read took.

        Run after `_check_training_sets`, so every recorded training set and feature table is
        a deployed one.

        Parameters
        ----------
        p
            The model task.
        environment
            The environment.
        record
            The record.
        deployed
            The asset's training sets, as the attempt's project version resolved them.
        snapshots
            Every table the attempt's reads saw, to the snapshot they saw.

        Raises
        ------
        ValidationError
            `MODEL_FEATURE_COLUMNS` when a feature table's `columns` differ, in names or order,
            from the columns the read took (`_read_columns`).
        ConflictError
            `MODEL_FEATURE_COLUMNS_ADDED` when the only difference is that a table taken whole
            has columns the record does not name: the worker names the columns when it prepares
            the task, minutes before the read when an environment is built first, and a column
            may be added in between. For a view, or a read without a snapshot, the columns are
            those of now, so one added after the read counts too. Another attempt names them
            anew.
        """
        for training in record.training_sets:
            joins = {join.table: join for join in deployed[training.parameter].features}
            for table in training.tables:
                join = joins[table.table]
                taken = self._read_columns(p, environment, training.parameter, join, snapshots)
                if taken == table.columns:
                    continue
                named = set(table.columns)
                if join.columns is None and table.columns == tuple(c for c in taken if c in named):
                    raise ConflictError(
                        MODEL_FEATURE_COLUMNS_ADDED.format(
                            parameter=shown(training.parameter), table=shown(table.table)
                        ),
                        code="model_feature_columns_added",
                    )
                raise ValidationError(
                    MODEL_FEATURE_COLUMNS.format(
                        parameter=shown(training.parameter), table=shown(table.table)
                    ),
                    code="model_feature_columns",
                )

    @staticmethod
    def _inputs(
        entry: Mapping[str, object],
        deployed: Mapping[str, ResolvedTrainingSet],
        reads: Mapping[str, Sequence[QueryRun]],
        attempt: Sequence[QueryRun],
        sources: Sequence[ArtifactSource],
    ) -> tuple[dict[str, dict[str, object]], list[str], dict[str, int | None]]:
        """Build the inputs, the restricted tables and the read snapshots of a version.

        Parameters
        ----------
        entry
            The asset's manifest entry.
        deployed
            Its training sets.
        reads
            Its reads, filed by parameter (`_filed_reads`).
        attempt
            Every read of the attempt: what a policy applied to, and the snapshots for the
            lineage, come from all of them, whatever the record names.
        sources
            The commit's sources, for the version of an artifact input.

        Returns
        -------
        tuple
            ``inputs_json``, ``restricted_json`` and every table's snapshot (the first read of a
            table wins), for the lineage.
        """
        versions = {source.name: source.version for source in sources}
        named = {
            **{
                parameter: (table, entry_input_kinds(entry)[parameter])
                for parameter, table in entry_inputs(entry).items()
            },
            **{parameter: (t.spine, "training_set") for parameter, t in deployed.items()},
            **{
                parameter: (scoring.spine, "scoring_set")
                for parameter, scoring in (entry_scoring_sets(entry) or {}).items()
            },
            **{
                parameter: (judged.spine, "outcome_set")
                for parameter, judged in (entry_outcome_sets(entry) or {}).items()
            },
        }
        inputs: dict[str, dict[str, object]] = {}
        restricted: set[str] = set()
        every: dict[str, int | None] = {}
        for run in attempt:
            for table, snapshot in (run.read_snapshots or {}).items():
                # The first read stands for every read of a table, also in `_read_columns`. That
                # holds because every read of an attempt comes after the worker named the
                # columns (`_prepare`), so the first is the one closest to what the record names.
                every.setdefault(table, snapshot)
            restricted.update(run.restricted_tables or ())
        for parameter, (name, kind) in sorted(named.items()):
            snapshots: dict[str, int | None] = {}
            for run in reads.get(parameter, ()):
                for table, snapshot in (run.read_snapshots or {}).items():
                    snapshots.setdefault(table, snapshot)
            inputs[parameter] = {
                "name": name,
                "kind": kind,
                "snapshots": snapshots,
                "version": versions.get(name) if kind in ("artifact", "model") else None,
            }
        return inputs, sorted(restricted), every

    def commit_model(
        self,
        p: PrincipalRef,
        ref: TableRef,
        upload_id: uuid.UUID,
        record: ModelRecord,
        *,
        sources: Sequence[ArtifactSource] = (),
    ) -> ModelCommitResult:
        """Store a complete upload as the model's next version, with its training record.

        One transaction: the artifact version (every rule of an artifact commit: the lock, the
        numbering, the guard, `keep_versions`, `ARTIFACT_VERSION_ADDED`), the `MlModelVersion`
        row, its due training profiles (`lakana_core.drift.queue.mark_training_due`) and
        `MODEL_VERSION_ADDED`. Then, after the artifact's lock is released, the
        version's params and metrics are appended to the model's two tables
        (`lakana_core.ml.tracking.write_tracking`). What that write would refuse is checked
        before the version is stored (`lakana_core.ml.tracking.check_tracking`); when the write
        is refused all the same, the commit raises, the version stored; when it fails for
        another reason, the version is stored all the same and its record says it is not
        tracked yet.

        Parameters
        ----------
        p
            The bound task token of a running attempt of the asset that trains `ref`.
        ref
            The model.
        upload_id
            The upload, begun with the artifact routes.
        record
            The record, already parsed (`parse_model_record`).
        sources
            What the version was made from, for lineage; a table the attempt's reads saw gets
            the snapshot they saw.

        Returns
        -------
        ModelCommitResult
            The version, its record and the versions it pruned. A repeated commit of the same
            upload returns the stored version and record and adds no version; it writes the
            version's params and metrics to their tables when they are not there yet.

        Raises
        ------
        PermissionDenied
            If the caller may not write the name; with `MODEL_COMMIT_TASK_ONLY` if it is not
            the task that trains this model; if a source may not be read, or the guard refuses;
            with `TRACKING_NOT_GRANTED` (nothing stored) if it may not create or write a table
            of the model's params and metrics; with `TRACKING_REFUSED` if that write is refused
            after the version is stored (or, for a repeated commit, after it was).
        NotFoundError
            If the artifact or a source does not exist.
        ValidationError
            With `TRACKING_NOT_OWN` (code ``model_tracking_not_own``, nothing stored) if a
            table under the name of the model's params or metrics is not the model's; if a
            source is malformed, a read is not this attempt's (`MODEL_READ_NOT_YOURS`,
            `MODEL_READ_NOT_AN_INPUT`), is filed under an input whose tables it did not read
            (`MODEL_READ_OUTSIDE_INPUT`), a training set differs from the deployed one
            (`MODEL_TRAINING_SET_CHANGED`), or a feature table's columns differ from those its
            read took (`MODEL_FEATURE_COLUMNS`).
        ConflictError
            As `ArtifactService.commit_upload`, with `MODEL_FEATURE_COLUMNS_UNKNOWN` when the
            columns a feature table had at its read cannot be found, and with
            `MODEL_FEATURE_COLUMNS_ADDED` when a feature table taken whole got columns after
            the task's start (`_check_training_columns`).
        StorageUnavailableError
            When a feature table's metadata, or that of a table of the model's params or
            metrics, cannot be read from storage.
        StorageRefusedError
            When the storage refused the environment's credentials for either.
        """
        artifact = self._artifacts.authorize_commit(p, ref, sources)
        bound = model_task(p, ref)
        if bound is None:
            raise PermissionDenied(MODEL_COMMIT_TASK_ONLY, code="model_commit_task_only")
        entry = self._entry(p)
        deployed = entry_training_sets(entry) or {}
        attempt = self._attempt_reads(p)
        reads = self._filed_reads(record, attempt, self._reach(ref.environment, entry, deployed))
        self._check_training_sets(record, deployed)
        inputs, restricted, snapshots = self._inputs(entry, deployed, reads, attempt, sources)
        self._check_training_columns(p, ref.environment, record, deployed, snapshots)
        if not self._committed(artifact.id, upload_id):
            # A repeat of a stored version's commit skips it: "no version was stored" would
            # not be true, and `_track` answers a refused write with `TRACKING_REFUSED`.
            check_tracking(self._session, self._catalog, self._authz, p, ref, artifact.id)

        def add_record(version: ArtifactVersion, now: datetime) -> None:
            self._add_record(p, ref, bound, version, record, inputs, restricted, now)

        result = self._artifacts._commit_version(
            p,
            ref,
            artifact.id,
            upload_id,
            sources=sources,
            snapshots=snapshots,
            on_commit=add_record,
        )
        model = self._session.scalars(
            select(MlModelVersion).where(
                MlModelVersion.artifact_id == artifact.id,
                MlModelVersion.version == result.version.version,
            )
        ).one()
        if model.tracking_due and not is_tracked(model):
            model = self._track(p, ref, model, result.version)
        return ModelCommitResult(
            version=result.version, model=model, deleted_versions=result.deleted_versions
        )

    def _committed(self, artifact_id: uuid.UUID, upload_id: uuid.UUID) -> bool:
        """Say whether an upload of the artifact already stored its version.

        Only to skip the check before storing: `_commit_version` finds and checks the upload
        itself.

        Parameters
        ----------
        artifact_id
            The artifact.
        upload_id
            The upload.

        Returns
        -------
        bool
            `True` when the upload is the artifact's and committed.
        """
        upload = self._session.get(ArtifactUpload, upload_id)
        return (
            upload is not None
            and upload.artifact_id == artifact_id
            and upload.committed_version is not None
        )

    def _track(
        self, p: PrincipalRef, ref: TableRef, model: MlModelVersion, version: VersionView
    ) -> MlModelVersion:
        """Write what is missing of a committed version's params and metrics, after its commit.

        The version is stored whatever happens here. A refusal (`PermissionDenied`: a lockdown,
        or a grant revoked since `check_tracking`) repeats on every attempt, so it is raised as
        `TRACKING_REFUSED` (code ``model_tracking_refused``) and the harness does not retry
        it. A failure or any unexpected error
        is logged (the last with its traceback), the session rolled back, and the version
        answers untracked, so the harness repeats the commit and then retries the attempt; the
        commit never answers 500 for it.

        Parameters
        ----------
        p
            The model's task.
        ref
            The model.
        model
            The version's record.
        version
            The artifact version.

        Returns
        -------
        MlModelVersion
            The record as it is now.

        Raises
        ------
        PermissionDenied
            `TRACKING_REFUSED` (code ``model_tracking_refused``), when the write is refused.
        """
        model_id = model.id
        try:
            write_tracking(
                self._session,
                self._catalog,
                p,
                ref,
                model,
                run_id=version.run_id,
                commit_sha=version.commit_sha,
            )
        except PermissionDenied as exc:
            # A refusal (a grant revoked, a lockdown, an attempt superseded or cancelled) is
            # answered as one, so the harness does not retry and store another version (#991).
            self._session.rollback()
            logger.warning(
                "Version %d of the model %s is stored, but its params and metrics may not be "
                "written to their tables: %s",
                version.version,
                shown(ref.dotted()),
                exc,
            )
            raise PermissionDenied(
                TRACKING_REFUSED.format(
                    version=version.version, model=shown(ref.dotted()), cause=exc
                ),
                code=TRACKING_REFUSED_CODE,
            ) from exc
        except Exception as exc:  # the version is stored: never a 500 here
            self._session.rollback()
            expected = isinstance(exc, (LakanaError, OSError))
            # An error Lakana does not expect here is an ERROR, logged with its traceback.
            logger.log(
                logging.WARNING if expected else logging.ERROR,
                "Version %d of the model %s is stored, but its params and metrics could not be "
                "written to their tables (%s: %s); a repeated commit tries again.",
                version.version,
                shown(ref.dotted()),
                type(exc).__name__,
                exc,
                exc_info=not expected,
            )
        stored = self._session.get(MlModelVersion, model_id, populate_existing=True)
        assert stored is not None  # nosec B101 -- a version's record is never deleted
        return stored

    def _add_record(
        self,
        p: PrincipalRef,
        ref: TableRef,
        bound: BoundTask,
        version: ArtifactVersion,
        record: ModelRecord,
        inputs: Mapping[str, object],
        restricted: Sequence[str],
        now: datetime,
    ) -> None:
        """Add a version's record, its due training profiles and its audit event, in the commit.

        Parameters
        ----------
        p
            The model task.
        ref
            The model.
        bound
            Its bound task.
        version
            The new artifact version's row.
        record
            The checked record.
        inputs
            The inputs, from the verified reads.
        restricted
            The tables a policy applied to, from the verified reads.
        now
            The commit's time.
        """
        runs_code = record.format in RUNS_CODE_FORMATS
        model = MlModelVersion(
            id=uuid.uuid4(),
            artifact_version_id=version.id,
            artifact_id=version.artifact_id,
            version=version.version,
            format=record.format,
            runs_code=runs_code,
            library=record.library,
            library_version=record.library_version,
            model_class=record.model_class,
            features_json=[{"name": f.name, "type": f.type} for f in record.features],
            training_json=[
                {
                    "parameter": t.parameter,
                    "spine": t.spine,
                    "time": t.time,
                    "tables": [
                        {
                            "table": table.table,
                            "key": list(table.key),
                            "time": table.time,
                            "columns": list(table.columns),
                        }
                        for table in t.tables
                    ],
                }
                for t in record.training_sets
            ],
            inputs_json=dict(inputs),
            restricted_json=list(restricted),
            params_json=dict(record.params),
            metrics_json=dict(record.metrics),
            created_at=now,
            tracking_due=True,
        )
        self._session.add(model)
        task_run = self._session.get(TaskRun, bound.task_run_id)
        assert task_run is not None  # nosec B101 -- the bound attempt is running
        # Queued with the version, so that no stop, lost lease or crash of the worker after the
        # commit leaves a version that is never profiled (#341).
        self._session.add_all(
            mark_training_due(
                self._session,
                model,
                task_run=task_run,
                principal_id=p.id,
                reads=training_reads(model),
                now=now,
            )
        )
        AuditService(self._session).record(
            p.id,
            AuditEventType.MODEL_VERSION_ADDED,
            securable=Securable.table_scope(ref.environment, ref.namespace, ref.name),
            detail={
                "artifact": ref.dotted(),
                "version": version.version,
                "format": record.format,
                "runs_code": runs_code,
                "library": record.library,
                "task_run_id": str(bound.task_run_id),
                "commit_sha": version.commit_sha,
                "principal": p.name,
            },
        )

    def _shown(self, p: PrincipalRef, environment: str, rows: Iterable[MlModelVersion]) -> _Shown:
        """Decide in one batch which tables the records name the reader may see.

        Parameters
        ----------
        p
            The reader.
        environment
            The environment the records are in.
        rows
            The records to show.

        Returns
        -------
        _Shown
            The filter.
        """
        names = set().union(*(_table_names(row) for row in rows))
        return _Shown(*self._readable(p, environment, names, with_policies=True))

    def _readable(
        self, p: PrincipalRef, environment: str, names: Iterable[str], *, with_policies: bool
    ) -> tuple[set[str], bool]:
        """Ask in one batch which of some tables the reader may read.

        Parameters
        ----------
        p
            The reader.
        environment
            The environment the names are in.
        names
            Dotted names, unchecked: one that is no table name is never readable.
        with_policies
            Also ask whether the reader may see policies (`MANAGE_POLICY`).

        Returns
        -------
        tuple
            The names the reader may read, and whether it may see policies (`False` when not
            asked).
        """
        refs: list[str] = []
        questions: list[tuple[Action, Securable]] = []
        if with_policies:
            questions.append((Action.MANAGE_POLICY, Securable.instance_scope()))
        for name in sorted(names):
            try:
                ref = TableRef.from_dotted(environment, name)
            except ValidationError:
                continue
            refs.append(name)
            questions.append(
                (Action.READ_TABLE, Securable.table_scope(environment, ref.namespace, ref.name))
            )
        if not questions:
            return set(), False
        answers = permits_each(self._authz, p, questions)
        skip = 1 if with_policies else 0
        readable = {name for name, ok in zip(refs, answers[skip:], strict=True) if ok}
        return readable, bool(with_policies and answers[0])

    def _model_row(self, p: PrincipalRef, ref: TableRef) -> Table:
        """Find a model's artifact row, for a reader.

        Parameters
        ----------
        p
            The reader.
        ref
            The model.

        Returns
        -------
        Table
            The artifact's row.

        Raises
        ------
        PermissionDenied
            If the reader may not read the name.
        NotFoundError
            If no artifact has the name, or it is an artifact but not a model (`NOT_A_MODEL`).
        ValidationError
            If the name belongs to a table or a view.
        """
        row = self._artifacts.readable_artifact(p, ref)
        if not is_model(self._session, ref, row.id):
            raise NotFoundError(NOT_A_MODEL.format(name=ref.dotted()), code="not_a_model")
        return row

    def _infos(
        self,
        items: Sequence[tuple[TableRef, Table]],
        entries: Mapping[str, tuple[DefiningFile, Mapping[str, object]]],
    ) -> list[ModelInfo]:
        """Present some models, in a fixed number of statements however many there are.

        Parameters
        ----------
        items
            Each model's name and its artifact's row.
        entries
            `deployed_entries` of the environment.

        Returns
        -------
        list of ModelInfo
            The models in the same order, each with its pointers and its drift summary.
        """
        ids = [row.id for _, row in items]
        live = ArtifactVersion.deleted_at.is_(None)
        counted = (
            select(
                MlModelVersion.artifact_id.label("artifact_id"),
                func.count(MlModelVersion.id).label("versions"),
                func.max(MlModelVersion.version).label("latest"),
                func.max(case((live, MlModelVersion.version))).label("current"),
                func.count(case((live & MlModelVersion.runs_code.is_(True), 1))).label("runs_code"),
            )
            .join(ArtifactVersion, ArtifactVersion.id == MlModelVersion.artifact_version_id)
            .where(MlModelVersion.artifact_id.in_(ids))
            .group_by(MlModelVersion.artifact_id)
            .subquery()
        )
        # One statement for the counts and the versions they name, so a version stored or deleted
        # meanwhile cannot make the two disagree.
        stored: dict[uuid.UUID, dict[int, Any]] = {}
        for found_version in self._session.execute(
            select(
                counted, MlModelVersion.version, MlModelVersion.format, ArtifactVersion.created_at
            )
            .join(MlModelVersion, MlModelVersion.artifact_id == counted.c.artifact_id)
            .join(ArtifactVersion, ArtifactVersion.id == MlModelVersion.artifact_version_id)
            .where(MlModelVersion.version.in_([counted.c.latest, counted.c.current]))
        ):
            stored.setdefault(found_version.artifact_id, {})[found_version.version] = found_version
        standing = standing_by_artifact(self._session, ids)
        infos = []
        for ref, row in items:
            versions = stored.get(row.id, {})
            latest = versions[max(versions)] if versions else None
            current = versions.get(latest.current) if latest is not None else None
            declared = entries.get(ref.dotted())
            found = (
                declared[0]
                if declared and TableRef.from_dotted(ref.environment, ref.dotted()) == ref
                else None
            )
            infos.append(
                ModelInfo(
                    ref=ref,
                    id=row.id,
                    current_version=None if current is None else current.version,
                    versions=0 if latest is None else latest.versions,
                    latest_format=None if latest is None else latest.format,
                    runs_code_versions=0 if latest is None else latest.runs_code,
                    defined_by=found if owned_by_git(found, "ARTIFACT") else None,
                    pointers=standing.get(row.id, {}),
                    trained_at=None if current is None else current.created_at,
                )
            )
        return self._with_drift(infos)

    def _with_drift(self, infos: Sequence[ModelInfo]) -> list[ModelInfo]:
        """Add each model's drift summary, in one batch for all of them.

        Parameters
        ----------
        infos
            The models, with their pointers and current version.

        Returns
        -------
        list of ModelInfo
            The same models, in the same order, each with `drift`.
        """
        wanted = {
            info.id: set(info.pointers.values())
            or ({info.current_version} if info.current_version is not None else set())
            for info in infos
        }
        found = model_drift_summaries(self._session, wanted)
        return [replace(info, drift=found.get(info.id)) for info in infos]

    def list_models(
        self,
        p: PrincipalRef,
        environment: str,
        namespace: NamespacePath | None = None,
        *,
        q: str | None = None,
        limit: int = LIST_LIMIT_DEFAULT,
        cursor: str | None = None,
    ) -> Page[ModelInfo]:
        """List the models of an environment that the caller may read.

        Parameters
        ----------
        p
            The reader.
        environment
            The environment.
        namespace
            Only this namespace; every namespace when `None`.
        q
            Only models whose dotted name (``gold.churn_model``) contains this text, in any
            letter case; blank means every model.
        limit
            Most models returned (1 to `PAGE_LIMIT_MAX`).
        cursor
            The `next_cursor` of the previous page. It holds the last name of that page, so
            send the same `namespace` and `q` with every page.

        Returns
        -------
        Page of ModelInfo
            One page, ordered by namespace parts and name, each model with its drift summary.
            A model the caller may not read is left out, as if it did not exist, before the
            cursor applies; an artifact that is not a model is never listed.

        Raises
        ------
        PermissionDenied
            If the caller may not read the environment.
        NotFoundError
            If the environment does not exist.
        ValidationError
            If `limit` is out of range, or `cursor` is not one this list issued.
        """
        environment_id, candidates = environment_artifacts(
            self._session, self._authz, p, environment, namespace
        )
        entries = deployed_entries(self._session, environment_id)
        declared = declared_models(self._session, environment_id, entries)
        recorded = select(MlModelVersion.artifact_id).distinct()
        with_records = set(
            self._session.scalars(
                recorded.where(MlModelVersion.artifact_id.in_([row.id for _, row in candidates]))
            )
        )
        text = (q or "").strip().casefold()
        models = [
            (ref, row)
            for ref, row in candidates
            if (
                row.id in with_records
                or (
                    ref.dotted() in declared
                    and TableRef.from_dotted(environment, ref.dotted()) == ref
                )
            )
            and text in ref.dotted().casefold()
        ]
        answers = permits_each(
            self._authz,
            p,
            [
                (
                    Action.READ_TABLE,
                    Securable.table_scope(environment, ref.namespace, ref.name),
                )
                for ref, _ in models
            ],
        )
        readable = [item for item, ok in zip(models, answers, strict=True) if ok]
        page = page_in_order(
            readable,
            kind="models",
            key_of=lambda item: (*item[0].namespace.parts, "", item[0].name),
            limit=limit,
            cursor=cursor,
            limit_max=PAGE_LIMIT_MAX,
        )
        return Page(self._infos(page.items, entries), page.next_cursor)

    def get_model(self, p: PrincipalRef, ref: TableRef) -> ModelInfo:
        """Show one model.

        Parameters
        ----------
        p
            The reader.
        ref
            The model.

        Returns
        -------
        ModelInfo
            The model.

        Raises
        ------
        PermissionDenied
            If the reader may not read the name.
        NotFoundError
            If no artifact has the name, or it is not a model (`NOT_A_MODEL`).
        ValidationError
            If the name belongs to a table or a view.
        """
        row = self._model_row(p, ref)
        environment_id = resolve_environment_id(self._session, ref.environment)
        entries = deployed_entries(self._session, environment_id) if environment_id else {}
        (info,) = self._infos([(ref, row)], entries)
        return info

    @staticmethod
    def _view(
        version: VersionView,
        row: MlModelVersion,
        shown_to: _Shown,
        *,
        with_features: bool,
        pointers: Sequence[str] = (),
        drift: DriftSummary | None = None,
    ) -> ModelVersionView:
        """Present a version with its record, filtered.

        Parameters
        ----------
        version
            The artifact version.
        row
            Its record.
        shown_to
            The reader's filter.
        with_features
            Include the features (not in a listing).
        pointers
            The pointers that name it now.
        drift
            The summary of its newest scoring run's drift.

        Returns
        -------
        ModelVersionView
            The view.
        """
        return ModelVersionView(
            version=version,
            format=row.format,
            runs_code=row.runs_code,
            library=row.library,
            library_version=row.library_version,
            model_class=row.model_class,
            features=(
                tuple(FeatureColumn(f["name"], f["type"]) for f in row.features_json)
                if with_features
                else ()
            ),
            training_sets=shown_to.training_sets(row),
            inputs=shown_to.inputs(row),
            restricted=shown_to.restricted(row),
            params=dict(row.params_json),
            metrics=dict(row.metrics_json),
            tracked=tracked_state(row),
            pointers=tuple(sorted(pointers)),
            drift=drift,
        )

    def commit_view(
        self, p: PrincipalRef, ref: TableRef, result: ModelCommitResult
    ) -> ModelVersionView:
        """Present a commit's version with its record, filtered for the committer.

        Parameters
        ----------
        p
            The committer.
        ref
            The model.
        result
            What `commit_model` returned.

        Returns
        -------
        ModelVersionView
            The version with its files and record; no actions, as for any commit's answer.
        """
        shown_to = self._shown(p, ref.environment, [result.model])
        return self._view(result.version, result.model, shown_to, with_features=True)

    def list_versions(
        self,
        p: PrincipalRef,
        ref: TableRef,
        *,
        limit: int = LIST_LIMIT_DEFAULT,
        cursor: str | None = None,
    ) -> Page[ModelVersionView]:
        """List a model's versions, newest first, deleted ones included, without features.

        Parameters
        ----------
        p
            The reader.
        ref
            The model.
        limit
            Most versions returned (1 to `PAGE_LIMIT_MAX`).
        cursor
            The `next_cursor` of the previous page.

        Returns
        -------
        Page of ModelVersionView
            One page of the versions with a training record, filtered for the reader, and the
            cursor of the next (by version number, so a version stored while a client pages
            is not repeated).

        Raises
        ------
        PermissionDenied
            If the reader may not read the name.
        NotFoundError
            If no artifact has the name, or it is not a model.
        ValidationError
            If the name belongs to a table or a view, `limit` is out of range, or `cursor` is
            not one this list issued.
        """
        row = self._model_row(p, ref)
        records = {
            record.version: record
            for record in self._session.scalars(
                select(MlModelVersion).where(MlModelVersion.artifact_id == row.id)
            )
        }
        page = page_in_order(
            [v for v in self._artifacts.list_versions(p, ref) if v.version in records],
            kind="model-versions",
            key_of=lambda version: (f"{version.version:020d}",),
            limit=limit,
            cursor=cursor,
            descending=True,
            limit_max=PAGE_LIMIT_MAX,
        )
        shown_to = self._shown(p, ref.environment, [records[v.version] for v in page.items])
        named = self._named_versions(row.id)
        drift = drift_summaries(self._session, [records[v.version].id for v in page.items])
        return Page(
            [
                self._view(
                    version,
                    records[version.version],
                    shown_to,
                    with_features=False,
                    pointers=named.get(version.version, ()),
                    drift=drift.get(records[version.version].id),
                )
                for version in page.items
            ],
            page.next_cursor,
        )

    def get_version(
        self, p: PrincipalRef, ref: TableRef, version: int | None = None
    ) -> ModelVersionView:
        """Show one model version with its files and its whole record, filtered.

        Parameters
        ----------
        p
            The reader.
        ref
            The model.
        version
            The number; the current model version when `None`.

        Returns
        -------
        ModelVersionView
            The version.

        Raises
        ------
        PermissionDenied
            If the reader may not read the name.
        NotFoundError
            If no artifact has the name, it is not a model, it has no model version yet, the
            version does not exist, or it has no training record (`NO_RECORD`).
        ValidationError
            If the name belongs to a table or a view, or the stored manifest is damaged.
        """
        row = self._model_row(p, ref)
        found, record = self._version_record(p, ref, row, version)
        return self._view(
            found,
            record,
            self._shown(p, ref.environment, [record]),
            with_features=True,
            pointers=self._named_versions(row.id).get(found.version, ()),
            drift=drift_summaries(self._session, [record.id]).get(record.id),
        )

    def _version_record(
        self, p: PrincipalRef, ref: TableRef, row: Table, version: int | None
    ) -> tuple[VersionView, MlModelVersion]:
        """Find a model version and its record, for a reader of the model.

        Parameters
        ----------
        p
            The reader, who may read the model.
        ref
            The model.
        row
            Its artifact's row.
        version
            The number; the current model version when `None`.

        Returns
        -------
        tuple
            The artifact version and its record.

        Raises
        ------
        NotFoundError
            If it has no model version yet, the version does not exist, or it has no training
            record (`NO_RECORD`).
        """
        number = version
        if number is None:
            number = self._session.scalar(
                select(func.max(MlModelVersion.version))
                .join(ArtifactVersion, ArtifactVersion.id == MlModelVersion.artifact_version_id)
                .where(MlModelVersion.artifact_id == row.id, ArtifactVersion.deleted_at.is_(None))
            )
            if number is None:
                raise NotFoundError(
                    NO_MODEL_VERSION_YET.format(name=ref.dotted()), code="no_model_version_yet"
                )
        found = self._artifacts.get_version(p, ref, number)
        record = self._session.scalars(
            select(MlModelVersion).where(
                MlModelVersion.artifact_id == row.id, MlModelVersion.version == number
            )
        ).first()
        if record is None:
            raise NotFoundError(
                NO_RECORD.format(version=number, name=ref.dotted()),
                code="model_version_without_record",
            )
        return found, record

    def training_profile(
        self, p: PrincipalRef, ref: TableRef, version: int | None = None
    ) -> ModelProfileView:
        """Show a model version's training profile: what its features held when it was trained.

        Whoever may read the model sees it whole: a feature from a table a policy restricted for
        the training read was profiled as counts only, so it holds no value.

        Parameters
        ----------
        p
            The reader.
        ref
            The model.
        version
            The number; the current model version when `None`.

        Returns
        -------
        ModelProfileView
            The profile; state ``none`` for a version trained before profiles were kept.

        Raises
        ------
        PermissionDenied
            If the reader may not read the name.
        NotFoundError
            If no artifact has the name, it is not a model, it has no model version yet, the
            version does not exist, or it has no training record.
        ValidationError
            If the name belongs to a table or a view.
        """
        row = self._model_row(p, ref)
        found, record = self._version_record(p, ref, row, version)
        return training_profile_view(self._session, record.id, found.version)

    def drift_since(self, days: int) -> datetime:
        """Say when a period of `days` that ends now began, by the database's clock.

        A drift result's ``observed_at`` is the database's time, so the period is too: a
        server whose clock is off neither drops nor keeps a result at the period's edge.

        Parameters
        ----------
        days
            The period's length.

        Returns
        -------
        datetime
            Its start.
        """
        return db_now(self._session) - timedelta(days=days)

    def list_drift(
        self,
        p: PrincipalRef,
        ref: TableRef,
        which: DriftFilter,
        *,
        limit: int = LIST_LIMIT_DEFAULT,
        cursor: str | None = None,
        withhold_run: bool = False,
    ) -> Page[ModelDriftView]:
        """List a model's drift results, newest judged first, then by version, kind and column.

        Each scoring run judges every version it scored: each feature against the version's
        training data, and each prediction column a scoring asset's `drift:` names against the
        version's earlier runs. Whoever may read the model sees every result with its values; a
        table the reader may not read is not named, as in a version's record.

        Parameters
        ----------
        p
            The reader.
        ref
            The model.
        which
            The results kept: since when, and the filters.
        limit
            Most results returned (1 to `PAGE_LIMIT_MAX`).
        cursor
            The `next_cursor` of the previous page.
        withhold_run
            Leave out the runs' ids and the alerts that name them, for a task token.

        Returns
        -------
        Page of ModelDriftView
            One page and the cursor of the next.

        Raises
        ------
        ValidationError
            For a `limit` out of range or a cursor of another list, and for whatever
            `list_versions` refuses the name for.
        PermissionDenied
            As `list_versions` does; so does `NotFoundError`.
        """
        row = self._model_row(p, ref)
        if not 1 <= limit <= PAGE_LIMIT_MAX:
            raise ValidationError(f"limit must be between 1 and {PAGE_LIMIT_MAX}; got {limit}.")
        rows, next_cursor = list_model_drift(
            self._session, row.id, which, limit=limit, cursor=cursor
        )
        table_ids = {r.table_id for r in rows if r.table_id is not None}
        tables = {
            table_id: f"{NamespacePath.parse(path)}.{name}"
            for table_id, path, name in self._session.execute(
                select(Table.id, Namespace.path, Table.name)
                .join(Namespace, Namespace.id == Table.namespace_id)
                .where(Table.id.in_(table_ids))
            )
        }
        readable, _ = self._readable(
            p,
            ref.environment,
            {*tables.values(), *stored_snapshot_tables(rows)},
            with_policies=False,
        )
        shown_tables = {table_id: name for table_id, name in tables.items() if name in readable}
        model = ref.dotted()
        return Page(
            [
                model_drift_view(
                    r,
                    alert=None
                    if r.state != "fired"
                    else model_result_alert(r, model=model, environment=ref.environment),
                    table=None if r.table_id is None else shown_tables.get(r.table_id),
                    readable=readable,
                    withhold_run=withhold_run,
                )
                for r in rows
            ],
            next_cursor,
        )

    def _named_versions(self, artifact_id: uuid.UUID) -> dict[int, list[str]]:
        """Read which pointers name each version of a model now.

        Parameters
        ----------
        artifact_id
            The model's artifact.

        Returns
        -------
        dict
            Version → the pointers that name it.
        """
        named: dict[int, list[str]] = {}
        for pointer, version in (
            standing_by_artifact(self._session, [artifact_id]).get(artifact_id, {}).items()
        ):
            named.setdefault(version, []).append(pointer)
        return named

    def _principal_names(self, ids: Iterable[uuid.UUID | None]) -> dict[uuid.UUID, str]:
        """Read the names of some principals.

        Parameters
        ----------
        ids
            Their ids; `None` is skipped.

        Returns
        -------
        dict
            Id → name, for each principal that still exists.
        """
        wanted = {i for i in ids if i is not None}
        if not wanted:
            return {}
        return {
            principal_id: name
            for principal_id, name in self._session.execute(
                select(Principal.id, Principal.name).where(Principal.id.in_(wanted))
            )
        }

    def _pointer_rows(self, artifact_id: uuid.UUID, pointer: str | None) -> list[MlModelPointer]:
        """Read the rows of a model's pointers.

        Parameters
        ----------
        artifact_id
            The model's artifact.
        pointer
            One pointer's every row; the open row of each pointer when `None`.

        Returns
        -------
        list of MlModelPointer
            The rows, in no order.
        """
        query = select(MlModelPointer).where(MlModelPointer.artifact_id == artifact_id)
        if pointer is None:
            query = query.where(MlModelPointer.replaced_at.is_(None))
        else:
            query = query.where(MlModelPointer.pointer == pointer)
        return list(self._session.scalars(query))

    def list_pointers(
        self,
        p: PrincipalRef,
        ref: TableRef,
        *,
        limit: int = LIST_LIMIT_DEFAULT,
        cursor: str | None = None,
    ) -> Page[PointerView]:
        """List the pointers that stand on a model in its environment, by name.

        Parameters
        ----------
        p
            The reader.
        ref
            The model.
        limit
            Most pointers returned (1 to `PAGE_LIMIT_MAX`).
        cursor
            The `next_cursor` of the previous page.

        Returns
        -------
        Page of PointerView
            One page, each pointer with the deploy that set it.

        Raises
        ------
        PermissionDenied
            Without `READ_TABLE` on the model, whether it exists or not.
        NotFoundError
            When nothing has the name, or an artifact that is not a model has it.
        ValidationError
            For a table's or a view's name, a `limit` out of range, or a `cursor` from
            elsewhere.
        """
        row = self._model_row(p, ref)
        rows = self._pointer_rows(row.id, None)
        page = page_in_order(
            rows,
            kind="model-pointers",
            key_of=lambda found: (found.pointer,),
            limit=limit,
            cursor=cursor,
            limit_max=PAGE_LIMIT_MAX,
        )
        names = self._principal_names(found.deployed_by for found in page.items)
        return Page([pointer_view(found, names) for found in page.items], page.next_cursor)

    def get_pointer(self, p: PrincipalRef, ref: TableRef, pointer: str) -> PointerDetail:
        """Show where one pointer of a model stands, with the version it names.

        Parameters
        ----------
        p
            The reader.
        ref
            The model.
        pointer
            The pointer's name.

        Returns
        -------
        PointerDetail
            The pointer and its version, the version without features.

        Raises
        ------
        PermissionDenied
            If the reader may not read the name.
        NotFoundError
            If no artifact has the name, it is not a model, or the pointer does not stand
            (`model_pointer_not_found`).
        ValidationError
            If the name belongs to a table or a view.
        """
        row = self._model_row(p, ref)
        found = [r for r in self._pointer_rows(row.id, pointer) if r.replaced_at is None]
        if not found:
            raise self._no_pointer(ref, pointer)
        (standing,) = found
        version = self.get_version(p, ref, standing.version)
        return PointerDetail(
            pointer=pointer_view(standing, self._principal_names([standing.deployed_by])),
            version=dataclasses.replace(version, features=()),
        )

    def pointer_history(
        self,
        p: PrincipalRef,
        ref: TableRef,
        pointer: str,
        *,
        limit: int = LIST_LIMIT_DEFAULT,
        cursor: str | None = None,
    ) -> Page[PointerHistoryEntry]:
        """List every move of one pointer of a model, newest first.

        Parameters
        ----------
        p
            The reader.
        ref
            The model.
        pointer
            The pointer's name.
        limit
            Most moves returned (1 to `PAGE_LIMIT_MAX`).
        cursor
            The `next_cursor` of the previous page.

        Returns
        -------
        Page of PointerHistoryEntry
            One page of moves: when, from and to which version, the commit and who.

        Raises
        ------
        PermissionDenied
            If the reader may not read the name.
        NotFoundError
            If no artifact has the name, it is not a model, or the pointer never stood
            (`model_pointer_not_found`).
        ValidationError
            If the name belongs to a table or a view, `limit` is out of range, or `cursor` is
            not one this list issued.
        """
        row = self._model_row(p, ref)
        rows = self._pointer_rows(row.id, pointer)
        if not rows:
            raise self._no_pointer(ref, pointer)
        closers = {r.replaced_by for r in rows if r.replaced_by is not None}
        commits = {
            version_id: sha
            for version_id, sha in self._session.execute(
                select(JobVersion.id, JobVersion.commit_sha).where(JobVersion.id.in_(closers))
            )
        }
        names = self._principal_names(
            [r.deployed_by for r in rows] + [r.replaced_by_principal for r in rows]
        )
        page = page_in_order(
            keyed_history(rows, commits=commits, names=names),
            kind="model-pointer-history",
            key_of=lambda pair: pair[0],
            limit=limit,
            cursor=cursor,
            descending=True,
            limit_max=PAGE_LIMIT_MAX,
        )
        return Page([move for _, move in page.items], page.next_cursor)

    def _can_read(self, p: PrincipalRef, environment: str) -> ab_read.CanRead:
        """Build the check of which prediction tables a reader of a model may read.

        Parameters
        ----------
        p
            The reader.
        environment
            The model's environment.

        Returns
        -------
        CanRead
            Dotted names → whether the reader has `READ_TABLE` on each, asked in one batch.
        """

        def can_read(names: Sequence[str]) -> list[bool]:
            questions: list[tuple[Action, Securable]] = []
            for name in names:
                ref = TableRef.from_dotted(environment, name)
                questions.append(
                    (Action.READ_TABLE, Securable.table_scope(environment, ref.namespace, ref.name))
                )
            return permits_each(self._authz, p, questions)

        return can_read

    # jscpd:ignore-start -- documented in the words of list_pointers; the code differs
    def list_ab_tests(
        self,
        p: PrincipalRef,
        ref: TableRef,
        *,
        status: AbTestStatus | None = None,
        limit: int = LIST_LIMIT_DEFAULT,
        cursor: str | None = None,
    ) -> Page[AbTestView]:
        """List the A/B tests of a model in its environment, the newest started first.

        Parameters
        ----------
        p
            The reader.
        ref
            The model.
        status
            Only running or only ended tests; every test when `None`.
        limit
            Most tests returned (1 to `PAGE_LIMIT_MAX`).
        cursor
            The `next_cursor` of the previous page.

        Returns
        -------
        Page of AbTestView
            One page; each test with the newest group sizes of the tables the reader may read.

        Raises
        ------
        PermissionDenied
            Without `READ_TABLE` on the model, whether it exists or not.
        NotFoundError
            When nothing has the name, or an artifact that is not a model has it.
        ValidationError
            For a table's or a view's name, a `limit` out of range, or a `cursor` from
            elsewhere.
        """
        row = self._model_row(p, ref)
        return ab_read.list_ab_tests(
            self._session,
            ref,
            row.id,
            self._can_read(p, ref.environment),
            status=status,
            limit=limit,
            cursor=cursor,
            limit_max=PAGE_LIMIT_MAX,
        )

    # jscpd:ignore-end

    def get_ab_test(self, p: PrincipalRef, ref: TableRef, test: str) -> AbTestView:
        """Show one A/B test of a model.

        Parameters
        ----------
        p
            The reader.
        ref
            The model.
        test
            The test's name.

        Returns
        -------
        AbTestView
            The test, with the newest group sizes of the tables the reader may read.

        Raises
        ------
        PermissionDenied
            If the reader may not read the name.
        NotFoundError
            If no artifact has the name, it is not a model, or no test of that name ever stood on
            it in the environment (`ab_test_not_found`).
        ValidationError
            If the name belongs to a table or a view.
        """
        row = self._model_row(p, ref)
        return ab_read.get_ab_test(
            self._session, ref, row.id, test, self._can_read(p, ref.environment)
        )

    def ab_test_history(
        self,
        p: PrincipalRef,
        ref: TableRef,
        test: str,
        *,
        limit: int = LIST_LIMIT_DEFAULT,
        cursor: str | None = None,
    ) -> Page[AbTestHistoryEntry]:
        """List every change of one A/B test of a model, newest first.

        Parameters
        ----------
        p
            The reader.
        ref
            The model.
        test
            The test's name.
        limit
            Most changes returned (1 to `PAGE_LIMIT_MAX`).
        cursor
            The `next_cursor` of the previous page.

        Returns
        -------
        Page of AbTestHistoryEntry
            One page of changes: what, the arms before and after, when, the commit and who.

        Raises
        ------
        PermissionDenied
            If the reader may not read the name.
        NotFoundError
            If no artifact has the name, it is not a model, or no test of that name ever stood on
            it (`ab_test_not_found`).
        ValidationError
            If the name belongs to a table or a view, `limit` is out of range, or `cursor` is
            not one this list issued.
        """
        row = self._model_row(p, ref)
        return ab_read.ab_test_history(
            self._session, ref, row.id, test, limit=limit, cursor=cursor, limit_max=PAGE_LIMIT_MAX
        )

    # jscpd:ignore-start -- documented in the words of ab_test_history; the code differs
    def ab_test_runs(
        self,
        p: PrincipalRef,
        ref: TableRef,
        test: str,
        *,
        limit: int = LIST_LIMIT_DEFAULT,
        cursor: str | None = None,
    ) -> AbTestRunPage:
        """List the group sizes of each scoring run of one A/B test, newest recorded first.

        Parameters
        ----------
        p
            The reader.
        ref
            The model.
        test
            The test's name.
        limit
            Most items returned (1 to `PAGE_LIMIT_MAX`).
        cursor
            The `next_cursor` of the previous page.

        Returns
        -------
        AbTestRunPage
            One page of sizes of the prediction tables the reader may read, and how many tables
            it may not.

        Raises
        ------
        PermissionDenied
            If the reader may not read the name.
        NotFoundError
            If no artifact has the name, it is not a model, or no test of that name ever stood on
            it (`ab_test_not_found`).
        ValidationError
            If the name belongs to a table or a view, `limit` is out of range, or `cursor` is
            not one this list issued.
        """
        row = self._model_row(p, ref)
        return ab_read.ab_test_runs(
            self._session,
            ref,
            row.id,
            test,
            self._can_read(p, ref.environment),
            limit=limit,
            cursor=cursor,
            limit_max=PAGE_LIMIT_MAX,
        )

    # jscpd:ignore-end

    def list_comparisons(
        self,
        p: PrincipalRef,
        ref: TableRef,
        graph: GraphService,
        *,
        limit: int = LIST_LIMIT_DEFAULT,
        cursor: str | None = None,
    ) -> ComparisonPage:
        """List the tables downstream of a model that hold a comparison, by name.

        Checks the model as every read under it does, then walks down from it as the reader
        (`lakana_core.ml.comparisons.find_comparisons`).

        Parameters
        ----------
        p
            The reader.
        ref
            The model.
        graph
            The metadata graph on the same session.
        limit
            Most tables returned (1 to `PAGE_LIMIT_MAX`).
        cursor
            The `next_cursor` of the previous page.

        Returns
        -------
        ComparisonPage
            One page of the tables the reader may read, and whether the search stopped at its
            cap.

        Raises
        ------
        PermissionDenied
            If the reader may not read the name, whether the model exists or not.
        NotFoundError
            If no artifact has the name, or it is not a model.
        ValidationError
            If the name belongs to a table or a view, `limit` is out of range, or `cursor` is
            not one this list issued.
        GraphBusyError
            If the walk ran past the graph's time budget.
        """
        self._model_row(p, ref)
        check_list_limit(limit, PAGE_LIMIT_MAX)
        found, truncated = find_comparisons(graph, self._session, p, ref.environment, ref)
        page = page_in_order(
            found,
            kind="model-comparisons",
            key_of=lambda table: (table.table,),
            limit=limit,
            cursor=cursor,
            limit_max=PAGE_LIMIT_MAX,
        )
        return ComparisonPage(page.items, page.next_cursor, truncated)

    @staticmethod
    def _no_pointer(ref: TableRef, pointer: str) -> NotFoundError:
        """Build the refusal of a pointer that does not stand.

        Parameters
        ----------
        ref
            The model.
        pointer
            The name asked for.

        Returns
        -------
        NotFoundError
            404, code `model_pointer_not_found`.
        """
        return NotFoundError(
            POINTER_NOT_FOUND.format(
                model=ref.dotted(), pointer=shown(pointer), environment=ref.environment
            ),
            code="model_pointer_not_found",
        )


def resolve_version(
    session: Session, environment: str, name: str, *, pin: int | None, run_id: uuid.UUID
) -> int | None:
    """Turn a model input's selector into the version its task loads: the one place it happens.

    Authorizes nothing and is for the worker only: it answers for any name, readable by the
    caller or not. A caller must have asked the authorization first and must show nothing of the
    answer to a principal that may not read the name.

    Parameters
    ----------
    session
        Database session.
    environment
        Environment name.
    name
        The model's dotted name.
    pin
        The version the input pins (``"gold.churn_model@7"``); `None` for none.
    run_id
        The consumer's run.

    Returns
    -------
    int or None
        A pinned version while it is live; without a pin, the highest live version a task of
        the same run stored, else the current one (`run_input_version`). `None` when there is no
        such version, or the name is not an artifact.
    """
    if pin is None:
        return run_input_version(session, environment, name, run_id)
    ref = TableRef.from_dotted(environment, name)
    table_id = resolve_table_id(session, environment, ref.namespace.joined(), ref.name)
    if table_id is None:
        return None
    return session.scalar(
        select(ArtifactVersion.version).where(
            ArtifactVersion.artifact_id == table_id,
            ArtifactVersion.version == pin,
            ArtifactVersion.deleted_at.is_(None),
        )
    )


def pointer_at(session: Session, artifact_id: uuid.UUID, pointer: str, at: datetime) -> int | None:
    """Read the version a pointer named at a moment: the one place a pointer becomes a version.

    A run reads its pointers as they stood when it was created, so a deploy that moves one
    while the run is in progress does not change what the run's later tasks load. Authorizes
    nothing and is for the worker only, as `resolve_version`.

    Parameters
    ----------
    session
        Database session.
    artifact_id
        The model's artifact.
    pointer
        The pointer's name.
    at
        The moment, such as the run's creation.

    Returns
    -------
    int or None
        The version of the pointer's row set at or before `at` and not replaced by then;
        `None` when the pointer did not stand then.
    """
    return session.scalar(
        select(MlModelPointer.version)
        .where(
            MlModelPointer.artifact_id == artifact_id,
            MlModelPointer.pointer == pointer,
            MlModelPointer.set_at <= at,
            (MlModelPointer.replaced_at.is_(None)) | (MlModelPointer.replaced_at > at),
        )
        .order_by(MlModelPointer.set_at.desc())
        .limit(1)
    )


def model_record(session: Session, artifact_id: uuid.UUID, version: int) -> MlModelVersion | None:
    """Read the training record of one model version.

    Authorizes nothing and is for the worker only, as `resolve_version`.

    Parameters
    ----------
    session
        Database session.
    artifact_id
        The model's artifact.
    version
        The version.

    Returns
    -------
    MlModelVersion or None
        Its record; `None` for a version stored as a plain artifact.
    """
    return session.scalar(
        select(MlModelVersion).where(
            MlModelVersion.artifact_id == artifact_id, MlModelVersion.version == version
        )
    )
