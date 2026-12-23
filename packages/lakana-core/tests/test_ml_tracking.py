"""A model's params and metrics as rows of two tables: names, who writes them, what they hold."""

from __future__ import annotations

import base64
import dataclasses
import hashlib
import logging
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pyarrow as pa
import pytest
from botocore.exceptions import EndpointConnectionError
from core_test_helpers import (
    _minimal_schema,
    _prepared_catalog,
    artifact_document,
    deploy_assets,
    python_task_run,
)
from pyiceberg.table import StaticTable
from sqlalchemy import select
from sqlalchemy.orm import Session
from test_projects_dag import make_asset

from lakana_core.artifacts.service import ArtifactService
from lakana_core.auth import (
    Action,
    AllowAllAuthorization,
    BoundTask,
    PrincipalRef,
    RunContext,
    Securable,
    TaskScope,
)
from lakana_core.catalog.git_owned import (
    GIT_OWNED_CREATE,
    GIT_OWNED_DROP,
    refuse_declared_name,
    refuse_owned_drop,
)
from lakana_core.catalog.identity import resolve_table_id
from lakana_core.catalog.reserved_names import reserved_names_warning
from lakana_core.catalog.service import CatalogService
from lakana_core.catalog.tombstones import drop_row
from lakana_core.errors import (
    ConflictError,
    LakanaError,
    NameReservedError,
    PermissionDenied,
    StorageRefusedError,
    StorageUnavailableError,
    ValidationError,
)
from lakana_core.grants.authorization import GrantAuthorization
from lakana_core.identifiers import NAME_RESERVED, NamespacePath, TableRef
from lakana_core.ml.record import parse_model_record
from lakana_core.ml.service import MlModelService
from lakana_core.ml.tracking import (
    DROPPED_UNREADABLE,
    METRICS_SCHEMA,
    NAME_UNCHECKED,
    PARAMS_SCHEMA,
    STORAGE_SECRET_UNUSABLE,
    TRACKING_EXISTS,
    TRACKING_NOT_GRANTED,
    TRACKING_NOT_OWN,
    TRACKING_OF_PROPERTY,
    TRACKING_REFUSED,
    TRACKING_TAKEN,
    TRACKING_UNREADABLE,
    tracking_names,
)
from lakana_core.models import (
    AuditEvent,
    AuditEventType,
    Environment,
    LineageEdge,
    MlModelVersion,
    Repository,
    Secret,
    Table,
    TaskToken,
    WriteMode,
)
from lakana_core.projects.asset_model import ParsedAsset
from lakana_core.projects.dag import build_graph
from lakana_core.projects.definition import defining_ref, deployed_definitions, deployed_tracking
from lakana_core.projects.deploys import DeployService
from lakana_core.projects.issues import ProjectIssue
from lakana_core.projects.manifest import entry_tracking, manifest_tables, manifest_tracking
from lakana_core.runs.lockdown import (
    OTHER_ASSET_MESSAGE,
    SUPERSEDED_MESSAGE,
    TRACKING_MESSAGE,
    TRACKING_REASON,
    WriteOperation,
)
from lakana_core.secrets.keys import EnvKeyProvider
from lakana_core.secrets.service import SecretService
from lakana_core.secrets.uses import SecretUse
from lakana_core.storage.resolver import StorageResolver
from lakana_core.storage.unavailable import (
    TABLE_METADATA_UNREADABLE,
    TABLE_STORAGE_REFUSED,
    TABLE_STORAGE_UNREACHABLE,
)

_GOLD = NamespacePath.from_parts(["gold"])
_MODEL = TableRef("dev", _GOLD, "churn")
_PARAMS = TableRef("dev", _GOLD, "churn__params")
_METRICS = TableRef("dev", _GOLD, "churn__metrics")
_FILES = {"model.pkl": b"\x80\x04K\x01."}
_REPO = "analytics"


def test_tracking_names() -> None:
    assert tracking_names("gold.churn") == ("gold.churn__params", "gold.churn__metrics")
    assert tracking_names("gold.sales.churn") == (
        "gold.sales.churn__params",
        "gold.sales.churn__metrics",
    )


@pytest.mark.parametrize(
    ("entry", "names"),
    [
        (
            {"table": "gold.churn", "kind": "python", "output": "model"},
            ("gold.churn__params", "gold.churn__metrics"),
        ),
        ({"table": "gold.churn", "kind": "python", "output": "artifact"}, ()),
        ({"table": "gold.churn", "kind": "sql", "output": "model"}, ()),
        ({"table": 3, "kind": "python", "output": "model"}, ()),
        ("gold.churn", ()),
    ],
)
def test_entry_tracking_names_a_model_entrys_tables_only(
    entry: object, names: tuple[str, ...]
) -> None:
    assert entry_tracking(entry) == names


def test_a_manifest_produces_its_models_tracking_tables() -> None:
    manifest = {
        "assets": [
            {"table": "gold.churn", "kind": "python", "output": "model"},
            {"table": "gold.sales", "kind": "sql"},
        ]
    }
    assert manifest_tracking(manifest) == {
        "gold.churn__params": "gold.churn",
        "gold.churn__metrics": "gold.churn",
    }
    assert manifest_tables(manifest) == {
        "gold.churn",
        "gold.sales",
        "gold.churn__params",
        "gold.churn__metrics",
    }


def _model_entry() -> dict[str, object]:
    """Build the manifest entry of the model asset, as the deploy writes it.

    Returns
    -------
    dict
        The entry's fields over `deploy_assets`' defaults.
    """
    params, metrics = tracking_names(_MODEL.dotted())
    return {
        "kind": "python",
        "output": "model",
        "path": "assets/gold/churn.py",
        "tracking": {"params": params, "metrics": metrics},
    }


def _env_id(session: Session) -> uuid.UUID:
    """Read the id of `dev`.

    Parameters
    ----------
    session
        Database session.

    Returns
    -------
    uuid.UUID
        The id.
    """
    return session.scalars(select(Environment.id).where(Environment.name == "dev")).one()


def test_the_tracking_tables_are_defined_by_the_models_file(
    session: Session, tmp_path: Path
) -> None:
    _prepared_catalog(session, tmp_path, AllowAllAuthorization(), namespaces=[_GOLD])
    deploy_assets(session, "dev", _REPO, {"gold.churn": _model_entry()})
    env_id = _env_id(session)
    assert deployed_tracking(session, env_id) == {
        "gold.churn__params": "gold.churn",
        "gold.churn__metrics": "gold.churn",
    }
    definitions = deployed_definitions(session, env_id)
    assert definitions["gold.churn"].output == "artifact"
    for ref in (_PARAMS, _METRICS):
        found = defining_ref(session, env_id, ref)
        assert found is not None
        assert (found.repository, found.path, found.output) == (
            _REPO,
            "assets/gold/churn.py",
            "table",
        )
    # An asset of that name, in a repository walked first, keeps its own definition.
    deploy_assets(session, "dev", "aaa", {"gold.churn__params": {}})
    found = defining_ref(session, env_id, _PARAMS)
    assert found is not None
    assert (found.repository, found.path) == ("aaa", "assets/gold/churn__params.sql")


@dataclasses.dataclass
class _Trainer:
    """A running attempt of the asset that trains `gold.churn`."""

    actor: PrincipalRef
    task_id: uuid.UUID


def _trainer(
    session: Session, principal: PrincipalRef, *, asset: str = "gold.churn", output: str = "model"
) -> _Trainer:
    """Start an attempt of a Python asset, with its bound task token.

    Parameters
    ----------
    session
        Database session.
    principal
        The run principal.
    asset
        The asset.
    output
        Its output.

    Returns
    -------
    _Trainer
        The attempt, as its token authenticates it.
    """
    task = python_task_run(session, principal.id, asset=asset, inputs={}, extra={"output": output})
    token = TaskToken(
        id=uuid.uuid4(),
        principal_id=principal.id,
        environment="dev",
        asset_scope=[],
        key_id=secrets.token_hex(8),
        secret_hash="0" * 64,
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        task_run_id=task.id,
        claim=1,
    )
    session.add(token)
    session.commit()
    bound = BoundTask(
        task_run_id=task.id,
        claim=1,
        asset=asset,
        inputs=(),
        readable=(),
        output=output,
        tracking=tracking_names(asset) if output == "model" else (),
    )
    actor = dataclasses.replace(
        principal,
        task_scope=TaskScope(environment="dev", asset_scope=[], token_id=token.id, bound=bound),
        run_context=RunContext(task_run_id=task.id, claim=1),
    )
    return _Trainer(actor, task.id)


def _services(session: Session, tmp_path: Path) -> tuple[ArtifactService, MlModelService]:
    """Build the artifact and model services on `dev` with the namespace `gold`.

    Parameters
    ----------
    session
        Database session.
    tmp_path
        Storage directory.

    Returns
    -------
    tuple
        The two services, allowing everything.
    """
    _prepared_catalog(session, tmp_path, AllowAllAuthorization(), namespaces=[_GOLD])
    authz = AllowAllAuthorization()
    artifacts = ArtifactService(session, StorageResolver(session), authz)
    return artifacts, MlModelService(session, artifacts, authz)


def _commit(
    artifacts: ArtifactService,
    models: MlModelService,
    trainer: _Trainer,
    **fields: object,
) -> MlModelVersion:
    """Upload the model file and commit it with a record of params and metrics.

    Parameters
    ----------
    artifacts
        The artifact service.
    models
        The model service.
    trainer
        The attempt.
    **fields
        Record fields to override.

    Returns
    -------
    MlModelVersion
        The version's record.
    """
    upload = artifacts.begin_upload(trainer.actor, _MODEL, artifact_document(_FILES))
    data = _FILES["model.pkl"]
    for digest in upload.missing:
        assert digest == hashlib.sha256(data).hexdigest()
        artifacts.put_blob(trainer.actor, _MODEL, upload.upload_id, digest, [data])
    record = parse_model_record(
        {
            "format": "pickle",
            "features": [{"name": "minutes", "type": None}],
            "params": {"C": 1.0, "penalty": "l2", "max_iter": 100, "balanced": True},
            "metrics": {"auc": 0.9, "loss": 0.25},
            **fields,
        }
    )
    return models.commit_model(trainer.actor, _MODEL, upload.upload_id, record).model


def _shape(schema: pa.Schema) -> list[tuple[str, str, bool]]:
    """Describe a schema as Iceberg keeps it: without field ids, a string read as large.

    Parameters
    ----------
    schema
        The schema.

    Returns
    -------
    list of tuple
        Each field's name, type and nullability.
    """
    return [
        (field.name, str(field.type).removeprefix("large_"), field.nullable) for field in schema
    ]


def _scan(catalog: CatalogService, principal: PrincipalRef, ref: TableRef) -> pa.Table:
    """Read every row of a table.

    Parameters
    ----------
    catalog
        The catalog.
    principal
        The reader.
    ref
        The table.

    Returns
    -------
    pyarrow.Table
        Its rows, ordered by version and name.
    """
    loaded = catalog.load_table(principal, ref)
    rows = StaticTable.from_metadata(loaded.metadata_location).scan().to_arrow()
    return rows.sort_by([("version", "ascending"), ("name", "ascending")])


def _events(session: Session, kind: AuditEventType) -> list[AuditEvent]:
    """List the audit events of one type, oldest first.

    Parameters
    ----------
    session
        Database session.
    kind
        The type.

    Returns
    -------
    list of AuditEvent
        The events.
    """
    return list(
        session.scalars(
            select(AuditEvent).where(AuditEvent.event_type == kind).order_by(AuditEvent.occurred_at)
        )
    )


def _catalog(session: Session) -> CatalogService:
    """Build an allow-all catalog on the session.

    Parameters
    ----------
    session
        Database session.

    Returns
    -------
    CatalogService
        The catalog.
    """
    return CatalogService(session, StorageResolver(session), AllowAllAuthorization())


def test_a_commit_appends_params_and_metrics_rows(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    artifacts, models = _services(session, tmp_path)
    trainer = _trainer(session, principal)
    first = _commit(artifacts, models, trainer)
    second = _commit(artifacts, models, trainer, metrics={"auc": 0.95})
    assert first.params_snapshot_id and first.metrics_snapshot_id
    assert second.params_snapshot_id and second.metrics_snapshot_id
    catalog = _catalog(session)
    params = _scan(catalog, principal, _PARAMS)
    assert _shape(params.schema) == _shape(PARAMS_SCHEMA)
    assert [
        (r["version"], r["name"], r["value"], r["number"])
        for r in params.to_pylist()
        if r["version"] == 1
    ] == [
        (1, "C", "1.0", 1.0),
        (1, "balanced", "true", None),
        (1, "max_iter", "100", 100.0),
        (1, "penalty", "l2", None),
    ]
    metrics = _scan(catalog, principal, _METRICS)
    assert _shape(metrics.schema) == _shape(METRICS_SCHEMA)
    assert [(r["version"], r["name"], r["value"]) for r in metrics.to_pylist()] == [
        (1, "auc", 0.9),
        (1, "loss", 0.25),
        (2, "auc", 0.95),
    ]
    row = metrics.to_pylist()[0]
    stored = session.get(MlModelVersion, first.id)
    assert stored is not None
    assert row["commit_sha"] == "a" * 40
    assert row["recorded_at"] == stored.created_at
    assert row["run_id"] is not None
    # Lineage: each table has one edge per version, from the model at that version.
    edges = sorted(
        (e.target_name, e.source_name, e.source_snapshot_id)
        for e in session.scalars(select(LineageEdge).where(LineageEdge.source_name == "gold.churn"))
    )
    assert edges == [
        ("gold.churn__metrics", "gold.churn", 1),
        ("gold.churn__metrics", "gold.churn", 2),
        ("gold.churn__params", "gold.churn", 1),
        ("gold.churn__params", "gold.churn", 2),
    ]
    writes = [e.detail for e in _events(session, AuditEventType.TABLE_WRITE)]
    assert [(w["target"], w["mode"], w["rows"]) for w in writes] == [
        ("gold.churn__params", "create", 4),
        ("gold.churn__metrics", "create", 2),
        ("gold.churn__params", "append", 4),
        ("gold.churn__metrics", "append", 1),
    ]
    assert {e.principal_id for e in _events(session, AuditEventType.TABLE_WRITE)} == {principal.id}
    # Each write names the model commit and the attempt that made it.
    assert {(w["reason"], w["task_run_id"]) for w in writes} == {
        ("model_tracking", str(trainer.task_id))
    }
    assert models.get_version(principal, _MODEL, 1).tracked


def test_a_version_without_params_records_that_nothing_was_added(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    artifacts, models = _services(session, tmp_path)
    trainer = _trainer(session, principal)
    first = _commit(artifacts, models, trainer, params={}, metrics={})
    assert (first.params_snapshot_id, first.metrics_snapshot_id) == (0, 0)
    # The tables exist all the same, empty, so SQL over them works from the first version on.
    catalog = _catalog(session)
    assert _scan(catalog, principal, _PARAMS).num_rows == 0
    second = _commit(artifacts, models, trainer, params={}, metrics={"auc": 0.5})
    assert second.params_snapshot_id == 0
    assert second.metrics_snapshot_id
    assert _scan(catalog, principal, _METRICS).num_rows == 1


def test_the_model_commit_creates_its_reserved_names_and_start_up_names_none_of_them(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    """``churn__params`` is refused to a person (#963), and the model commit still creates it."""
    artifacts, models = _services(session, tmp_path)
    with pytest.raises(NameReservedError):
        _catalog(session).create_table(principal, _PARAMS, schema=_minimal_schema())
    _commit(artifacts, models, _trainer(session, principal))

    assert _scan(_catalog(session), principal, _PARAMS).num_rows == 4
    assert reserved_names_warning(session) is None


def test_a_repeated_commit_writes_missing_tracking_rows(
    session: Session, tmp_path: Path, principal: PrincipalRef, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts, models = _services(session, tmp_path)
    trainer = _trainer(session, principal)
    upload = artifacts.begin_upload(trainer.actor, _MODEL, artifact_document(_FILES))
    data = _FILES["model.pkl"]
    for digest in upload.missing:
        artifacts.put_blob(trainer.actor, _MODEL, upload.upload_id, digest, [data])
    record = parse_model_record({"format": "pickle", "params": {"C": 1}, "metrics": {"auc": 0.8}})
    real = CatalogService.write_batches
    calls: list[str] = []

    def failing_metrics(
        self: CatalogService,
        p: PrincipalRef,
        ref: TableRef,
        **kw: Any,  # ruff: ignore[any-type]
    ) -> object:
        calls.append(ref.name)
        if ref.name == "churn__metrics" and calls.count(ref.name) == 1:
            raise StorageUnavailableError("the store is down")
        return real(self, p, ref, **kw)

    monkeypatch.setattr(CatalogService, "write_batches", failing_metrics)
    first = models.commit_model(trainer.actor, _MODEL, upload.upload_id, record)
    # The version is stored; its params went in, its metrics did not.
    assert first.version.version == 1
    assert first.model.params_snapshot_id
    assert first.model.metrics_snapshot_id is None
    assert not models.get_version(principal, _MODEL, 1).tracked
    again = models.commit_model(trainer.actor, _MODEL, upload.upload_id, record)
    assert again.version.version == 1
    assert again.model.metrics_snapshot_id
    assert again.model.params_snapshot_id == first.model.params_snapshot_id
    assert calls == ["churn__params", "churn__metrics", "churn__metrics"]
    # A write that landed but was not recorded (the server stopped in between) is found by its
    # lineage edge, not appended again.
    stored = session.get(MlModelVersion, first.model.id)
    assert stored is not None
    snapshot = stored.metrics_snapshot_id
    stored.metrics_snapshot_id = None
    session.commit()
    third = models.commit_model(trainer.actor, _MODEL, upload.upload_id, record)
    assert third.model.metrics_snapshot_id == snapshot
    assert len(calls) == 3
    # The same for the params alone, the metrics' record standing.
    stored = session.get(MlModelVersion, first.model.id)
    assert stored is not None
    stored.params_snapshot_id = None
    session.commit()
    fourth = models.commit_model(trainer.actor, _MODEL, upload.upload_id, record)
    assert fourth.model.params_snapshot_id == first.model.params_snapshot_id
    # A tracked version's repeat writes nothing at all.
    models.commit_model(trainer.actor, _MODEL, upload.upload_id, record)
    assert len(calls) == 3
    catalog = _catalog(session)
    assert _scan(catalog, principal, _METRICS).num_rows == 1
    assert _scan(catalog, principal, _PARAMS).num_rows == 1


def test_a_lost_race_reads_the_table_again(
    session: Session, tmp_path: Path, principal: PrincipalRef, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another version's write committed first: the append is tried again.

    On the third loss the version stays untracked.
    """
    artifacts, models = _services(session, tmp_path)
    trainer = _trainer(session, principal)
    real = CatalogService.write_batches
    losses = {"churn__params": 2, "churn__metrics": 3}

    def racing(
        self: CatalogService,
        p: PrincipalRef,
        ref: TableRef,
        **kw: Any,  # ruff: ignore[any-type]
    ) -> object:
        if losses.get(ref.name, 0) > 0:
            losses[ref.name] -= 1
            raise ConflictError("another writer committed first")
        return real(self, p, ref, **kw)

    monkeypatch.setattr(CatalogService, "write_batches", racing)
    record = _commit(artifacts, models, trainer)
    assert record.params_snapshot_id
    assert record.metrics_snapshot_id is None


def test_a_deleted_version_keeps_its_rows(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    """[D6] Deleting a version removes its files; its record and its rows stay."""
    artifacts, models = _services(session, tmp_path)
    trainer = _trainer(session, principal)
    first = _commit(artifacts, models, trainer)
    _commit(artifacts, models, trainer, metrics={"auc": 0.95})
    artifacts.delete_version(principal, _MODEL, 1)
    stored = session.get(MlModelVersion, first.id)
    assert stored is not None
    assert stored.params_snapshot_id == first.params_snapshot_id
    assert stored.metrics_snapshot_id == first.metrics_snapshot_id
    view = models.list_versions(principal, _MODEL).items[-1]
    assert (view.version.version, view.version.deleted_at is not None, view.tracked) == (
        1,
        True,
        True,
    )
    metrics = _scan(_catalog(session), principal, _METRICS)
    assert sorted({r["version"] for r in metrics.to_pylist()}) == [1, 2]


def _deployed(session: Session, tmp_path: Path, principal: PrincipalRef) -> CatalogService:
    """Deploy the model, store one version with its rows, and return an allow-all catalog.

    Parameters
    ----------
    session
        Database session.
    tmp_path
        Storage directory.
    principal
        The run principal, and the person who then tries to write.

    Returns
    -------
    CatalogService
        The catalog.
    """
    artifacts, models = _services(session, tmp_path)
    deploy_assets(session, "dev", _REPO, {"gold.churn": _model_entry()})
    _commit(artifacts, models, _trainer(session, principal))
    return _catalog(session)


def _refusal(session: Session) -> dict[str, object]:
    """Read the detail of the newest `PROTECTED_WRITE_DENIED`.

    Parameters
    ----------
    session
        Database session.

    Returns
    -------
    dict
        Its detail.
    """
    return _events(session, AuditEventType.PROTECTED_WRITE_DENIED)[-1].detail


_TEXT = TRACKING_MESSAGE.format(name="gold.churn__metrics", what="metrics", model="gold.churn")


def test_a_person_cannot_write_a_tracking_table(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    catalog = _deployed(session, tmp_path, principal)
    rows = pa.RecordBatch.from_pylist([], schema=METRICS_SCHEMA)
    for mode in (WriteMode.APPEND, WriteMode.REPLACE):
        with pytest.raises(PermissionDenied) as caught:
            catalog.write_batches(
                principal, _METRICS, mode=mode, schema=METRICS_SCHEMA, batches=[rows]
            )
        assert str(caught.value) == _TEXT
    assert _refusal(session) == {
        "operation": "write",
        "target": "gold.churn__metrics",
        "in_run": False,
        "protected": False,
        "reason": TRACKING_REASON,
    }
    with pytest.raises(PermissionDenied) as caught:
        catalog.drop_table(principal, _PARAMS)
    assert str(caught.value) == TRACKING_MESSAGE.format(
        name="gold.churn__params", what="params", model="gold.churn"
    )
    # Not even a break-glass write in a protected environment.
    catalog.set_environment_protection(principal, "dev", protected=True)
    breaking = dataclasses.replace(principal, break_glass_reason="fix the metrics by hand")
    with pytest.raises(PermissionDenied) as caught:
        catalog.write_batches(
            breaking, _METRICS, mode=WriteMode.APPEND, schema=METRICS_SCHEMA, batches=[rows]
        )
    assert str(caught.value) == _TEXT
    assert _events(session, AuditEventType.BREAK_GLASS_WRITE) == []
    assert _scan(catalog, principal, _METRICS).num_rows == 2


def test_another_task_cannot_write_a_tracking_table(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    catalog = _deployed(session, tmp_path, principal)
    other = _trainer(session, principal, asset="gold.other", output="table")
    rows = pa.RecordBatch.from_pylist([], schema=METRICS_SCHEMA)
    with pytest.raises(PermissionDenied) as caught:
        catalog.write_batches(
            other.actor, _METRICS, mode=WriteMode.APPEND, schema=METRICS_SCHEMA, batches=[rows]
        )
    assert str(caught.value) == _TEXT
    assert _refusal(session)["in_run"] is True
    # Nor through the model commit's own operation: that is the model's task's alone.
    with pytest.raises(PermissionDenied) as caught:
        catalog.write_batches(
            other.actor,
            _METRICS,
            mode=WriteMode.APPEND,
            schema=METRICS_SCHEMA,
            batches=[rows],
            guard_as=WriteOperation.MODEL_TRACKING,
        )
    assert str(caught.value) == OTHER_ASSET_MESSAGE.format(
        asset="gold.other", target="gold.churn__metrics", operation="model tracking"
    )
    another_model = _trainer(session, principal, asset="gold.other_model")
    with pytest.raises(PermissionDenied):
        catalog.write_batches(
            another_model.actor,
            _METRICS,
            mode=WriteMode.APPEND,
            schema=METRICS_SCHEMA,
            batches=[rows],
            guard_as=WriteOperation.MODEL_TRACKING,
        )


def test_the_model_task_itself_writes_them_only_through_the_commit(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    catalog = _deployed(session, tmp_path, principal)
    trainer = _trainer(session, principal)
    rows = pa.RecordBatch.from_pylist([], schema=METRICS_SCHEMA)
    with pytest.raises(PermissionDenied) as caught:
        catalog.write_batches(
            trainer.actor, _METRICS, mode=WriteMode.APPEND, schema=METRICS_SCHEMA, batches=[rows]
        )
    assert str(caught.value) == _TEXT
    # The commit's operation, without a task's run context, is refused too.
    with pytest.raises(PermissionDenied) as caught:
        catalog.write_batches(
            principal,
            _METRICS,
            mode=WriteMode.APPEND,
            schema=METRICS_SCHEMA,
            batches=[rows],
            guard_as=WriteOperation.MODEL_TRACKING,
        )
    assert str(caught.value) == SUPERSEDED_MESSAGE
    assert _refusal(session)["reason"] == TRACKING_REASON


def test_a_tracking_table_the_deployment_no_longer_declares_is_an_ordinary_table(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    catalog = _deployed(session, tmp_path, principal)
    deploy_assets(session, "dev", _REPO, {})
    catalog.drop_table(principal, _PARAMS)


def test_a_person_may_not_take_a_dropped_tracking_tables_name(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    """Its tombstone held a name that was Lakana's, not a person's from before #963."""
    catalog = _deployed(session, tmp_path, principal)
    deploy_assets(session, "dev", _REPO, {})
    catalog.drop_table(principal, _PARAMS)

    with pytest.raises(NameReservedError, match="`churn__params` ends in two underscores"):
        catalog.create_table(principal, _PARAMS, schema=_minimal_schema())


def test_a_deploy_may_not_take_a_dropped_tracking_tables_name(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    """Its tombstone does not make the name an old one for a deploy either (#1016).

    Deployed, the name would be declared, and a run may create a declared reserved name.
    """
    catalog = _deployed(session, tmp_path, principal)
    deploy_assets(session, "dev", _REPO, {})
    catalog.drop_table(principal, _PARAMS)
    session.commit()
    asset = make_asset("gold.churn__params", ("gold.churn__metrics",))
    repo = session.scalars(select(Repository).where(Repository.name == _REPO)).one()

    issues = DeployService(session, AllowAllAuthorization()).validate_against_environment(
        principal, "dev", repo.id, [asset], build_graph([asset])
    )

    assert [(i.path, i.message) for i in issues] == [
        (
            asset.path,
            NAME_RESERVED.format(
                what="Table name", name="churn__params", suggestion="churn_params"
            ),
        )
    ]


def _validated(session: Session, principal: PrincipalRef, asset: ParsedAsset) -> list[str]:
    """Validate a project of one asset against `dev` as an allow-all deployer.

    Parameters
    ----------
    session
        Database session.
    principal
        The deployer.
    asset
        The project's asset.

    Returns
    -------
    list of str
        The messages.
    """
    repo = session.scalars(select(Repository).where(Repository.name == _REPO)).one()
    issues = DeployService(session, AllowAllAuthorization()).validate_against_environment(
        principal, "dev", repo.id, [asset], build_graph([asset])
    )
    return [i.message for i in issues]


def test_a_model_redeployed_after_its_params_were_dropped_takes_its_name_back(
    session: Session, tmp_path: Path, principal: PrincipalRef, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The tombstone of a model's own table does not hold the name back from that model.

    Its tracking names are Lakana's own, so the deploy does not read the tombstone's metadata.
    """
    catalog = _deployed(session, tmp_path, principal)
    deploy_assets(session, "dev", _REPO, {})
    catalog.drop_table(principal, _PARAMS)
    session.commit()
    model = dataclasses.replace(
        make_asset("gold.churn", ()),
        path="assets/gold/churn.py",
        sql="",
        kind="python",
        output="model",
    )

    def unread(*_args: object) -> bool:
        pytest.fail("a model's own tracking name read its tombstone's metadata")

    monkeypatch.setattr(CatalogService, "_dropped_tracking_table", unread)
    assert _validated(session, principal, model) == []


def test_an_asset_that_took_over_a_tracking_table_redeploys_after_a_rebuild_drops_it(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    """The name is the deployed asset's, so the model's mark on its tombstone does not count."""
    _deployed(session, tmp_path, principal)
    deploy_assets(session, "dev", _REPO, {"gold.churn__params": {}})
    asset = make_asset("gold.churn__params", ("gold.churn__metrics",))
    assert _validated(session, principal, asset) == []
    row = session.scalars(select(Table).where(Table.name == "churn__params")).one()
    now = datetime.now(UTC)
    drop_row(
        session,
        principal,
        _PARAMS,
        row,
        now=now,
        purge_after=now + timedelta(days=7),
        reason="rebuild",
    )
    session.commit()

    assert _validated(session, principal, asset) == []


def test_a_drop_of_a_tracking_table_is_refused_as_git_owned(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    _deployed(session, tmp_path, principal)
    with pytest.raises(Exception) as caught:
        refuse_owned_drop(
            session, AllowAllAuthorization(), principal, _PARAMS, _env_id(session), "ICEBERG"
        )
    assert str(caught.value) == GIT_OWNED_DROP.format(
        name="gold.churn__params",
        repository=_REPO,
        path="assets/gold/churn.py",
        environment="dev",
    )


@pytest.mark.parametrize(
    ("bound_tracking", "target", "allowed"),
    [
        (("gold.churn__params", "gold.churn__metrics"), "churn__params", True),
        (("gold.churn__params", "gold.churn__metrics"), "churn__metrics", True),
        (("gold.churn__params", "gold.churn__metrics"), "other__params", False),
        ((), "churn__params", False),
    ],
)
def test_a_model_tasks_token_may_create_and_write_its_tracking_tables(
    principal: PrincipalRef, bound_tracking: tuple[str, ...], target: str, allowed: bool
) -> None:
    bound = BoundTask(
        task_run_id=uuid.uuid4(),
        claim=1,
        asset="gold.churn",
        inputs=(),
        readable=(),
        output="model",
        tracking=bound_tracking,
    )
    securable = Securable.table_scope("dev", _GOLD, target)
    for action in (Action.CREATE_TABLE, Action.WRITE_TABLE):
        if allowed:
            GrantAuthorization._check_bound_scope(principal, bound, action, securable)
        else:
            with pytest.raises(PermissionDenied):
                GrantAuthorization._check_bound_scope(principal, bound, action, securable)
    with pytest.raises(PermissionDenied):
        GrantAuthorization._check_bound_scope(principal, bound, Action.DROP_TABLE, securable)


def _fits(session: Session, principal: PrincipalRef, name: str) -> bool:
    """Ask the deploy whether the model may take one of its tracking names now.

    Parameters
    ----------
    session
        Database session.
    principal
        The deployer.
    name
        The dotted tracking table.

    Returns
    -------
    bool
        `DeployService._tracking_fits`.
    """
    return DeployService(session, AllowAllAuthorization())._tracking_fits("dev", "gold.churn", name)


@pytest.mark.parametrize(
    ("fields", "empty"),
    [({"params": {}}, "gold.churn__params"), ({"metrics": {}}, "gold.churn__metrics")],
    ids=["no-params", "no-metrics"],
)
def test_a_model_deploys_again_after_a_version_with_nothing_to_add(
    session: Session,
    tmp_path: Path,
    principal: PrincipalRef,
    fields: dict[str, object],
    empty: str,
) -> None:
    """A table created empty by a version with nothing to add is still the model's own.

    The next deploy of the same project passes.
    """
    artifacts, models = _services(session, tmp_path)
    deploy_assets(session, "dev", _REPO, {"gold.churn": _model_entry()})
    record = _commit(artifacts, models, _trainer(session, principal), **fields)
    assert record.params_table_id is not None and record.metrics_table_id is not None
    assert _scan(_catalog(session), principal, TableRef.from_dotted("dev", empty)).num_rows == 0
    assert _fits(session, principal, "gold.churn__params")
    assert _fits(session, principal, "gold.churn__metrics")
    service = DeployService(session, AllowAllAuthorization())
    model = dataclasses.replace(
        make_asset("gold.churn", (), columns=None),
        path="assets/gold/churn.py",
        sql="",
        kind="python",
        output="model",
    )
    repo = session.scalars(select(Repository).where(Repository.name == _REPO)).one()
    assert (
        service.validate_against_environment(
            principal, "dev", repo.id, [model], build_graph([model])
        )
        == []
    )


def test_two_writes_of_one_version_at_once_append_once(
    session: Session, tmp_path: Path, principal: PrincipalRef, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two writes of one version's rows at the same time append them once.

    A writer of the same rows that commits after the pin was read makes the append fail its
    pin; the next try finds that writer's edge and appends nothing.
    """
    import lakana_core.ml.tracking as tracking

    artifacts, models = _services(session, tmp_path)
    trainer = _trainer(session, principal)
    _commit(artifacts, models, trainer, metrics={"auc": 0.5})
    real = tracking._written_at
    raced: list[bool] = []
    # The race is on the table being written: without the pin, the metrics would be twice.
    metrics_id = resolve_table_id(session, "dev", _GOLD.joined(), _METRICS.name)
    assert metrics_id is not None

    def racing(session_: Session, version: Any, table_id: Any) -> int | None:  # ruff: ignore[any-type]
        found = real(session_, version, table_id)
        if found is None and table_id == metrics_id and not raced and version.version == 2:
            raced.append(True)
            # The other request's write of the same rows lands now, after this one's pin.
            other = tracking._write_once(
                session_,
                _catalog(session_),
                trainer.actor,
                _METRICS,
                METRICS_SCHEMA,
                version,
                [("auc", 0.6, None)],
            )
            assert other[0]
        return found

    monkeypatch.setattr(tracking, "_written_at", racing)
    second = _commit(artifacts, models, trainer, metrics={"auc": 0.6})
    assert raced
    assert second.metrics_snapshot_id
    rows = _scan(_catalog(session), principal, _METRICS).to_pylist()
    assert [(r["version"], r["value"]) for r in rows] == [(1, 0.5), (2, 0.6)]


def test_a_version_stored_before_the_tables_is_neither_tracked_nor_pending(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    """A version from before migration 0099 answers `tracked: null` and is never written."""
    artifacts, models = _services(session, tmp_path)
    trainer = _trainer(session, principal)
    record = _commit(artifacts, models, trainer)
    stored = session.get(MlModelVersion, record.id)
    assert stored is not None
    stored.tracking_due = False
    stored.params_snapshot_id = stored.metrics_snapshot_id = None
    session.commit()
    assert models.get_version(principal, _MODEL, 1).tracked is None
    assert models.list_versions(principal, _MODEL).items[0].tracked is None


@pytest.mark.parametrize(
    ("error", "level"),
    [
        (RuntimeError("something Lakana does not expect"), logging.ERROR),
        (StorageUnavailableError("the store is down"), logging.WARNING),
    ],
    ids=["unexpected", "expected"],
)
def test_a_failed_write_after_the_version_leaves_it_untracked(
    session: Session,
    tmp_path: Path,
    principal: PrincipalRef,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    error: Exception,
    level: int,
) -> None:
    """Not a 500: the version is stored and answers untracked.

    An error Lakana does not expect is an ERROR with its traceback, so an operator's alert sees
    it; one that another commit may not meet is a WARNING.
    """

    def broken(*args: object, **kwargs: object) -> object:
        raise error

    artifacts, models = _services(session, tmp_path)
    monkeypatch.setattr(CatalogService, "write_batches", broken)
    record = _commit(artifacts, models, _trainer(session, principal))
    assert record.params_snapshot_id is None
    assert models.get_version(principal, _MODEL, 1).tracked is False
    (logged,) = [r for r in caplog.records if "could not be written" in r.getMessage()]
    assert logged.levelno == level
    assert bool(logged.exc_info) is (level == logging.ERROR)


def test_renames_and_commits_cannot_reach_a_tracking_table(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    """The Iceberg REST paths: a rename away from the name, and a commit."""
    catalog = _deployed(session, tmp_path, principal)
    text = TRACKING_MESSAGE.format(name="gold.churn__params", what="params", model="gold.churn")
    with pytest.raises(PermissionDenied) as caught:
        catalog.rename_table(principal, _PARAMS, TableRef("dev", _GOLD, "elsewhere"))
    assert str(caught.value) == text
    with pytest.raises(PermissionDenied) as caught:
        catalog.commit_table(principal, _PARAMS, requirements=[], updates=[])
    assert str(caught.value) == text
    assert _scan(catalog, principal, _METRICS).num_rows == 2


def test_a_rename_onto_a_tracking_name_is_refused(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    """Before the model's first version too: the name is Lakana's (#963) and declared."""
    other = TableRef("dev", _GOLD, "other")
    catalog = _prepared_catalog(
        session, tmp_path, AllowAllAuthorization(), namespaces=[_GOLD], tables=[other]
    )
    deploy_assets(session, "dev", _REPO, {"gold.churn": _model_entry()})
    with pytest.raises(NameReservedError, match="`churn__metrics` ends in two underscores"):
        catalog.rename_table(principal, other, _METRICS)
    with pytest.raises(ConflictError) as caught:
        refuse_declared_name(
            session, AllowAllAuthorization(), principal, _METRICS, _env_id(session)
        )
    assert str(caught.value) == GIT_OWNED_CREATE.format(
        name="gold.churn__metrics", repository=_REPO, path="assets/gold/churn.py"
    )
    assert catalog.load_table(principal, other)


def test_only_a_managed_table_has_a_pin(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    """The model's artifact has no snapshot to pin; its table has one, and the model's mark."""
    catalog = _deployed(session, tmp_path, principal)
    assert catalog._tracking_state(_MODEL) is None
    state = catalog._tracking_state(_METRICS)
    assert state is not None
    assert state[0].snapshot_id is not None
    stored = session.scalars(select(MlModelVersion)).first()
    assert stored is not None
    assert state[1][TRACKING_OF_PROPERTY] == str(stored.artifact_id)


def _validate(session: Session, principal: PrincipalRef, authz: Any = None) -> list[str]:  # ruff: ignore[any-type]
    """Validate the project of the model alone against `dev`.

    Parameters
    ----------
    session
        Database session.
    principal
        The deployer.
    authz
        The deployer's authorization; allow-all when `None`.

    Returns
    -------
    list of str
        The messages.
    """
    service = DeployService(session, authz or AllowAllAuthorization())
    model = dataclasses.replace(
        make_asset("gold.churn", (), columns=None),
        path="assets/gold/churn.py",
        sql="",
        kind="python",
        output="model",
    )
    repo = session.scalars(select(Repository).where(Repository.name == _REPO)).first()
    repo_id = repo.id if repo is not None else uuid.uuid4()
    graph = build_graph([model])
    return [
        i.message
        for i in service.validate_against_environment(principal, "dev", repo_id, [model], graph)
    ]


class _NoReadOf(AllowAllAuthorization):
    """Permits everything but reading one table."""

    def __init__(self, table: str) -> None:
        self.table = table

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
            `False` for `READ_TABLE` on the one table.
        """
        return not (action is Action.READ_TABLE and securable.table == self.table)


def test_a_table_someone_else_made_under_the_name_never_becomes_the_models(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    """The deploy refuses it, readable or not, and the tracking write never takes it."""
    artifacts, models = _services(session, tmp_path)
    _prepared_catalog(session, tmp_path, AllowAllAuthorization(), tables=[_PARAMS])
    deploy_assets(session, "dev", _REPO, {"gold.churn": _model_entry()})
    taken = TRACKING_EXISTS.format(
        name="gold.churn__params",
        environment="dev",
        kind="a table",
        what="params",
        model="gold.churn",
    )
    assert _validate(session, principal) == [taken]
    assert _validate(session, principal, _NoReadOf("churn__params")) == [
        TRACKING_TAKEN.format(
            name="gold.churn__params", environment="dev", what="params", model="gold.churn"
        )
    ]
    # Deployed all the same (as the check above would refuse): the commit is refused before a
    # version is stored, with or without params, and records nothing of the foreign table.
    not_own = TRACKING_NOT_OWN.format(name="gold.churn__params", model="gold.churn")
    for params in ({}, {"C": 1.0}):
        with pytest.raises(ValidationError) as caught:
            _commit(artifacts, models, _trainer(session, principal), params=params)
        assert (str(caught.value), caught.value.code) == (not_own, "model_tracking_not_own")
    assert _versions(session) == []
    assert _validate(session, principal) == [taken]
    loaded = _catalog(session).load_table(principal, _PARAMS)
    assert StaticTable.from_metadata(loaded.metadata_location).scan().to_arrow().num_rows == 0


def test_the_tracking_write_refuses_a_foreign_table_in_words(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    import lakana_core.ml.tracking as tracking

    _services(session, tmp_path)
    _prepared_catalog(session, tmp_path, AllowAllAuthorization(), tables=[_PARAMS])
    version = tracking._Version("gold.churn", uuid.uuid4(), 1, None, None, datetime.now(UTC))
    with pytest.raises(ValidationError) as caught:
        tracking._write_once(
            session, _catalog(session), principal, _PARAMS, PARAMS_SCHEMA, version, []
        )
    assert str(caught.value) == TRACKING_NOT_OWN.format(
        name="gold.churn__params", model="gold.churn"
    )


def test_a_marked_table_is_the_models_even_when_no_version_records_it(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    """A crash between the create and its record: the mark alone makes the table the model's."""
    artifacts, models = _services(session, tmp_path)
    deploy_assets(session, "dev", _REPO, {"gold.churn": _model_entry()})
    first = _commit(artifacts, models, _trainer(session, principal), params={})
    stored = session.get(MlModelVersion, first.id)
    assert stored is not None
    stored.params_table_id = None
    stored.params_snapshot_id = None
    session.commit()
    assert _validate(session, principal) == []
    second = _commit(artifacts, models, _trainer(session, principal))
    assert second.params_table_id is not None


def test_an_unmarked_table_a_version_records_is_the_models(
    session: Session, tmp_path: Path, principal: PrincipalRef, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The record alone makes a table the model's: the next version is appended to it."""
    import lakana_core.ml.tracking as tracking

    artifacts, models = _services(session, tmp_path)
    with monkeypatch.context() as unmarked:
        unmarked.setattr(tracking, "TRACKING_OF_PROPERTY", "note")
        _commit(artifacts, models, _trainer(session, principal))
    catalog = _catalog(session)
    state = catalog._tracking_state(_METRICS)
    assert state is not None and TRACKING_OF_PROPERTY not in state[1]
    second = _commit(artifacts, models, _trainer(session, principal))
    assert second.metrics_snapshot_id
    versions = {row["version"] for row in _scan(catalog, principal, _METRICS).to_pylist()}
    assert versions == {1, 2}


def _unreadable(monkeypatch: pytest.MonkeyPatch, error: Exception) -> None:
    """Make every read of a table's metadata file fail.

    Parameters
    ----------
    monkeypatch
        Pytest's monkeypatch.
    error
        What the read raises.
    """

    def failing(*args: object) -> None:
        raise error

    monkeypatch.setattr("lakana_core.catalog.service.read_metadata", failing)


def test_a_model_with_a_version_deploys_while_storage_is_down(
    session: Session, tmp_path: Path, principal: PrincipalRef, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The record says whose the tables are, so the deploy reads nothing from storage."""
    _deployed(session, tmp_path, principal)
    _unreadable(monkeypatch, ConnectionRefusedError("10.0.0.7:8333"))
    assert _validate(session, principal) == []


_S3_DENIED = OSError(
    "When reading information for key 'dev/managed/x.metadata.json' in bucket 'lake': AWS Error "
    "ACCESS_DENIED during HeadObject operation: No response body."
)
"""What pyarrow's S3 client raises when the storage answers 403."""

_S3_ENDPOINT = EndpointConnectionError(endpoint_url="http://10.0.0.7:8333")


def _unrecorded(session: Session, tmp_path: Path, principal: PrincipalRef) -> list[Path]:
    """Deploy the model with a version that records neither of its tables.

    Parameters
    ----------
    session
        Database session.
    tmp_path
        Storage directory.
    principal
        The run principal.

    Returns
    -------
    list of Path
        The metadata files of the tables of params and metrics.
    """
    _deployed(session, tmp_path, principal)
    stored = session.scalars(select(MlModelVersion)).one()
    stored.params_table_id = stored.metrics_table_id = None
    session.commit()
    return [_metadata_file(session, name) for name in ("churn__params", "churn__metrics")]


def _metadata_file(session: Session, name: str) -> Path:
    """Find the current metadata file of a table.

    Parameters
    ----------
    session
        Database session.
    name
        The table's name.

    Returns
    -------
    Path
        The file.
    """
    row = session.scalars(select(Table).where(Table.name == name)).one()
    assert row.metadata_location is not None
    return Path(row.metadata_location.removeprefix("file://"))


def _issues(
    session: Session,
    principal: PrincipalRef,
    asset: ParsedAsset,
    unreadable: str | None = None,
    key_provider: EnvKeyProvider | None = None,
) -> list[ProjectIssue]:
    """Validate a project of one asset against `dev`.

    Parameters
    ----------
    session
        Database session.
    principal
        The deployer.
    asset
        The asset.
    unreadable
        The table the deployer may not read, if any.
    key_provider
        The secrets master key, if any.

    Returns
    -------
    list of ProjectIssue
        The issues.
    """
    authz = AllowAllAuthorization() if unreadable is None else _NoReadOf(unreadable)
    repo = session.scalars(select(Repository).where(Repository.name == _REPO)).one()
    return DeployService(session, authz, key_provider=key_provider).validate_against_environment(
        principal, "dev", repo.id, [asset], build_graph([asset])
    )


_CHURN = dataclasses.replace(
    make_asset("gold.churn", (), columns=None),
    path="assets/gold/churn.py",
    sql="",
    kind="python",
    output="model",
)
_TAKEN = TRACKING_TAKEN.format(
    name="gold.churn__params", environment="dev", what="params", model="gold.churn"
)
_UNCHECKED = NAME_UNCHECKED.format(name="gold.churn__params", environment="dev")


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (ConnectionRefusedError("10.0.0.7:8333"), TABLE_STORAGE_UNREACHABLE),
        (_S3_ENDPOINT, TABLE_STORAGE_UNREACHABLE),
        (PermissionError("s3://lake/dev"), TABLE_STORAGE_REFUSED),
        (_S3_DENIED, TABLE_STORAGE_REFUSED),
    ],
    ids=["down", "s3-down", "refused", "s3-refused"],
)
def test_a_deploy_that_cannot_read_the_storage_says_why_to_those_who_may_read_the_table(
    session: Session,
    tmp_path: Path,
    principal: PrincipalRef,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    message: str,
) -> None:
    """Anyone else learns neither the reason nor what holds the name; the storage is asked once."""
    _unrecorded(session, tmp_path, principal)
    reads: list[object] = []

    def failing(*args: object) -> None:
        reads.append(args)
        raise error

    monkeypatch.setattr("lakana_core.catalog.service.read_metadata", failing)
    told = _issues(session, principal, _CHURN)
    assert [i.message for i in told] == [message.format(environment="dev")] * 2
    assert len(reads) == 1
    assert (told[0].targets, told[0].withheld) == (("gold.churn__params",), _UNCHECKED)
    hidden = _issues(session, principal, _CHURN, "churn__params")[0]
    assert (hidden.message, hidden.targets) == (_UNCHECKED, ())


_BROKEN = pytest.mark.parametrize(
    "content", [b"{}", b"not json", b"", None], ids=["no-fields", "not-json", "empty", "missing"]
)


def _break(file: Path, content: bytes | None) -> None:
    """Overwrite or remove a metadata file.

    Parameters
    ----------
    file
        The file.
    content
        Its new content; `None` removes it.
    """
    if content is None:
        file.unlink()
    else:
        file.write_bytes(content)


@_BROKEN
def test_a_deploy_over_broken_metadata_names_no_path_and_tells_only_readers(
    session: Session,
    tmp_path: Path,
    principal: PrincipalRef,
    caplog: pytest.LogCaptureFixture,
    content: bytes | None,
) -> None:
    """The table's reader is told that its files are broken; anyone else, that it is taken."""
    params, _ = _unrecorded(session, tmp_path, principal)
    _break(params, content)
    (told,) = _issues(session, principal, _CHURN)
    assert told.message == TRACKING_UNREADABLE.format(
        name="gold.churn__params", environment="dev", model="gold.churn"
    )
    assert (told.targets, told.withheld) == (("gold.churn__params",), _TAKEN)
    (hidden,) = _issues(session, principal, _CHURN, "churn__params")
    assert (hidden.message, hidden.targets) == (_TAKEN, ())
    assert str(tmp_path) not in caplog.text
    assert params.name not in caplog.text


@_BROKEN
def test_a_dropped_tracking_table_with_broken_metadata_keeps_its_name(
    session: Session,
    tmp_path: Path,
    principal: PrincipalRef,
    caplog: pytest.LogCaptureFixture,
    content: bytes | None,
) -> None:
    """Nobody can tell that the name was not a model's, so neither a deploy nor a person has it."""
    catalog = _deployed(session, tmp_path, principal)
    file = _metadata_file(session, "churn__params")
    deploy_assets(session, "dev", _REPO, {})
    catalog.drop_table(principal, _PARAMS)
    session.commit()
    _break(file, content)
    asset = make_asset("gold.churn__params", ("gold.churn__metrics",))
    reserved = NAME_RESERVED.format(
        what="Table name", name="churn__params", suggestion="churn_params"
    )
    (told,) = _issues(session, principal, asset)
    assert told.message == DROPPED_UNREADABLE.format(name="gold.churn__params", environment="dev")
    assert (told.targets, told.withheld) == (("gold.churn__params",), reserved)
    assert reserved in [i.message for i in _issues(session, principal, asset, "churn__params")]
    with pytest.raises(LakanaError) as caught:
        catalog.create_table(principal, _PARAMS, schema=_minimal_schema())
    assert str(caught.value) == TABLE_METADATA_UNREADABLE.format(
        table="gold.churn__params", environment="dev"
    )
    assert str(tmp_path) not in caplog.text
    assert file.name not in caplog.text


@pytest.mark.parametrize(
    ("error", "message"),
    [(_S3_ENDPOINT, TABLE_STORAGE_UNREACHABLE), (_S3_DENIED, TABLE_STORAGE_REFUSED)],
    ids=["down", "refused"],
)
def test_a_dropped_tracking_table_on_an_unreadable_storage_is_not_judged(
    session: Session,
    tmp_path: Path,
    principal: PrincipalRef,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    message: str,
) -> None:
    """The deploy fails for now, and does not advise a deployer to rename the asset."""
    catalog = _deployed(session, tmp_path, principal)
    deploy_assets(session, "dev", _REPO, {})
    catalog.drop_table(principal, _PARAMS)
    session.commit()
    _unreadable(monkeypatch, error)
    asset = make_asset("gold.churn__params", ("gold.churn__metrics",))
    (told,) = _issues(session, principal, asset)
    assert (told.message, told.withheld) == (message.format(environment="dev"), _UNCHECKED)
    assert _UNCHECKED in [i.message for i in _issues(session, principal, asset, "churn__params")]


@pytest.mark.parametrize("revoked", [True, False], ids=["revoked", "missing"])
@pytest.mark.parametrize("dropped", [True, False], ids=["dropped", "live"])
def test_a_deploy_without_the_storage_secret_never_advises_to_drop_the_table(
    session: Session, tmp_path: Path, principal: PrincipalRef, revoked: bool, dropped: bool
) -> None:
    """The table may be the model's own, so the deploy names the secret as what is wrong."""
    asset = _CHURN
    if dropped:
        catalog = _deployed(session, tmp_path, principal)
        deploy_assets(session, "dev", _REPO, {})
        catalog.drop_table(principal, _PARAMS)
        asset = make_asset("gold.churn__params", ("gold.churn__metrics",))
    else:
        _unrecorded(session, tmp_path, principal)
    key = EnvKeyProvider(base64.b64encode(secrets.token_bytes(32)).decode())
    if revoked:
        service = SecretService(session, AllowAllAuthorization(), key)
        service.create(
            principal,
            environment="dev",
            name="lake-keys",
            values={"s3.secret-access-key": "hunter2"},
            use=SecretUse.environment(),
        )
        session.scalars(select(Secret)).one().revoked_at = datetime.now(UTC)
    session.scalars(select(Environment)).one().storage_secret_ref = "lake-keys"
    session.commit()
    told = _issues(session, principal, asset, key_provider=key)[0]
    assert told.message == STORAGE_SECRET_UNUSABLE.format(
        environment="dev", name="gold.churn__params"
    )
    assert told.withheld == _UNCHECKED
    hidden = _issues(session, principal, asset, "churn__params", key)
    assert _UNCHECKED in [i.message for i in hidden]
    for issue in [told, *hidden]:
        assert not {"drop", "hunter2", "lake-keys"} & set(issue.message.replace(";", " ").split())


@pytest.mark.parametrize(
    ("error", "refusal", "message"),
    [
        (_S3_ENDPOINT, StorageUnavailableError, TABLE_STORAGE_UNREACHABLE),
        (_S3_DENIED, StorageRefusedError, TABLE_STORAGE_REFUSED),
    ],
    ids=["down", "refused"],
)
def test_a_model_commit_that_cannot_read_its_tables_stores_nothing_and_says_why(
    session: Session,
    tmp_path: Path,
    principal: PrincipalRef,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    refusal: type[Exception],
    message: str,
) -> None:
    artifacts, models = _services(session, tmp_path)
    deploy_assets(session, "dev", _REPO, {"gold.churn": _model_entry()})
    _commit(artifacts, models, _trainer(session, principal))
    trainer = _trainer(session, principal)
    _unreadable(monkeypatch, error)
    with pytest.raises(refusal) as caught:
        _commit(artifacts, models, trainer)
    assert str(caught.value) == message.format(environment="dev")
    assert len(_versions(session)) == 1


def test_a_table_created_again_between_two_lookups_gets_the_rows(
    session: Session, tmp_path: Path, principal: PrincipalRef, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The write goes by one table: never by the edge of a dropped one and the pin of the next."""
    import lakana_core.ml.tracking as tracking

    artifacts, models = _services(session, tmp_path)
    trainer = _trainer(session, principal)
    first = _commit(artifacts, models, trainer, metrics={"auc": 0.5})
    old, artifact_id = first.metrics_table_id, first.artifact_id
    catalog = _catalog(session)
    catalog.drop_table(principal, _METRICS)
    new = _commit(artifacts, models, trainer, metrics={"auc": 0.6}).metrics_table_id
    assert new != old
    real, stale = tracking.resolve_table_id, [old]

    def looked_up_before_the_drop(*args: Any) -> uuid.UUID | None:  # ruff: ignore[any-type]
        return stale.pop() if stale else real(*args)

    monkeypatch.setattr(tracking, "resolve_table_id", looked_up_before_the_drop)
    version = tracking._Version("gold.churn", artifact_id, 1, None, None, datetime.now(UTC))
    _, written = tracking._write_table(
        session, catalog, trainer.actor, _METRICS, METRICS_SCHEMA, version, [("auc", 0.5, None)]
    )
    assert written == new
    versions = {row["version"] for row in _scan(catalog, principal, _METRICS).to_pylist()}
    assert versions == {1, 2}


def test_no_route_creates_a_table_with_the_models_mark(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    catalog = _prepared_catalog(session, tmp_path, AllowAllAuthorization(), namespaces=[_GOLD])
    with pytest.raises(ValidationError, match="reserved for Lakana"):
        catalog.create_table(
            principal,
            TableRef("dev", _GOLD, "forged"),
            schema=_minimal_schema(),
            properties={TRACKING_OF_PROPERTY: str(uuid.uuid4())},
        )


class _Denies(AllowAllAuthorization):
    """Permits everything but one action on one table, as a missing grant would."""

    def __init__(self, action: Action, table: str) -> None:
        self.action = action
        self.table = table

    def authorize(self, principal: PrincipalRef, action: Action, securable: Securable) -> None:
        """Refuse the one action on the one table.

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
            For the one action on the one table.
        """
        if not self.permits(principal, action, securable):
            raise PermissionDenied(f"no grant of {action.value} on {securable.table}")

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
            `False` for the one action on the one table.
        """
        return not (action is self.action and securable.table == self.table)


def _versions(session: Session) -> list[int]:
    """List the stored model versions.

    Parameters
    ----------
    session
        Database session.

    Returns
    -------
    list of int
        Their numbers, in order.
    """
    return sorted(session.scalars(select(MlModelVersion.version)))


@pytest.mark.parametrize(
    ("action", "table", "first"),
    [
        (Action.CREATE_TABLE, "churn__params", False),
        (Action.CREATE_TABLE, "churn__metrics", False),
        (Action.WRITE_TABLE, "churn__metrics", True),
    ],
)
def test_a_commit_its_principal_may_not_track_stores_no_version(
    session: Session,
    tmp_path: Path,
    principal: PrincipalRef,
    action: Action,
    table: str,
    first: bool,
) -> None:
    """A missing grant is refused before the version is stored, so a retry stores none (#991)."""
    artifacts, models = _services(session, tmp_path)
    if first:
        _commit(artifacts, models, _trainer(session, principal))
    authz = _Denies(action, table)
    refused = MlModelService(session, artifacts, authz)
    with pytest.raises(PermissionDenied) as caught:
        _commit(artifacts, refused, _trainer(session, principal))
    assert caught.value.code == "model_tracking_not_granted"
    # Whichever right is missing: the message does not say whether the table exists.
    assert str(caught.value) == TRACKING_NOT_GRANTED.format(
        model="gold.churn",
        name=f"gold.{table}",
        what="params" if table.endswith("params") else "metrics",
    )
    assert _versions(session) == ([1] if first else [])
    # Granted, the next run stores its version.
    _commit(artifacts, models, _trainer(session, principal))
    assert _versions(session) == ([1, 2] if first else [1])


def test_a_tracking_refusal_after_the_version_is_answered_as_a_refusal(
    session: Session, tmp_path: Path, principal: PrincipalRef, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Not `tracked: false`, which the harness retries and so stores another version (#991).

    A refusal of the write itself (here the guard's, as a lockdown begun after the check) repeats
    on every attempt; the version is stored by then and stays untracked.
    """
    refusal = PermissionDenied("the environment is locked down", code="protected_write_denied")

    def refused(*args: object, **kwargs: object) -> object:
        raise refusal

    artifacts, models = _services(session, tmp_path)
    monkeypatch.setattr(CatalogService, "write_batches", refused)
    with pytest.raises(PermissionDenied) as caught:
        _commit(artifacts, models, _trainer(session, principal))
    assert str(caught.value) == TRACKING_REFUSED.format(
        version=1, model="gold.churn", cause=str(refusal)
    )
    assert caught.value.code == "model_tracking_refused"
    assert _versions(session) == [1]
    assert models.get_version(principal, _MODEL, 1).tracked is False


def test_a_repeated_commit_after_a_revoked_grant_says_the_version_is_stored(
    session: Session, tmp_path: Path, principal: PrincipalRef, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The repeat of a stored version's commit is not told that no version was stored (#991)."""
    artifacts, models = _services(session, tmp_path)
    trainer = _trainer(session, principal)
    upload = artifacts.begin_upload(trainer.actor, _MODEL, artifact_document(_FILES))
    for digest in upload.missing:
        artifacts.put_blob(trainer.actor, _MODEL, upload.upload_id, digest, [_FILES["model.pkl"]])
    record = parse_model_record({"format": "pickle", "params": {"C": 1}, "metrics": {"auc": 0.8}})

    def lost(*args: object, **kwargs: object) -> object:
        raise StorageUnavailableError("the store is down")

    with monkeypatch.context() as patched:
        patched.setattr(CatalogService, "write_batches", lost)
        first = models.commit_model(trainer.actor, _MODEL, upload.upload_id, record)
    assert not models.get_version(principal, _MODEL, first.version.version).tracked
    revoked = MlModelService(session, artifacts, _Denies(Action.CREATE_TABLE, "churn__params"))
    with pytest.raises(PermissionDenied) as caught:
        revoked.commit_model(trainer.actor, _MODEL, upload.upload_id, record)
    assert caught.value.code == "model_tracking_refused"
    assert str(caught.value).startswith("Version 1 of the model `gold.churn` is stored")
    assert _versions(session) == [1]
