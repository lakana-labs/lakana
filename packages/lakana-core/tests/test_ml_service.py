"""Model versions in the artifact store: who stores one, what its record holds, who sees what."""

from __future__ import annotations

import dataclasses
import hashlib
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from botocore.exceptions import EndpointConnectionError
from core_test_helpers import (
    ARTIFACT_REF,
    artifact_document,
    artifact_service,
    deploy_assets,
    ensure_table,
    python_task_run,
    store_version,
    stored_model_version,
)
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from lakana_core.artifacts.service import ArtifactService, ArtifactSource
from lakana_core.auth import (
    Action,
    AllowAllAuthorization,
    AuthorizationService,
    BoundTask,
    PrincipalRef,
    RunContext,
    Securable,
    TaskScope,
)
from lakana_core.catalog.json_schema import ColumnSpec
from lakana_core.catalog.service import CatalogService
from lakana_core.drift.queue import TRAINING
from lakana_core.errors import (
    ConflictError,
    NotFoundError,
    PermissionDenied,
    StorageRefusedError,
    StorageUnavailableError,
    ValidationError,
)
from lakana_core.identifiers import TableRef
from lakana_core.ml import identity
from lakana_core.ml.identity import IS_A_MODEL, IS_A_MODEL_HIDDEN, MODEL_NEEDS_RECORD
from lakana_core.ml.record import ModelRecord, TrainingRecord, TrainingTable, parse_model_record
from lakana_core.ml.service import (
    MODEL_COLUMNS_STORAGE,
    MODEL_COMMIT_TASK_ONLY,
    MODEL_FEATURE_COLUMNS,
    MODEL_FEATURE_COLUMNS_ADDED,
    MODEL_FEATURE_COLUMNS_UNKNOWN,
    MODEL_READ_NOT_AN_INPUT,
    MODEL_READ_NOT_YOURS,
    MODEL_READ_OUTSIDE_INPUT,
    MODEL_TRAINING_SET_CHANGED,
    NO_MODEL_VERSION_YET,
    NO_RECORD,
    NOT_A_MODEL,
    MlModelService,
    model_record,
    pointer_at,
    resolve_version,
)
from lakana_core.models import (
    ArtifactBlob,
    ArtifactVersion,
    AuditEvent,
    AuditEventType,
    DriftProfile,
    Environment,
    EnvironmentDeployment,
    JobVersion,
    LineageEdge,
    MlModelPointer,
    MlModelVersion,
    QueryRun,
    Run,
    Table,
    TaskRun,
    TaskToken,
)
from lakana_core.models.query_run import QueryOrigin, QueryRunStatus, WriteMode
from lakana_core.pagination import PAGE_LIMIT_MAX
from lakana_core.projects.point_in_time import FeatureJoin, point_in_time_sql
from lakana_core.storage.resolver import StorageResolver
from lakana_core.storage.unavailable import TABLE_STORAGE_REFUSED, TABLE_STORAGE_UNREACHABLE

_FILES = {"model.pkl": b"\x80\x04K\x01."}
_TRAINING = {
    "train": {
        "spine": "silver.customers",
        "time": "as_of",
        "features": [
            {"table": "gold.usage", "key": ["customer_id"], "time": "day", "columns": ["minutes"]},
            {"table": "gold.base", "key": ["customer_id"], "time": None, "columns": ["plan"]},
        ],
    }
}


class _Reader:
    """Permits reading the named tables (and seeing policies, when asked), nothing else.

    Parameters
    ----------
    tables
        Dotted names the reader may read; the model itself is always readable.
    policies
        Whether the reader may see policies (`MANAGE_POLICY`).
    """

    def __init__(self, tables: set[str], *, policies: bool = False) -> None:
        self.tables = {*tables, ARTIFACT_REF.dotted()}
        self.policies = policies

    def permits(self, principal: PrincipalRef, action: Action, securable: Securable) -> bool:
        """Answer one question.

        Parameters
        ----------
        principal
            The reader.
        action
            The action.
        securable
            The object.

        Returns
        -------
        bool
            The answer.
        """
        if action is Action.MANAGE_POLICY:
            return self.policies
        if action is Action.READ_ENVIRONMENT:
            return True
        if action is not Action.READ_TABLE or securable.table is None:
            return False
        if securable.namespace is None:
            return False
        dotted = f"{'.'.join(securable.namespace.parts)}.{securable.table}"
        return dotted in self.tables

    def authorize(self, principal: PrincipalRef, action: Action, securable: Securable) -> None:
        """Refuse what `permits` refuses.

        Parameters
        ----------
        principal
            The reader.
        action
            The action.
        securable
            The object.

        Raises
        ------
        PermissionDenied
            If `permits` says no.
        """
        if not self.permits(principal, action, securable):
            raise PermissionDenied("no")


@dataclasses.dataclass
class _Trainer:
    """A running attempt of the asset that trains `models.churn`, and what it read."""

    task: TaskRun
    actor: PrincipalRef
    token: TaskToken
    reads: dict[str, list[uuid.UUID]]


def _token(session: Session, principal: PrincipalRef, task: TaskRun, claim: int = 1) -> TaskToken:
    """Mint a bound task token row for an attempt.

    Parameters
    ----------
    session
        Database session; commits.
    principal
        The run principal.
    task
        The task run.
    claim
        The attempt's claim.

    Returns
    -------
    TaskToken
        The row.
    """
    token = TaskToken(
        id=uuid.uuid4(),
        principal_id=principal.id,
        environment="dev",
        asset_scope=[],
        key_id=secrets.token_hex(8),
        secret_hash="0" * 64,
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        task_run_id=task.id,
        claim=claim,
    )
    session.add(token)
    session.commit()
    return token


def _read(
    session: Session,
    principal: PrincipalRef,
    token: TaskToken | None,
    snapshots: dict[str, int | None],
    restricted: list[str] | None = None,
    **fields: object,
) -> uuid.UUID:
    """Record a task's read that succeeded, as the worker leaves it.

    Parameters
    ----------
    session
        Database session; commits.
    principal
        Who submitted it.
    token
        The task token it was submitted with; `None` for a person's read.
    snapshots
        Its `read_snapshots`.
    restricted
        Its `restricted_tables`.
    **fields
        Columns to override.

    Returns
    -------
    uuid.UUID
        The query run's id.
    """
    env_id = session.scalars(select(Environment.id).where(Environment.name == "dev")).one()
    run = QueryRun(
        id=uuid.uuid4(),
        environment_id=env_id,
        principal_id=principal.id,
        sql_text="SELECT 1",
        origin=QueryOrigin.TASK if token is not None else QueryOrigin.WRITTEN,
        status=QueryRunStatus.SUCCEEDED,
        task_token_id=None if token is None else token.id,
        read_snapshots=snapshots,
        restricted_tables=restricted or [],
    )
    for name, value in fields.items():
        setattr(run, name, value)
    session.add(run)
    session.commit()
    return run.id


def _trainer(session: Session, principal: PrincipalRef, **extra: object) -> _Trainer:
    """Start an attempt of the model asset and record its two reads.

    Parameters
    ----------
    session
        Database session.
    principal
        The run principal.
    **extra
        Manifest entry keys to override.

    Returns
    -------
    _Trainer
        The attempt.
    """
    for namespace, table in (("silver", "rows"), ("silver", "customers"), ("gold", "usage")):
        ensure_table(session, "dev", namespace, table)
    task = python_task_run(
        session,
        principal.id,
        asset="models.churn",
        inputs={"rows": "silver.rows"},
        extra={"output": "model", "training_sets": _TRAINING, **extra},
    )
    token = _token(session, principal, task)
    bound = BoundTask(
        task_run_id=task.id,
        claim=1,
        asset="models.churn",
        inputs=("gold.usage", "silver.customers", "silver.rows"),
        readable=("gold.usage", "silver.customers", "silver.rows"),
        output="model",
    )
    actor = dataclasses.replace(
        principal,
        task_scope=TaskScope(environment="dev", asset_scope=[], token_id=token.id, bound=bound),
        run_context=RunContext(task_run_id=task.id, claim=1),
    )
    reads = {
        "train": [
            _read(
                session,
                principal,
                token,
                {"silver.customers": 11, "gold.usage": 22, "gold.base": 33},
                ["gold.base"],
            )
        ],
        "rows": [_read(session, principal, token, {"silver.rows": 44})],
    }
    return _Trainer(task, actor, token, reads)


def _record(trainer: _Trainer, **fields: object) -> ModelRecord:
    """Build the record the trainer's harness sends.

    Parameters
    ----------
    trainer
        The attempt.
    **fields
        Document fields to override.

    Returns
    -------
    ModelRecord
        The parsed record.
    """
    return parse_model_record(
        {
            "format": "pickle",
            "library": "scikit-learn",
            "library_version": "1.5.2",
            "model_class": "sklearn.linear_model.LogisticRegression",
            "features": [{"name": "minutes", "type": "BIGINT"}],
            "training_sets": [
                {
                    "parameter": "train",
                    "spine": "silver.customers",
                    "time": "as_of",
                    "tables": [
                        {
                            "table": "gold.usage",
                            "key": ["customer_id"],
                            "time": "day",
                            "columns": ["minutes"],
                        },
                        {
                            "table": "gold.base",
                            "key": ["customer_id"],
                            "time": None,
                            "columns": ["plan"],
                        },
                    ],
                }
            ],
            "reads": {k: [str(v) for v in ids] for k, ids in trainer.reads.items()},
            "params": {"C": 1.0},
            "metrics": {"auc": 0.9},
            **fields,
        }
    )


def _services(
    session: Session, tmp_path: Path, authz: AuthorizationService | None = None
) -> tuple[ArtifactService, MlModelService]:
    """Build the artifact and model services on a `dev` environment with `models`.

    Parameters
    ----------
    session
        Database session.
    tmp_path
        Storage directory.
    authz
        Authorization; allow-all when `None`.

    Returns
    -------
    tuple
        The two services.
    """
    rights = authz or AllowAllAuthorization()
    artifacts = artifact_service(session, tmp_path, rights)
    return artifacts, _reading(session, artifacts, rights)


def _reading(
    session: Session, artifacts: ArtifactService, authz: AuthorizationService
) -> MlModelService:
    """Build a model service whose artifact service shares its authorization.

    Parameters
    ----------
    session
        Database session.
    artifacts
        An artifact service, for its storage.
    authz
        The authorization both use.

    Returns
    -------
    MlModelService
        The service.
    """
    shared = ArtifactService(session, artifacts._storage, authz)
    return MlModelService(session, shared, authz)


def _as_task(trainer: _Trainer, **changes: object) -> PrincipalRef:
    """Give the trainer's token another bound task, as another manifest entry would.

    Parameters
    ----------
    trainer
        The attempt.
    **changes
        Fields of its `BoundTask` to change.

    Returns
    -------
    PrincipalRef
        The principal as that token authenticates it.
    """
    scope = trainer.actor.task_scope
    assert scope is not None
    assert scope.bound is not None
    bound = dataclasses.replace(scope.bound, **changes)  # type: ignore[arg-type]
    return dataclasses.replace(trainer.actor, task_scope=dataclasses.replace(scope, bound=bound))


def _upload(artifacts: ArtifactService, actor: PrincipalRef) -> uuid.UUID:
    """Begin an upload of the model file and send it.

    Parameters
    ----------
    artifacts
        The artifact service.
    actor
        Who uploads.

    Returns
    -------
    uuid.UUID
        The upload.
    """
    upload = artifacts.begin_upload(actor, ARTIFACT_REF, artifact_document(_FILES))
    data = _FILES["model.pkl"]
    for digest in upload.missing:
        assert digest == hashlib.sha256(data).hexdigest()
        artifacts.put_blob(actor, ARTIFACT_REF, upload.upload_id, digest, [data])
    return upload.upload_id


def _events(session: Session, kind: AuditEventType) -> list[AuditEvent]:
    """List the audit events of one type.

    Parameters
    ----------
    session
        Database session.
    kind
        The type.

    Returns
    -------
    list of AuditEvent
        Oldest first.
    """
    return list(
        session.scalars(
            select(AuditEvent).where(AuditEvent.event_type == kind).order_by(AuditEvent.occurred_at)
        )
    )


def test_a_model_task_stores_a_version_with_its_record(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    artifacts, models = _services(session, tmp_path)
    trainer = _trainer(session, principal)
    upload_id = _upload(artifacts, trainer.actor)
    result = models.commit_model(
        trainer.actor,
        ARTIFACT_REF,
        upload_id,
        _record(trainer),
        sources=[ArtifactSource("silver.customers"), ArtifactSource("gold.usage")],
    )
    assert result.version.version == 1
    assert result.version.task_run_id == trainer.task.id
    row = session.scalars(select(MlModelVersion)).one()
    assert row is not None
    assert result.model.id == row.id
    version_row = session.scalars(select(ArtifactVersion)).one()
    assert (row.artifact_version_id, row.version, row.format) == (version_row.id, 1, "pickle")
    assert row.runs_code is True
    assert row.inputs_json == {
        "rows": {
            "name": "silver.rows",
            "kind": "table",
            "snapshots": {"silver.rows": 44},
            "version": None,
        },
        "train": {
            "name": "silver.customers",
            "kind": "training_set",
            "snapshots": {"silver.customers": 11, "gold.usage": 22, "gold.base": 33},
            "version": None,
        },
    }
    assert row.restricted_json == ["gold.base"]
    assert row.features_json == [{"name": "minutes", "type": "BIGINT"}]
    assert row.params_json == {"C": 1.0}
    assert row.metrics_json == {"auc": 0.9}
    edges = {
        (edge.source_name, edge.source_snapshot_id) for edge in session.scalars(select(LineageEdge))
    }
    assert edges == {("silver.customers", 11), ("gold.usage", 22)}
    (added,) = _events(session, AuditEventType.ARTIFACT_VERSION_ADDED)
    (model_added,) = _events(session, AuditEventType.MODEL_VERSION_ADDED)
    assert model_added.detail == {
        "artifact": "models.churn",
        "version": 1,
        "format": "pickle",
        "runs_code": True,
        "library": "scikit-learn",
        "task_run_id": str(trainer.task.id),
        "commit_sha": "a" * 40,
        "principal": principal.name,
    }
    assert added.occurred_at <= model_added.occurred_at


def test_a_stored_version_queues_its_training_profile_with_it(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    """The version's commit queues one due training profile per training set, from its record."""
    artifacts, models = _services(session, tmp_path)
    trainer = _trainer(session, principal)
    upload_id = _upload(artifacts, trainer.actor)
    result = models.commit_model(trainer.actor, ARTIFACT_REF, upload_id, _record(trainer))
    (row,) = session.scalars(select(DriftProfile)).all()
    assert (row.subject, row.state, row.parameter) == (TRAINING, "due", "train")
    assert (row.model_version_id, row.task_run_id) == (result.model.id, trainer.task.id)
    assert row.read == {
        "sql": point_in_time_sql(
            "silver.customers",
            "as_of",
            [
                FeatureJoin("gold.usage", ("customer_id",), "day", ("minutes",)),
                FeatureJoin("gold.base", ("customer_id",), None, ("plan",)),
            ],
        ),
        "pins": {"silver.customers": 11, "gold.usage": 22, "gold.base": 33},
        "principal_id": str(trainer.actor.id),
        "columns": ["minutes"],
        "restricted": ["gold.base"],
    }


def test_a_refused_commit_queues_no_training_profile(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    """The profile is queued in the version's transaction: no version, no profile."""
    artifacts, models = _services(session, tmp_path)
    trainer = _trainer(session, principal)
    upload_id = _upload(artifacts, trainer.actor)
    with pytest.raises(PermissionDenied):
        models.commit_model(principal, ARTIFACT_REF, upload_id, _record(trainer))
    assert session.scalars(select(DriftProfile)).all() == []


def test_runs_code_is_the_servers_word(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    artifacts, models = _services(session, tmp_path)
    trainer = _trainer(session, principal)
    with pytest.raises(ValidationError, match="no field runs_code"):
        _record(trainer, runs_code=False)
    first = models.commit_model(
        trainer.actor, ARTIFACT_REF, _upload(artifacts, trainer.actor), _record(trainer)
    )
    second = models.commit_model(
        trainer.actor,
        ARTIFACT_REF,
        _upload(artifacts, trainer.actor),
        _record(trainer, format="skops"),
    )
    assert (first.model.runs_code, second.model.runs_code) == (True, False)


def test_a_read_of_another_attempt_is_refused(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    artifacts, models = _services(session, tmp_path)
    trainer = _trainer(session, principal)
    other_claim = _token(session, principal, trainer.task, claim=2)
    other_task = python_task_run(session, principal.id, asset="gold.other")
    other_task_token = _token(session, principal, other_task)
    strangers = [
        _read(session, principal, other_claim, {"silver.rows": 1}),
        _read(session, principal, other_task_token, {"silver.rows": 1}),
        _read(session, principal, None, {"silver.rows": 1}),
        _read(session, principal, trainer.token, {"silver.rows": 1}, status=QueryRunStatus.FAILED),
        _read(
            session,
            principal,
            trainer.token,
            {"silver.rows": 1},
            write_mode=WriteMode.APPEND,
        ),
        uuid.uuid4(),
    ]
    upload_id = _upload(artifacts, trainer.actor)
    for stranger in strangers:
        record = _record(trainer, reads={"rows": [str(stranger)]})
        with pytest.raises(ValidationError) as caught:
            models.commit_model(trainer.actor, ARTIFACT_REF, upload_id, record)
        assert str(caught.value) == MODEL_READ_NOT_YOURS.format(run_id=stranger)
        assert caught.value.code == "model_read_not_yours"
    undeclared = _record(trainer, reads={"other": [str(trainer.reads["rows"][0])]})
    with pytest.raises(ValidationError) as caught:
        models.commit_model(trainer.actor, ARTIFACT_REF, upload_id, undeclared)
    assert str(caught.value) == MODEL_READ_NOT_AN_INPUT.format(parameter="other")
    assert caught.value.code == "model_read_not_an_input"
    assert session.scalars(select(ArtifactVersion)).all() == []


def test_a_record_the_server_refuses_stores_nothing(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    artifacts, models = _services(session, tmp_path)
    trainer = _trainer(session, principal)
    upload_id = _upload(artifacts, trainer.actor)
    blobs = session.scalars(select(ArtifactBlob.sha256)).all()
    record = _record(trainer, training_sets=[])
    record = dataclasses.replace(
        record,
        training_sets=(
            TrainingRecord(
                "train", "silver.customers", "as_of", (TrainingTable("x.y", ("id",), None, ("a",)),)
            ),
        ),
    )
    with pytest.raises(ValidationError):
        models.commit_model(trainer.actor, ARTIFACT_REF, upload_id, record)
    assert session.scalars(select(ArtifactVersion)).all() == []
    assert session.scalars(select(MlModelVersion)).all() == []
    assert session.scalars(select(ArtifactBlob.sha256)).all() == blobs
    assert _events(session, AuditEventType.MODEL_VERSION_ADDED) == []
    # The upload is still open: the same upload commits once the record is right.
    assert models.commit_model(trainer.actor, ARTIFACT_REF, upload_id, _record(trainer)).version


def test_a_repeated_commit_returns_the_same_model_version(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    artifacts, models = _services(session, tmp_path)
    trainer = _trainer(session, principal)
    upload_id = _upload(artifacts, trainer.actor)
    first = models.commit_model(trainer.actor, ARTIFACT_REF, upload_id, _record(trainer))
    again = models.commit_model(trainer.actor, ARTIFACT_REF, upload_id, _record(trainer))
    assert again.version == first.version
    assert again.model.id == first.model.id
    assert again.deleted_versions == ()
    assert len(session.scalars(select(MlModelVersion)).all()) == 1
    assert len(_events(session, AuditEventType.MODEL_VERSION_ADDED)) == 1


def test_a_person_cannot_store_a_model_version(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    artifacts, models = _services(session, tmp_path)
    trainer = _trainer(session, principal)
    store_version(artifacts, principal, TableRef("dev", ARTIFACT_REF.namespace, "plain"), _FILES)
    plain = TableRef("dev", ARTIFACT_REF.namespace, "plain")
    upload = artifacts.begin_upload(principal, plain, artifact_document(_FILES))
    with pytest.raises(PermissionDenied) as caught:
        models.commit_model(principal, plain, upload.upload_id, _record(trainer))
    assert str(caught.value) == MODEL_COMMIT_TASK_ONLY
    assert caught.value.code == "model_commit_task_only"
    # An artifact task's token is no model task either.
    artifact_task = _as_task(trainer, output="artifact")
    upload_id = _upload(artifacts, trainer.actor)
    with pytest.raises(PermissionDenied) as caught:
        models.commit_model(artifact_task, ARTIFACT_REF, upload_id, _record(trainer))
    assert str(caught.value) == MODEL_COMMIT_TASK_ONLY
    assert caught.value.code == "model_commit_task_only"
    # Authorization comes first: a caller who may not write learns nothing more.
    _, refused = _services(session, tmp_path, _Reader(set()))
    with pytest.raises(PermissionDenied) as caught:
        refused.commit_model(principal, ARTIFACT_REF, uuid.uuid4(), _record(trainer))
    assert str(caught.value) == "no"


def test_an_upload_to_a_model_name_is_refused(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    artifacts, models = _services(session, tmp_path)
    trainer = _trainer(session, principal)
    # Declared as a model by a current deployment, with no version yet.
    deploy_assets(session, "dev", "repo", {"models.churn": {"kind": "python", "output": "model"}})
    models.commit_model(
        trainer.actor, ARTIFACT_REF, _upload(artifacts, trainer.actor), _record(trainer)
    )
    with pytest.raises(ConflictError) as caught:
        artifacts.begin_upload(principal, ARTIFACT_REF, artifact_document(_FILES))
    assert str(caught.value) == IS_A_MODEL.format(name="models.churn")
    assert caught.value.code == "is_a_model"
    with pytest.raises(ConflictError) as caught:
        artifacts.check_can_upload(principal, ARTIFACT_REF)
    assert str(caught.value) == IS_A_MODEL.format(name="models.churn")
    assert caught.value.code == "is_a_model"
    # A writer who may not read the artifact is not told that it is a model.
    writer = AllowWriteOnly()
    blind = ArtifactService(session, artifacts._storage, writer)
    with pytest.raises(ConflictError) as caught:
        blind.begin_upload(principal, ARTIFACT_REF, artifact_document(_FILES))
    assert str(caught.value) == IS_A_MODEL_HIDDEN
    assert caught.value.code == "conflict"
    # An upload begun before the name became a model cannot be committed by hand either.
    other = TableRef("dev", ARTIFACT_REF.namespace, "next")
    upload = artifacts.begin_upload(principal, other, artifact_document(_FILES))
    deploy_assets(session, "dev", "repo", {"models.next": {"kind": "python", "output": "model"}})
    with pytest.raises(ConflictError) as caught:
        artifacts.commit_upload(principal, other, upload.upload_id)
    assert str(caught.value) == IS_A_MODEL.format(name="models.next")
    assert caught.value.code == "is_a_model"
    # With the deployment gone, recorded versions still make it a model.
    deploy_assets(session, "dev", "repo", {})
    with pytest.raises(ConflictError):
        artifacts.begin_upload(principal, ARTIFACT_REF, artifact_document(_FILES))
    assert artifacts.begin_upload(principal, other, artifact_document(_FILES)).upload_id


class AllowWriteOnly(AllowAllAuthorization):
    """Permits everything but reading a table."""

    def permits(self, principal: PrincipalRef, action: Action, securable: Securable) -> bool:
        """Answer one question.

        Parameters
        ----------
        principal
            The caller.
        action
            The action.
        securable
            The object.

        Returns
        -------
        bool
            `False` for `READ_TABLE`, `True` otherwise.
        """
        return action is not Action.READ_TABLE


def test_a_model_task_cannot_use_the_plain_commit(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    artifacts, _ = _services(session, tmp_path)
    trainer = _trainer(session, principal)
    upload_id = _upload(artifacts, trainer.actor)
    with pytest.raises(ValidationError) as caught:
        artifacts.commit_upload(trainer.actor, ARTIFACT_REF, upload_id)
    assert str(caught.value) == MODEL_NEEDS_RECORD.format(name="models.churn")
    assert caught.value.code == "model_needs_record"
    assert session.scalars(select(ArtifactVersion)).all() == []


def test_a_training_set_other_than_the_manifests_is_refused(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    artifacts, models = _services(session, tmp_path)
    trainer = _trainer(session, principal)
    upload_id = _upload(artifacts, trainer.actor)
    base = _record(trainer).training_sets[0]
    for changed in (
        dataclasses.replace(base, parameter="rows"),
        dataclasses.replace(base, spine="silver.rows"),
        dataclasses.replace(base, time="other"),
        dataclasses.replace(base, tables=()),
    ):
        record = dataclasses.replace(_record(trainer), training_sets=(changed,))
        with pytest.raises(ValidationError) as caught:
            models.commit_model(trainer.actor, ARTIFACT_REF, upload_id, record)
        assert str(caught.value) == MODEL_TRAINING_SET_CHANGED.format(parameter=changed.parameter)
        assert caught.value.code == "model_training_set_changed"
    assert session.scalars(select(MlModelVersion)).all() == []


def test_keep_versions_prunes_model_versions_and_keeps_their_record(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    artifacts, models = _services(session, tmp_path)
    trainer = _trainer(session, principal, keep_versions=1)
    actor = _as_task(trainer, keep_versions=1)
    models.commit_model(actor, ARTIFACT_REF, _upload(artifacts, actor), _record(trainer))
    second = models.commit_model(
        actor, ARTIFACT_REF, _upload(artifacts, actor), _record(trainer, metrics={"auc": 0.95})
    )
    assert second.deleted_versions == (1,)
    records = session.scalars(select(MlModelVersion).order_by(MlModelVersion.version)).all()
    assert [(r.version, r.metrics_json) for r in records] == [(1, {"auc": 0.9}), (2, {"auc": 0.95})]
    listed = models.list_versions(principal, ARTIFACT_REF)
    assert [(v.version.version, v.version.deleted_at is not None) for v in listed.items] == [
        (2, False),
        (1, True),
    ]
    assert listed.next_cursor is None
    assert models.get_model(principal, ARTIFACT_REF).current_version == 2
    assert models.get_version(principal, ARTIFACT_REF, 1).metrics == {"auc": 0.9}


def _point(session: Session, version: int, pointer: str = "champion") -> MlModelPointer:
    """Make a pointer of `models.churn` in `dev` stand on a version, as a deploy would.

    Parameters
    ----------
    session
        Database session; committed here.
    version
        The version.
    pointer
        The pointer's name.

    Returns
    -------
    MlModelPointer
        The open row.
    """
    environment = session.scalars(select(Environment).where(Environment.name == "dev")).one()
    artifact_id = session.scalars(
        select(ArtifactVersion.artifact_id).where(ArtifactVersion.version == 1)
    ).first()
    assert artifact_id is not None
    row = MlModelPointer(
        id=uuid.uuid4(),
        environment_id=environment.id,
        artifact_id=artifact_id,
        pointer=pointer,
        seq=len(
            session.scalars(
                select(MlModelPointer.id).where(MlModelPointer.pointer == pointer)
            ).all()
        )
        + 1,
        version=version,
        job_version_id=uuid.uuid4(),
        commit_sha="a" * 40,
        set_at=datetime.now(UTC),
    )
    session.add(row)
    session.commit()
    return row


def _live(session: Session) -> list[int]:
    """List the live versions of `models.churn`, oldest first.

    Parameters
    ----------
    session
        Database session.

    Returns
    -------
    list of int
        Their numbers.
    """
    return list(
        session.scalars(
            select(ArtifactVersion.version)
            .where(ArtifactVersion.deleted_at.is_(None))
            .order_by(ArtifactVersion.version)
        )
    )


def test_keep_versions_keeps_pointed_versions(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    """Keep 2, the champion on 1: after five commits 1, 4 and 5 are live."""
    artifacts, models = _services(session, tmp_path)
    trainer = _trainer(session, principal, keep_versions=2)
    actor = _as_task(trainer, keep_versions=2)
    models.commit_model(actor, ARTIFACT_REF, _upload(artifacts, actor), _record(trainer))
    _point(session, 1)
    for _ in range(4):
        models.commit_model(actor, ARTIFACT_REF, _upload(artifacts, actor), _record(trainer))
    assert _live(session) == [1, 4, 5]


def test_a_moved_pointer_releases_its_version_to_the_next_prune(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    artifacts, models = _services(session, tmp_path)
    trainer = _trainer(session, principal, keep_versions=1)
    actor = _as_task(trainer, keep_versions=1)
    models.commit_model(actor, ARTIFACT_REF, _upload(artifacts, actor), _record(trainer))
    champion = _point(session, 1)
    models.commit_model(actor, ARTIFACT_REF, _upload(artifacts, actor), _record(trainer))
    assert _live(session) == [1, 2]
    champion.replaced_at = datetime.now(UTC)
    _point(session, 2)
    third = models.commit_model(actor, ARTIFACT_REF, _upload(artifacts, actor), _record(trainer))
    assert third.deleted_versions == (1,)
    assert _live(session) == [2, 3]


def test_versions_are_paged_newest_first(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    artifacts, models = _services(session, tmp_path)
    trainer = _trainer(session, principal)
    for auc in (0.7, 0.8, 0.9):
        models.commit_model(
            trainer.actor,
            ARTIFACT_REF,
            _upload(artifacts, trainer.actor),
            _record(trainer, metrics={"auc": auc}),
        )
    first = models.list_versions(principal, ARTIFACT_REF, limit=2)
    assert [v.version.version for v in first.items] == [3, 2]
    assert first.next_cursor is not None
    rest = models.list_versions(principal, ARTIFACT_REF, limit=2, cursor=first.next_cursor)
    assert ([v.version.version for v in rest.items], rest.next_cursor) == ([1], None)
    whole = models.list_versions(principal, ARTIFACT_REF, limit=PAGE_LIMIT_MAX)
    assert [v.version.version for v in whole.items] == [3, 2, 1]
    for limit in (0, PAGE_LIMIT_MAX + 1):
        with pytest.raises(ValidationError) as caught:
            models.list_versions(principal, ARTIFACT_REF, limit=limit)
        assert str(caught.value) == f"limit must be between 1 and 1000; got {limit}."
    with pytest.raises(ValidationError):
        models.list_versions(principal, ARTIFACT_REF, cursor="not-a-cursor")


def test_models_take_a_page_of_up_to_1000(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    _, models = _services(session, tmp_path)
    assert models.list_models(principal, "dev", limit=PAGE_LIMIT_MAX).items == []
    with pytest.raises(ValidationError) as caught:
        models.list_models(principal, "dev", limit=PAGE_LIMIT_MAX + 1)
    assert str(caught.value) == "limit must be between 1 and 1000; got 1001."


def test_the_model_refusals_carry_their_codes(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    artifacts, models = _services(session, tmp_path)
    store_version(artifacts, principal, ARTIFACT_REF, _FILES)
    with pytest.raises(NotFoundError) as caught:
        models.get_model(principal, ARTIFACT_REF)
    assert caught.value.code == "not_a_model"
    with pytest.raises(ValidationError) as refused:
        parse_model_record({"format": "onnx"})
    assert refused.value.code == "model_record_invalid"


def test_a_version_is_shown_only_with_what_its_reader_may_see(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    artifacts, models = _services(session, tmp_path)
    trainer = _trainer(session, principal)
    models.commit_model(
        trainer.actor, ARTIFACT_REF, _upload(artifacts, trainer.actor), _record(trainer)
    )
    everything = {"silver.rows", "silver.customers", "gold.usage", "gold.base"}
    full = _reading(session, artifacts, _Reader(everything, policies=True))
    shown = full.get_version(principal, ARTIFACT_REF)
    assert shown.restricted == ("gold.base",)
    assert [(i.parameter, dict(i.snapshots)) for i in shown.inputs] == [
        ("rows", {"silver.rows": 44}),
        ("train", {"gold.base": 33, "gold.usage": 22, "silver.customers": 11}),
    ]
    assert [t.table for t in shown.training_sets[0].tables] == ["gold.usage", "gold.base"]
    assert [f.name for f in shown.features] == ["minutes"]

    # A reader of every table who may not see policies never learns that one applied.
    no_policies = _reading(session, artifacts, _Reader(everything))
    assert no_policies.get_version(principal, ARTIFACT_REF).restricted == ()
    # Seeing policies is not enough: the table itself must be readable.
    blind_to_base = _reading(session, artifacts, _Reader(everything - {"gold.base"}, policies=True))
    hidden_base = blind_to_base.get_version(principal, ARTIFACT_REF)
    assert hidden_base.restricted == ()
    assert "gold.base" not in hidden_base.inputs[1].snapshots
    # A table the reader may not read is never named: not as an input, a snapshot, a spine or a
    # feature table; nothing says something was left out.
    narrow = _reading(session, artifacts, _Reader({"silver.rows"}, policies=True))
    seen = narrow.get_version(principal, ARTIFACT_REF)
    assert [(i.parameter, dict(i.snapshots)) for i in seen.inputs] == [
        ("rows", {"silver.rows": 44})
    ]
    assert seen.training_sets == ()
    assert seen.restricted == ()
    spine_only = _reading(session, artifacts, _Reader({"silver.customers"}))
    (training,) = spine_only.get_version(principal, ARTIFACT_REF).training_sets
    assert (training.spine, training.tables) == ("silver.customers", ())
    # The listing applies the same filter.
    (listed,) = narrow.list_versions(principal, ARTIFACT_REF).items
    assert (listed.restricted, listed.training_sets, listed.features) == ((), (), ())


def test_an_artifact_is_not_a_model(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    artifacts, models = _services(session, tmp_path)
    store_version(artifacts, principal, ARTIFACT_REF, _FILES)
    for read in (models.get_model, models.list_versions, models.get_version):
        with pytest.raises(NotFoundError) as caught:
            read(principal, ARTIFACT_REF)
        assert str(caught.value) == NOT_A_MODEL.format(name="models.churn")
        assert caught.value.code == "not_a_model"
    assert models.list_models(principal, "dev").items == []
    refused = _reading(session, artifacts, _NoRead())
    missing = TableRef("dev", ARTIFACT_REF.namespace, "nothing")
    for ref in (ARTIFACT_REF, missing):
        with pytest.raises(PermissionDenied) as caught:
            refused.get_model(principal, ref)
        assert str(caught.value) == "no read"


class _NoRead(AllowAllAuthorization):
    """Refuses reading any table."""

    def authorize(self, principal: PrincipalRef, action: Action, securable: Securable) -> None:
        """Refuse `READ_TABLE`.

        Parameters
        ----------
        principal
            The caller.
        action
            The action.
        securable
            The object.

        Raises
        ------
        PermissionDenied
            For `READ_TABLE`.
        """
        if action is Action.READ_TABLE:
            raise PermissionDenied("no read")

    def permits(self, principal: PrincipalRef, action: Action, securable: Securable) -> bool:
        """Answer as `authorize` would.

        Parameters
        ----------
        principal
            The caller.
        action
            The action.
        securable
            The object.

        Returns
        -------
        bool
            `False` for `READ_TABLE`.
        """
        return action is not Action.READ_TABLE


def test_models_list_only_models_the_reader_may_read(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    artifacts, models = _services(session, tmp_path)
    trainer = _trainer(session, principal)
    models.commit_model(
        trainer.actor, ARTIFACT_REF, _upload(artifacts, trainer.actor), _record(trainer)
    )
    store_version(artifacts, principal, TableRef("dev", ARTIFACT_REF.namespace, "plain"), _FILES)
    page = models.list_models(principal, "dev")
    assert [m.ref.dotted() for m in page.items] == ["models.churn"]
    (churn,) = page.items
    assert (
        churn.current_version,
        churn.versions,
        churn.latest_format,
        churn.runs_code_versions,
    ) == (
        1,
        1,
        "pickle",
        1,
    )
    reader = _reading(session, artifacts, _Reader(set()))
    assert [m.ref.dotted() for m in reader.list_models(principal, "dev").items] == ["models.churn"]
    nobody = _reading(session, artifacts, _NoRead())
    assert nobody.list_models(principal, "dev").items == []


def test_a_model_without_a_version_or_a_record_says_so(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    artifacts, models = _services(session, tmp_path)
    trainer = _trainer(session, principal)
    _upload(artifacts, trainer.actor)  # creates the artifact, stores no version
    store_version(artifacts, principal, TableRef("dev", ARTIFACT_REF.namespace, "old"), _FILES)
    deploy_assets(
        session,
        "dev",
        "repo",
        {
            "models.churn": {"kind": "python", "output": "model"},
            "models.old": {"kind": "python", "output": "model"},
        },
    )
    with pytest.raises(NotFoundError) as caught:
        models.get_version(principal, ARTIFACT_REF)
    assert str(caught.value) == NO_MODEL_VERSION_YET.format(name="models.churn")
    assert caught.value.code == "no_model_version_yet"
    old = TableRef("dev", ARTIFACT_REF.namespace, "old")
    with pytest.raises(NotFoundError) as caught:
        models.get_version(principal, old, 1)
    assert str(caught.value) == NO_RECORD.format(version=1, name="models.old")
    assert caught.value.code == "model_version_without_record"
    assert models.list_versions(principal, old).items == []
    assert models.get_model(principal, old).current_version is None


def test_a_restricted_name_that_is_no_table_name_is_never_shown(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    artifacts, models = _services(session, tmp_path)
    trainer = _trainer(session, principal)
    _read(session, principal, trainer.token, {}, ["loose", "silver.rows"])
    # A read of no declared input's tables is filed under none, and still counts for policies.
    _read(session, principal, trainer.token, {"other.t": 5}, [])
    models.commit_model(
        trainer.actor, ARTIFACT_REF, _upload(artifacts, trainer.actor), _record(trainer)
    )
    row = session.scalars(select(MlModelVersion)).one()
    assert row.restricted_json == ["gold.base", "loose", "silver.rows"]
    everything = {"silver.rows", "silver.customers", "gold.usage", "gold.base"}
    shown = _reading(session, artifacts, _Reader(everything, policies=True))
    assert shown.get_version(principal, ARTIFACT_REF).restricted == ("gold.base", "silver.rows")


def test_a_read_the_record_leaves_out_still_counts(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    """What a policy applied to, and the snapshots, come from every read of the attempt."""
    artifacts, models = _services(session, tmp_path)
    trainer = _trainer(session, principal)
    record = _record(trainer, reads={"rows": [str(trainer.reads["rows"][0])]})
    models.commit_model(trainer.actor, ARTIFACT_REF, _upload(artifacts, trainer.actor), record)
    row = session.scalars(select(MlModelVersion)).one()
    assert row.restricted_json == ["gold.base"]
    # The unnamed training read is filed under the one input whose tables it read.
    assert row.inputs_json["train"]["snapshots"] == {
        "silver.customers": 11,
        "gold.usage": 22,
        "gold.base": 33,
    }


def test_a_read_filed_under_another_input_is_refused(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    artifacts, models = _services(session, tmp_path)
    trainer = _trainer(session, principal)
    rows_read = trainer.reads["rows"][0]
    record = _record(trainer, reads={"train": [str(rows_read)]})
    with pytest.raises(ValidationError) as caught:
        models.commit_model(trainer.actor, ARTIFACT_REF, _upload(artifacts, trainer.actor), record)
    assert str(caught.value) == MODEL_READ_OUTSIDE_INPUT.format(
        run_id=rows_read, table="silver.rows", parameter="train"
    )
    assert caught.value.code == "model_read_outside_input"
    assert session.scalars(select(MlModelVersion)).all() == []


def test_a_feature_tables_key_or_time_other_than_the_manifests_is_refused(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    artifacts, models = _services(session, tmp_path)
    trainer = _trainer(session, principal)
    upload_id = _upload(artifacts, trainer.actor)
    base = _record(trainer).training_sets[0]
    usage, rest = base.tables[0], base.tables[1:]
    for changed in (
        dataclasses.replace(usage, key=("other",)),
        dataclasses.replace(usage, time=None),
    ):
        training = dataclasses.replace(base, tables=(changed, *rest))
        record = dataclasses.replace(_record(trainer), training_sets=(training,))
        with pytest.raises(ValidationError) as caught:
            models.commit_model(trainer.actor, ARTIFACT_REF, upload_id, record)
        assert str(caught.value) == MODEL_TRAINING_SET_CHANGED.format(parameter="train")


def test_a_feature_tables_columns_other_than_the_manifests_are_refused(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    """The columns the training set names, in their order: never others, more or fewer."""
    artifacts, models = _services(session, tmp_path)
    trainer = _trainer(session, principal)
    upload_id = _upload(artifacts, trainer.actor)
    base = _record(trainer).training_sets[0]
    usage, rest = base.tables[0], base.tables[1:]
    for columns in (("seconds",), ("minutes", "seconds"), ()):
        training = dataclasses.replace(
            base, tables=(dataclasses.replace(usage, columns=columns), *rest)
        )
        record = dataclasses.replace(_record(trainer), training_sets=(training,))
        with pytest.raises(ValidationError) as caught:
            models.commit_model(trainer.actor, ARTIFACT_REF, upload_id, record)
        assert str(caught.value) == MODEL_FEATURE_COLUMNS.format(
            parameter="train", table="gold.usage"
        )
        assert caught.value.code == "model_feature_columns"
    assert str(caught.value) == (
        "Training set `train`: feature table `gold.usage` gave its read other columns than the "
        "record names for it; a model records the columns its training read took."
    )
    assert session.scalars(select(MlModelVersion)).all() == []


_WHOLE = {
    "train": {
        **_TRAINING["train"],
        "features": [
            {"table": "gold.usage", "key": ["customer_id"], "time": "day", "columns": None},
            {"table": "gold.base", "key": ["customer_id"], "time": None, "columns": ["plan"]},
        ],
    }
}


class _Columns:
    """A catalog stand-in: the columns of `gold.usage` at each snapshot and as it is now."""

    def __init__(
        self,
        at: dict[int, list[str] | None],
        now: list[str],
        *,
        kind: str = "TABLE",
        fails: BaseException | None = None,
    ) -> None:
        self.at = at
        self.now = now
        self.kind = kind
        self.fails = fails
        self.asked: list[tuple[str, int | None]] = []

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Have the catalog answer from this stand-in.

        Parameters
        ----------
        monkeypatch
            Pytest's monkeypatch.
        """
        stand_in = self

        def at_snapshot(
            self: CatalogService, p: PrincipalRef, ref: TableRef, snapshot_id: int
        ) -> list[str] | None:
            assert p.run_context is not None
            stand_in.asked.append((ref.dotted(), snapshot_id))
            if stand_in.fails is not None:
                raise stand_in.fails
            return stand_in.at.get(snapshot_id)

        def describe(
            self: CatalogService, p: PrincipalRef, ref: TableRef, *, with_actions: bool
        ) -> SimpleNamespace:
            assert with_actions is False
            stand_in.asked.append((ref.dotted(), None))
            if stand_in.fails is not None:
                raise stand_in.fails
            return SimpleNamespace(
                kind=stand_in.kind, columns=[SimpleNamespace(name=c) for c in stand_in.now]
            )

        monkeypatch.setattr(CatalogService, "columns_at_snapshot", at_snapshot)
        monkeypatch.setattr(CatalogService, "describe_table", describe)


def _whole_record(trainer: _Trainer, columns: tuple[str, ...]) -> ModelRecord:
    """Build the trainer's record with `gold.usage` taken whole, naming `columns` for it.

    Parameters
    ----------
    trainer
        The attempt.
    columns
        The columns the record names for `gold.usage`.

    Returns
    -------
    ModelRecord
        The record.
    """
    base = _record(trainer).training_sets[0]
    usage, rest = base.tables[0], base.tables[1:]
    training = dataclasses.replace(
        base, tables=(dataclasses.replace(usage, columns=columns), *rest)
    )
    return dataclasses.replace(_record(trainer), training_sets=(training,))


def test_a_whole_feature_table_is_judged_by_the_snapshot_its_read_saw(
    session: Session, tmp_path: Path, principal: PrincipalRef, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A column added to the table after the read does not refuse the commit."""
    artifacts, models = _services(session, tmp_path)
    trainer = _trainer(session, principal, training_sets=_WHOLE)
    catalog = _Columns(
        {22: ["customer_id", "Day", "minutes", "calls"]},
        ["customer_id", "Day", "minutes", "calls", "added_since"],
    )
    catalog.install(monkeypatch)
    upload_id = _upload(artifacts, trainer.actor)
    for columns in (("calls", "minutes"), ("minutes", "calls", "added_since")):
        with pytest.raises(ValidationError) as caught:
            models.commit_model(
                trainer.actor, ARTIFACT_REF, upload_id, _whole_record(trainer, columns)
            )
        assert str(caught.value) == MODEL_FEATURE_COLUMNS.format(
            parameter="train", table="gold.usage"
        )
        assert caught.value.code == "model_feature_columns"
    stored = models.commit_model(
        trainer.actor, ARTIFACT_REF, upload_id, _whole_record(trainer, ("minutes", "calls"))
    )
    assert stored.model.training_json[0]["tables"][0]["columns"] == ["minutes", "calls"]
    assert set(catalog.asked) == {("gold.usage", 22)}


def test_a_column_added_before_the_read_is_refused_for_another_attempt(
    session: Session, tmp_path: Path, principal: PrincipalRef, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The worker named the columns, then `calls` was added, then the task read the table.

    Only added columns are retried: with one renamed or dropped as well, the refusal is final.
    """
    artifacts, models = _services(session, tmp_path)
    trainer = _trainer(session, principal, training_sets=_WHOLE)
    _Columns({22: ["customer_id", "calls", "Day", "minutes"]}, []).install(monkeypatch)
    upload_id = _upload(artifacts, trainer.actor)
    with pytest.raises(ConflictError) as caught:
        models.commit_model(
            trainer.actor, ARTIFACT_REF, upload_id, _whole_record(trainer, ("minutes",))
        )
    assert caught.value.code == "model_feature_columns_added"
    assert str(caught.value) == MODEL_FEATURE_COLUMNS_ADDED.format(
        parameter="train", table="gold.usage"
    )
    with pytest.raises(ValidationError) as final:
        models.commit_model(
            trainer.actor, ARTIFACT_REF, upload_id, _whole_record(trainer, ("minutes", "gone"))
        )
    assert final.value.code == "model_feature_columns"
    assert session.scalars(select(MlModelVersion)).all() == []


def test_a_feature_table_whose_read_snapshot_is_gone_is_refused_for_another_attempt(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    """The real catalog: `gold.usage` has no metadata, so snapshot 22 cannot be found."""
    artifacts, models = _services(session, tmp_path)
    trainer = _trainer(session, principal, training_sets=_WHOLE)
    upload_id = _upload(artifacts, trainer.actor)
    with pytest.raises(ConflictError) as caught:
        models.commit_model(
            trainer.actor, ARTIFACT_REF, upload_id, _whole_record(trainer, ("minutes",))
        )
    assert str(caught.value) == MODEL_FEATURE_COLUMNS_UNKNOWN.format(
        parameter="train", table="gold.usage"
    )
    assert caught.value.code == "model_feature_columns_unknown"
    assert str(caught.value) == (
        "Training set `train`: the columns feature table `gold.usage` had when this task read it "
        "cannot be found (its snapshot is gone, or no read of this task saw it); run the asset "
        "again."
    )
    assert session.scalars(select(MlModelVersion)).all() == []


@pytest.mark.parametrize(
    ("reads", "kind", "accepted"),
    [
        ({"silver.customers": 11, "gold.usage": None, "gold.base": 33}, "TABLE", True),
        ({"silver.customers": 11, "gold.base": 33}, "VIEW", True),
        ({"silver.customers": 11, "gold.base": 33}, "TABLE", False),
    ],
    ids=["read-without-a-snapshot", "a-view", "never-read"],
)
def test_a_feature_table_read_without_a_snapshot_is_judged_as_it_is_now(
    session: Session,
    tmp_path: Path,
    principal: PrincipalRef,
    monkeypatch: pytest.MonkeyPatch,
    reads: dict[str, int | None],
    kind: str,
    accepted: bool,
) -> None:
    """An empty table and a view have no snapshot; a table no read saw cannot be judged."""
    artifacts, models = _services(session, tmp_path)
    trainer = _trainer(session, principal, training_sets=_WHOLE)
    for run in session.scalars(select(QueryRun)).all():
        if run.read_snapshots and "gold.usage" in run.read_snapshots:
            run.read_snapshots = reads
    session.commit()
    _Columns({}, ["customer_id", "Day", "minutes"], kind=kind).install(monkeypatch)
    upload_id = _upload(artifacts, trainer.actor)
    record = _whole_record(trainer, ("minutes",))
    if accepted:
        models.commit_model(trainer.actor, ARTIFACT_REF, upload_id, record)
    else:
        with pytest.raises(ConflictError, match="cannot be found"):
            models.commit_model(trainer.actor, ARTIFACT_REF, upload_id, record)


@pytest.mark.parametrize(
    ("fails", "refusal"),
    [
        (OSError("connection reset"), StorageUnavailableError),
        (PermissionDenied("no"), ConflictError),
        (NotFoundError("gone"), ConflictError),
    ],
)
def test_a_feature_table_that_cannot_be_read_now_is_refused_for_another_attempt(
    session: Session,
    tmp_path: Path,
    principal: PrincipalRef,
    monkeypatch: pytest.MonkeyPatch,
    fails: BaseException,
    refusal: type[Exception],
) -> None:
    """A storage error is a 503, never a 500; a table gone or no longer readable is a 409."""
    artifacts, models = _services(session, tmp_path)
    trainer = _trainer(session, principal, training_sets=_WHOLE)
    _Columns({}, [], fails=fails).install(monkeypatch)
    upload_id = _upload(artifacts, trainer.actor)
    with pytest.raises(refusal) as caught:
        models.commit_model(
            trainer.actor, ARTIFACT_REF, upload_id, _whole_record(trainer, ("minutes",))
        )
    if refusal is StorageUnavailableError:
        assert str(caught.value) == (
            "The columns of feature table `gold.usage` could not be read (storage error); run "
            "the asset again."
        )
    assert session.scalars(select(MlModelVersion)).all() == []


@pytest.mark.parametrize(
    ("error", "refusal", "message"),
    [
        (
            OSError("AWS Error ACCESS_DENIED during HeadObject operation: s3://lake/dev"),
            StorageRefusedError,
            TABLE_STORAGE_REFUSED.format(environment="dev"),
        ),
        (
            PermissionError("s3://lake/dev"),
            StorageRefusedError,
            TABLE_STORAGE_REFUSED.format(environment="dev"),
        ),
        (
            EndpointConnectionError(endpoint_url="http://10.0.0.7:8333"),
            StorageUnavailableError,
            MODEL_COLUMNS_STORAGE.format(table="gold.usage"),
        ),
        (
            ConnectionRefusedError("10.0.0.7:8333"),
            StorageUnavailableError,
            TABLE_STORAGE_UNREACHABLE.format(environment="dev"),
        ),
    ],
    ids=["s3-refused", "refused", "s3-down", "down"],
)
def test_a_commit_tells_refused_credentials_from_a_storage_that_is_down(
    session: Session,
    tmp_path: Path,
    principal: PrincipalRef,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    refusal: type[Exception],
    message: str,
) -> None:
    """The real catalog reads the metadata of `gold.usage` from a storage that fails."""
    artifacts, models = _services(session, tmp_path)
    trainer = _trainer(session, principal, training_sets=_WHOLE)
    upload_id = _upload(artifacts, trainer.actor)
    usage = session.scalars(select(Table).where(Table.name == "usage")).one()
    usage.metadata_location = "s3://lake/dev/usage.metadata.json"
    session.commit()

    def failing(*args: object) -> None:
        raise error

    monkeypatch.setattr("lakana_core.catalog.service.read_metadata", failing)
    with pytest.raises(refusal) as caught:
        models.commit_model(
            trainer.actor, ARTIFACT_REF, upload_id, _whole_record(trainer, ("minutes",))
        )
    assert str(caught.value) == message
    assert session.scalars(select(MlModelVersion)).all() == []


def test_an_older_runs_artifact_task_cannot_store_a_plain_version_of_a_model(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    """An older run's artifact task is refused once a newer deployment makes the name a model.

    Its run's project version still says output="artifact"; the current deployment decides. The
    upload is complete, so nothing but the model check stops its commit.
    """
    artifacts, _ = _services(session, tmp_path)
    trainer = _trainer(session, principal, output="artifact")
    artifact_task = _as_task(trainer, output="artifact")
    upload_id = _upload(artifacts, artifact_task)
    deploy_assets(session, "dev", "repo", {"models.churn": {"kind": "python", "output": "model"}})
    with pytest.raises(ConflictError) as caught:
        artifacts.commit_upload(artifact_task, ARTIFACT_REF, upload_id)
    assert str(caught.value) == IS_A_MODEL.format(name="models.churn")
    assert caught.value.code == "is_a_model"
    with pytest.raises(ConflictError) as caught:
        artifacts.begin_upload(artifact_task, ARTIFACT_REF, artifact_document(_FILES))
    assert str(caught.value) == IS_A_MODEL.format(name="models.churn")
    assert caught.value.code == "is_a_model"
    assert session.scalars(select(ArtifactVersion)).all() == []


def test_an_artifact_task_of_the_only_deployment_stores_without_reading_the_manifests(
    session: Session, tmp_path: Path, principal: PrincipalRef, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its token already says what the one current manifest declares; a second project's is read."""
    artifacts, _ = _services(session, tmp_path)
    trainer = _trainer(session, principal, output="artifact")
    task = _as_task(trainer, output="artifact")
    run = session.scalars(select(Run).where(Run.id == trainer.task.run_id)).one()
    version = session.scalars(select(JobVersion).where(JobVersion.id == run.job_version_id)).one()
    session.add(
        EnvironmentDeployment(
            environment_id=run.environment_id,
            repository_id=version.repository_id,
            current_job_version_id=version.id,
        )
    )
    session.commit()
    with monkeypatch.context() as unread:
        unread.setattr(identity, "deployed_entries", lambda *_: pytest.fail("read the manifests"))
        artifacts.commit_upload(task, ARTIFACT_REF, _upload(artifacts, task))
    deploy_assets(session, "dev", "other", {"models.churn": {"kind": "python", "output": "model"}})
    with pytest.raises(ConflictError) as caught:
        artifacts.begin_upload(task, ARTIFACT_REF, artifact_document(_FILES))
    assert caught.value.code == "is_a_model"


def test_a_page_of_models_costs_the_same_statements_however_long_it_is(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    """Each model of the page still shows its own versions: live, deleted or none."""
    _, models = _services(session, tmp_path)
    stored_model_version(session, "dev", "models.churn", 1)
    statements: list[str] = []

    def record_statement(_c: object, _k: object, statement: str, *_rest: object) -> None:
        statements.append(statement)

    engine = session.get_bind()
    event.listen(engine, "before_cursor_execute", record_statement)
    try:
        models.list_models(principal, "dev")
        one = len(statements)
        for version, stored_format in ((2, "pickle"), (3, "skops")):
            stored_model_version(
                session, "dev", "models.churn", version, format=stored_format, deleted=version == 3
            )
        stored_model_version(session, "dev", "models.gone", 1, deleted=True)
        stored_model_version(session, "dev", "models.next", 7, format="skops")
        stored_model_version(session, "dev", "models.plain", 1, record=False)
        deploy_assets(
            session, "dev", "repo", {"models.plain": {"kind": "python", "output": "model"}}
        )
        statements.clear()
        page = models.list_models(principal, "dev")
        assert len(statements) == one
    finally:
        event.remove(engine, "before_cursor_execute", record_statement)
    shown = {
        m.ref.name: (m.current_version, m.versions, m.latest_format, m.runs_code_versions)
        for m in page.items
    }
    assert shown == {
        "churn": (2, 3, "skops", 2),
        "gone": (None, 1, "pickle", 0),
        "next": (7, 1, "skops", 0),
        "plain": (None, 0, None, 0),
    }
    created = {v.version: v.created_at for v in session.scalars(select(ArtifactVersion))}
    assert [m.trained_at for m in page.items] == [created[2], None, created[7], None]


def _view_over_x(session: Session, tmp_path: Path, principal: PrincipalRef) -> None:
    """Create `gold.x` and the view `gold.v` over it.

    Parameters
    ----------
    session
        Database session.
    tmp_path
        Storage directory.
    principal
        The creator.
    """
    ensure_table(session, "dev", "gold", "x")
    catalog = CatalogService(session, StorageResolver(session), AllowAllAuthorization())
    catalog.create_or_replace_view(
        principal,
        TableRef.from_dotted("dev", "gold.v"),
        sql="SELECT id FROM gold.x",
        references=catalog.resolve_lineage_sources(principal, "dev", ["gold.x"]),
        columns=[ColumnSpec(name="id", type="long", nullable=True)],
    )


def test_reads_through_a_view_are_filed_by_the_tables_behind_it(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    artifacts, models = _services(session, tmp_path)
    _view_over_x(session, tmp_path, principal)
    trainer = _trainer(
        session,
        principal,
        inputs={"rows": "silver.rows", "v": "gold.v", "u": "gold.usage"},
    )
    through_view = _read(session, principal, trainer.token, {"gold.x": 7})
    # A read of gold.usage alone fits both `u` and the training set; a join of two inputs fits
    # neither. Both are left out of the record, filed under no input, and count for policies.
    _read(session, principal, trainer.token, {"gold.usage": 8}, ["gold.usage"])
    _read(session, principal, trainer.token, {"silver.rows": 9, "gold.x": 10}, ["gold.x"])
    upload_id = _upload(artifacts, trainer.actor)
    named = {parameter: [str(i) for i in ids] for parameter, ids in trainer.reads.items()}
    misfiled = _record(trainer, reads={**named, "rows": [*named["rows"], str(through_view)]})
    with pytest.raises(ValidationError) as caught:
        models.commit_model(trainer.actor, ARTIFACT_REF, upload_id, misfiled)
    assert str(caught.value) == MODEL_READ_OUTSIDE_INPUT.format(
        run_id=through_view, table="gold.x", parameter="rows"
    )
    assert caught.value.code == "model_read_outside_input"
    filed = _record(trainer, reads={**named, "v": [str(through_view)]})
    models.commit_model(trainer.actor, ARTIFACT_REF, upload_id, filed)
    row = session.scalars(select(MlModelVersion)).one()
    assert row.inputs_json["v"]["snapshots"] == {"gold.x": 7}
    assert row.inputs_json["u"]["snapshots"] == {}
    # Not the join's 9: it is not filed under the input of its first table.
    assert row.inputs_json["rows"]["snapshots"] == {"silver.rows": 44}
    assert row.inputs_json["train"]["snapshots"] == {
        "silver.customers": 11,
        "gold.usage": 22,
        "gold.base": 33,
    }
    assert row.restricted_json == ["gold.base", "gold.usage", "gold.x"]


def test_a_scoring_set_read_of_a_model_task_is_filed_under_it(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    """A model trained on another model's scores reads them through a scoring set."""
    artifacts, models = _services(session, tmp_path)
    scoring = {
        "scored": {
            "spine": "silver.customers",
            "time": None,
            "model": "rows",
            "features": [
                {"table": "gold.usage", "key": ["customer_id"], "time": "day", "columns": None}
            ],
        }
    }
    trainer = _trainer(session, principal, input_kinds={"rows": "model"}, scoring_sets=scoring)
    scored = _read(session, principal, trainer.token, {"silver.customers": 12, "gold.usage": 23})
    reads = {"train": trainer.reads["train"], "scored": [scored]}
    record = _record(trainer, reads={k: [str(v) for v in ids] for k, ids in reads.items()})
    models.commit_model(
        trainer.actor, ARTIFACT_REF, _upload(artifacts, trainer.actor), record, sources=[]
    )
    row = session.scalars(select(MlModelVersion)).one()
    assert row.inputs_json["scored"] == {
        "name": "silver.customers",
        "kind": "scoring_set",
        "snapshots": {"silver.customers": 12, "gold.usage": 23},
        "version": None,
    }
    assert row.inputs_json["rows"]["kind"] == "model"


def test_an_outcome_set_read_of_a_model_task_is_filed_under_it(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    """Its spine and outcome table are the parameter's reach, as a training set's tables are."""
    artifacts, models = _services(session, tmp_path)
    judged = {
        "judged": {
            "spine": "silver.customers",
            "outcome": "gold.usage",
            "key": ["customer_id"],
            "time": "day",
            "outcome_time": "day",
            "within": 86400,
            "at": None,
            "settle": 0,
            "columns": [],
            "name": "used",
        }
    }
    trainer = _trainer(session, principal, outcome_sets=judged)
    read = _read(session, principal, trainer.token, {"silver.customers": 12, "gold.usage": 23})
    reads = {"train": trainer.reads["train"], "judged": [read]}
    record = _record(trainer, reads={k: [str(v) for v in ids] for k, ids in reads.items()})
    models.commit_model(
        trainer.actor, ARTIFACT_REF, _upload(artifacts, trainer.actor), record, sources=[]
    )
    row = session.scalars(select(MlModelVersion)).one()
    assert row.inputs_json["judged"] == {
        "name": "silver.customers",
        "kind": "outcome_set",
        "snapshots": {"silver.customers": 12, "gold.usage": 23},
        "version": None,
    }


def test_a_model_input_resolves_its_own_runs_version_else_current(session: Session) -> None:
    """Without a pin: the highest live version (no task of this run stored one)."""
    stored_model_version(session, "dev", "gold.m", 1)
    stored_model_version(session, "dev", "gold.m", 2)
    stored_model_version(session, "dev", "gold.m", 3, deleted=True)
    assert resolve_version(session, "dev", "gold.m", pin=None, run_id=uuid.uuid4()) == 2
    assert resolve_version(session, "dev", "gold.none", pin=None, run_id=uuid.uuid4()) is None


def test_a_pointer_resolves_as_it_stood_at_a_moment(session: Session) -> None:
    """Each row of a pointer's history answers for the moments it stood."""
    artifact = stored_model_version(session, "dev", "gold.m", 1)
    stored_model_version(session, "dev", "gold.m", 2)
    environment = session.scalars(select(Environment.id).where(Environment.name == "dev")).one()
    first, moved = datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 2, 1, tzinfo=UTC)
    for version, set_at, replaced_at in ((1, first, moved), (2, moved, None)):
        session.add(
            MlModelPointer(
                id=uuid.uuid4(),
                environment_id=environment,
                artifact_id=artifact,
                pointer="champion",
                seq=version,
                version=version,
                job_version_id=uuid.uuid4(),
                commit_sha="f" * 40,
                set_at=set_at,
                replaced_at=replaced_at,
            )
        )
    session.commit()
    assert pointer_at(session, artifact, "champion", first - timedelta(seconds=1)) is None
    assert pointer_at(session, artifact, "champion", first) == 1
    assert pointer_at(session, artifact, "champion", moved - timedelta(seconds=1)) == 1
    assert pointer_at(session, artifact, "champion", moved) == 2
    assert pointer_at(session, artifact, "challenger", moved) is None


def test_a_pinned_input_reads_that_version(session: Session) -> None:
    artifact = stored_model_version(session, "dev", "gold.m", 1)
    stored_model_version(session, "dev", "gold.m", 2)
    stored_model_version(session, "dev", "gold.m", 3, deleted=True)
    stored_model_version(session, "dev", "gold.m", 4, record=False)
    run = uuid.uuid4()
    assert resolve_version(session, "dev", "gold.m", pin=1, run_id=run) == 1
    assert resolve_version(session, "dev", "gold.m", pin=3, run_id=run) is None
    assert resolve_version(session, "dev", "gold.m", pin=9, run_id=run) is None
    assert resolve_version(session, "dev", "gold.none", pin=1, run_id=run) is None
    record = model_record(session, artifact, 1)
    assert record is not None and record.version == 1
    assert model_record(session, artifact, 4) is None
