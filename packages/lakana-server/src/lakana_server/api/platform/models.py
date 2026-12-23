"""The model resource of the platform API: model versions and their training record.

A model is an artifact whose versions carry a training record. Its files go up and come down
through the artifact routes (`POST .../artifacts/{name}/uploads`, `PUT .../blobs/{sha256}`,
`GET .../blobs/{sha256}`); only the commit is its own, because it carries the record, and only
the bound task token of a run of the asset that trains the model may send it. Every operation is
`lakana_core.ml.service.MlModelService`'s; this module maps requests and answers.

Every read route authorizes `READ_TABLE` on the name before it looks anything up, so a caller
without it gets one answer (403) for a model that exists and for one that does not. A version's
record is filtered for its reader by the service: a table the reader may not read is not named,
and where a row filter or column mask applied is shown only to a reader who may see policies. A
task token sees no run identifiers, as for artifacts.
"""

from __future__ import annotations

import uuid
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request

from lakana_core.ab.read import AbTestHistoryEntry, AbTestStatus, AbTestView
from lakana_core.artifacts.service import ArtifactSource
from lakana_core.auth import PrincipalRef
from lakana_core.catalog.graph_service import GraphService
from lakana_core.drift.read import (
    DriftFilter,
    DriftSummary,
    ModelDriftView,
    ModelProfileView,
)
from lakana_core.errors import PermissionDenied, ValidationError
from lakana_core.identifiers import NamespacePath
from lakana_core.ml.pointers import PointerHistoryEntry, PointerView
from lakana_core.ml.record import parse_model_record
from lakana_core.ml.service import MlModelService, ModelInfo, ModelVersionView
from lakana_server.api.platform.artifacts import (
    artifact_ref,
    is_task_caller,
    parse_version,
    version_out,
)
from lakana_server.api.platform.catalog import _no_nul
from lakana_server.api.platform.listing import TableCursorParam
from lakana_server.api.platform.schemas import (
    AbTestArmSizeOut,
    AbTestHistoryEntryOut,
    AbTestHistoryPage,
    AbTestOut,
    AbTestPage,
    AbTestRunOut,
    AbTestRunPage,
    AbTestSizesOut,
    DefinedByOut,
    ModelCommitIn,
    ModelComparisonOut,
    ModelComparisonPage,
    ModelDriftOut,
    ModelDriftPage,
    ModelDriftSummaryOut,
    ModelFeatureOut,
    ModelInputOut,
    ModelOut,
    ModelPage,
    ModelPointerDetailOut,
    ModelPointerMoveOut,
    ModelPointerMovePage,
    ModelPointerOut,
    ModelPointerPage,
    ModelProfileOut,
    ModelTrainingProfileOut,
    ModelTrainingSetOut,
    ModelTrainingTableOut,
    ModelVersionOut,
    ModelVersionPage,
)
from lakana_server.api.platform.tables import column_profile_out
from lakana_server.api.responses import errors
from lakana_server.api.routing import AuthenticateFirstRoute
from lakana_server.deps import get_graph_service, get_model_service, get_principal

router = APIRouter(
    route_class=AuthenticateFirstRoute,
    prefix="/api/v1/environments/{env}/namespaces/{path}/models",
    tags=["models"],
    responses=errors(401),
)
environment_router = APIRouter(
    route_class=AuthenticateFirstRoute,
    prefix="/api/v1/environments/{env}/models",
    tags=["models"],
    responses=errors(401),
)


def model_out(info: ModelInfo, *, withhold_run: bool = False) -> ModelOut:
    """Map the service's view of a model to the response model.

    Parameters
    ----------
    info
        The model.
    withhold_run
        Leave out the id of the scoring run its drift summary names, for a task token.

    Returns
    -------
    ModelOut
        The response body.
    """
    return ModelOut(
        name=info.ref.name,
        namespace=str(info.ref.namespace),
        uuid=str(info.id),
        current_version=info.current_version,
        versions=info.versions,
        latest_format=info.latest_format,
        runs_code_versions=info.runs_code_versions,
        defined_by=(
            None
            if info.defined_by is None
            else DefinedByOut(repository=info.defined_by.repository, path=info.defined_by.path)
        ),
        pointers=dict(info.pointers),
        trained_at=info.trained_at,
        drift=_summary_out(info.drift, withhold=withhold_run),
    )


def model_version_out(
    view: ModelVersionView,
    deleted_versions: tuple[int, ...] = (),
    *,
    withhold_producer: bool = False,
) -> ModelVersionOut:
    """Map the service's view of a model version to the response model.

    Parameters
    ----------
    view
        The version with its record, already filtered for the reader.
    deleted_versions
        The numbers a commit pruned; empty for a read.
    withhold_producer
        Leave out the identifiers of the run that produced it, for a task token.

    Returns
    -------
    ModelVersionOut
        The response body.
    """
    base = version_out(view.version, deleted_versions, withhold_producer=withhold_producer)
    return ModelVersionOut(
        **base.model_dump(),
        format=view.format,
        runs_code=view.runs_code,
        library=view.library,
        library_version=view.library_version,
        model_class=view.model_class,
        features=[ModelFeatureOut(name=f.name, type=f.type) for f in view.features],
        training_sets=[
            ModelTrainingSetOut(
                parameter=t.parameter,
                spine=t.spine,
                time=t.time,
                tables=[
                    ModelTrainingTableOut(
                        table=table.table,
                        key=list(table.key),
                        time=table.time,
                        columns=list(table.columns),
                    )
                    for table in t.tables
                ],
            )
            for t in view.training_sets
        ],
        inputs=[
            ModelInputOut(
                parameter=i.parameter,
                name=i.name,
                kind=i.kind,
                snapshots=dict(i.snapshots),
                version=i.version,
            )
            for i in view.inputs
        ],
        restricted=list(view.restricted),
        params=dict(view.params),
        metrics=dict(view.metrics),
        tracked=view.tracked,
        pointers=list(view.pointers),
        drift=_summary_out(view.drift, withhold=withhold_producer),
    )


def _summary_out(summary: DriftSummary | None, *, withhold: bool) -> ModelDriftSummaryOut | None:
    """Map a version's drift summary to the response model.

    Parameters
    ----------
    summary
        The summary of its newest scoring run, or `None`.
    withhold
        Leave out the run's id, for a task token.

    Returns
    -------
    ModelDriftSummaryOut or None
        The response body.
    """
    if summary is None:
        return None
    return ModelDriftSummaryOut(
        state=summary.state,
        fired=summary.fired,
        checked_at=summary.checked_at,
        run_id=None if withhold else str(summary.run_id),
        version=summary.version,
    )


def drift_out(view: ModelDriftView) -> ModelDriftOut:
    """Map one drift result to the response model.

    Parameters
    ----------
    view
        The result, as the caller may see it.

    Returns
    -------
    ModelDriftOut
        The response body.
    """
    return ModelDriftOut(
        id=str(view.id),
        version=view.version,
        pointer=view.pointer,
        run_id=None if view.run_id is None else str(view.run_id),
        kind=view.kind,
        column=view.column,
        segment=view.segment,
        state=view.state,
        measure=view.measure,
        observed=view.observed,
        band=view.band,
        alert=view.alert,
        table=view.table,
        scoring_set=view.scoring_set,
        snapshots=view.snapshots,
        observed_at=view.observed_at,
    )


def profile_out(view: ModelProfileView) -> ModelProfileOut:
    """Map a version's training profile to the response model.

    Parameters
    ----------
    view
        The profile.

    Returns
    -------
    ModelProfileOut
        The response body.
    """
    return ModelProfileOut(
        version=view.version,
        state=view.state,
        profiled_at=view.profiled_at,
        training_sets=[
            ModelTrainingProfileOut(
                parameter=t.parameter,
                rows=t.rows,
                sampled=t.sampled,
                columns=[column_profile_out(column) for column in t.columns],
            )
            for t in view.training_sets
        ],
    )


def pointer_out(view: PointerView, *, withhold: bool) -> ModelPointerOut:
    """Map a standing pointer to the response model.

    Parameters
    ----------
    view
        The pointer.
    withhold
        Leave out who deployed it and the project version, for a task token.

    Returns
    -------
    ModelPointerOut
        The response body.
    """
    return ModelPointerOut(
        pointer=view.pointer,
        version=view.version,
        set_at=view.set_at,
        commit_sha=view.commit_sha,
        deployed_by=None if withhold else view.deployed_by,
        project_version_id=None if withhold else view.project_version_id,
    )


def pointer_move_out(move: PointerHistoryEntry, *, withhold: bool) -> ModelPointerMoveOut:
    """Map one move of a pointer to the response model.

    Parameters
    ----------
    move
        The move.
    withhold
        Leave out who made it and the project version, for a task token.

    Returns
    -------
    ModelPointerMoveOut
        The response body.
    """
    return ModelPointerMoveOut(
        pointer=move.pointer,
        from_version=move.before,
        to_version=move.after,
        change=move.change,
        at=move.at,
        commit_sha=move.commit_sha,
        deployed_by=None if withhold else move.deployed_by,
        project_version_id=None if withhold else move.project_version_id,
    )


@router.post(
    "/{name}/uploads/{upload_id}/commit",
    response_model=ModelVersionOut,
    status_code=201,
    responses=errors(403, 404, 409, 502, 503),
)
def commit_model(
    env: str,
    path: str,
    name: str,
    upload_id: uuid.UUID,
    body: ModelCommitIn,
    principal: PrincipalRef = Depends(get_principal),
    service: MlModelService = Depends(get_model_service),
) -> ModelVersionOut:
    """Commit a model upload with its training record.

    Turns an upload begun with the artifact routes into the model's next version, with its
    training record, in one transaction. Only the bound task token of a running attempt of the
    asset that trains the model (`@asset(output="model")`) may call it; anyone else is refused
    with 403 after the artifact's own write authorization. Answers 409 when the upload expired,
    does not exist or files of it are not stored yet; 422 when the record is malformed or over
    a limit, names a query run that is not a read of this attempt, or a training set that is
    not the deployed one. A repeated commit of the same upload returns the stored version.

    The columns the record names for a feature table are compared with those the task's read
    took. A difference answers 422 ``model_feature_columns``. When a feature table taken whole
    only got new columns after the task started, the answer is 409
    ``model_feature_columns_added``; when the columns at the read cannot be found, 409
    ``model_feature_columns_unknown``. A storage that does not answer while a table's columns
    or owner are read answers 503 ``storage_unavailable``; one that refuses the environment's
    credentials 502 ``storage_refused``. After each of these no version is stored; another run
    of the asset may succeed after a 409 or a 503.

    After the version is stored, its params and metrics are appended to the model's tables
    ``<model>__params`` and ``<model>__metrics``. A task that may not create or write them, or a
    table under either name the model did not create, is refused before a version is stored
    (403 ``model_tracking_not_granted``, or 422 ``model_tracking_not_own``). A write refused
    after the version is stored answers 403 ``model_tracking_refused``, the version stored.
    When the write fails for another reason, the version is stored all the same and answers
    ``tracked: false``, and a repeated commit writes what is missing.

    Parameters
    ----------
    env
        Environment name.
    path
        Dot-joined namespace path.
    name
        Model name.
    upload_id
        The upload's id, as the artifact upload route returned it.
    body
        The training record and the sources.
    principal
        The authenticated caller.
    service
        The model service for this request.

    Returns
    -------
    ModelVersionOut
        The version with its record, and the numbers of the versions it pruned.

    Raises
    ------
    lakana_core.errors.PermissionDenied
        Mapped to 403, if the caller may not write the name or is not the model's task, or may
        not create or write the model's params and metrics tables.
    lakana_core.errors.ValidationError
        Mapped to 422, if the record or a source is refused.
    lakana_core.errors.NotFoundError
        Mapped to 404, if the model or a source does not exist.
    lakana_core.errors.ConflictError
        Mapped to 409, if the upload cannot be committed, or a feature table's columns at the
        read are not known or grew after the task started.
    lakana_core.errors.StorageUnavailableError
        Mapped to 503, if the storage did not answer.
    lakana_core.errors.StorageRefusedError
        Mapped to 502, if the storage refused the environment's credentials.
    """
    ref = artifact_ref(env, path, name)
    result = service.commit_model(
        principal,
        ref,
        upload_id,
        parse_model_record(body.record),
        sources=[ArtifactSource(s.name, s.version) for s in body.sources],
    )
    view = service.commit_view(principal, ref, result)
    return model_version_out(
        view,
        result.deleted_versions,
        withhold_producer=is_task_caller(principal),
    )


# jscpd:ignore-start
# The route's published description: the same parameters and answers as the artifact listing's,
# written out because each route documents its own in the REST reference.
@environment_router.get("", response_model=ModelPage, responses=errors(403, 404))
def list_models(
    env: str,
    namespace: str | None = Query(default=None, max_length=1024),
    q: str | None = Query(default=None, max_length=255),
    limit: int = Query(default=100, ge=1, le=1000),
    cursor: TableCursorParam = None,
    principal: PrincipalRef = Depends(get_principal),
    service: MlModelService = Depends(get_model_service),
) -> ModelPage:
    """List the models of an environment, one page at a time.

    Lists the models of the environment that the caller may read; an artifact that is not a
    model is not listed. A caller who may read the environment but no model gets an empty
    page. Needs `READ_ENVIRONMENT`. Answers 404 when the environment does not exist and 422
    when the namespace path is malformed or the cursor is not one this list issued.

    Parameters
    ----------
    env
        Environment name.
    namespace
        Only this dot-joined namespace path.
    q
        Only models whose dotted name contains this text, in any letter case.
    limit
        Most models returned (1 to 1,000).
    cursor
        The `next_cursor` of the previous page; send the same `namespace` and `q`.
    principal
        The authenticated caller.
    service
        The model service for this request.

    Returns
    -------
    ModelPage
        This page, ordered by namespace and name, and the cursor of the next.

    Raises
    ------
    lakana_core.errors.PermissionDenied
        Mapped to 403, if the caller may not read the environment.
    lakana_core.errors.NotFoundError
        Mapped to 404, if the environment does not exist.
    lakana_core.errors.ValidationError
        Mapped to 422, if the namespace path is malformed, `q` holds a NUL character or the
        cursor is not valid.
    """
    _no_nul("q", q)
    parsed = None if namespace is None else NamespacePath.from_parts(namespace.split("."))
    page = service.list_models(principal, env, parsed, q=q, limit=limit, cursor=cursor)
    withhold = is_task_caller(principal)
    return ModelPage(
        items=[model_out(info, withhold_run=withhold) for info in page.items],
        next_cursor=page.next_cursor,
    )


# jscpd:ignore-end


@router.get("/{name}", response_model=ModelOut, responses=errors(403, 404))
def get_model(
    env: str,
    path: str,
    name: str,
    principal: PrincipalRef = Depends(get_principal),
    service: MlModelService = Depends(get_model_service),
) -> ModelOut:
    """Show a model.

    Needs `READ_TABLE` on the name. Answers 403 with one text whether or not the model exists,
    404 when the caller may read the name and no model has it (an artifact that is not a model
    says so), and 422 when the name belongs to a table or a view.

    Parameters
    ----------
    env
        Environment name.
    path
        Dot-joined namespace path.
    name
        Model name.
    principal
        The authenticated caller.
    service
        The model service for this request.

    Returns
    -------
    ModelOut
        The model.

    Raises
    ------
    lakana_core.errors.PermissionDenied
        Mapped to 403, with one text whether or not the model exists.
    lakana_core.errors.NotFoundError
        Mapped to 404, if the caller may read the name and no model has it.
    lakana_core.errors.ValidationError
        Mapped to 422, if the name belongs to a table or a view.
    """
    info = service.get_model(principal, artifact_ref(env, path, name))
    return model_out(info, withhold_run=is_task_caller(principal))


@router.get("/{name}/versions", response_model=ModelVersionPage, responses=errors(403, 404))
def list_model_versions(
    env: str,
    path: str,
    name: str,
    limit: int = Query(default=100, ge=1, le=1000),
    cursor: TableCursorParam = None,
    principal: PrincipalRef = Depends(get_principal),
    service: MlModelService = Depends(get_model_service),
) -> ModelVersionPage:
    """List the versions of a model, one page at a time.

    Lists the versions that carry a training record, newest first, deleted ones included, with
    their record but without files and features. A task token sees no run identifiers. Needs
    `READ_TABLE` on the name. Answers 403 with one text whether or not the model exists, 404
    when the caller may read the name and no model has it, and 422 when the cursor is not one
    this list issued.

    Parameters
    ----------
    env
        Environment name.
    path
        Dot-joined namespace path.
    name
        Model name.
    limit
        Most versions returned (1 to 1,000).
    cursor
        The `next_cursor` of the previous page.
    principal
        The authenticated caller.
    service
        The model service for this request.

    Returns
    -------
    ModelVersionPage
        This page of versions, each record filtered for the caller, and the cursor of the next.

    Raises
    ------
    lakana_core.errors.PermissionDenied
        Mapped to 403, with one text whether or not the model exists.
    lakana_core.errors.NotFoundError
        Mapped to 404, if the caller may read the name and no model has it.
    lakana_core.errors.ValidationError
        Mapped to 422, if the cursor is not valid.
    """
    withhold = is_task_caller(principal)
    page = service.list_versions(
        principal, artifact_ref(env, path, name), limit=limit, cursor=cursor
    )
    return ModelVersionPage(
        items=[model_version_out(view, withhold_producer=withhold) for view in page.items],
        next_cursor=page.next_cursor,
    )


@router.get(
    "/{name}/versions/{version}", response_model=ModelVersionOut, responses=errors(403, 404)
)
def get_model_version(
    env: str,
    path: str,
    name: str,
    version: str,
    principal: PrincipalRef = Depends(get_principal),
    service: MlModelService = Depends(get_model_service),
) -> ModelVersionOut:
    """Show one version of a model with its training record.

    Shows the version with its files, features and the whole record, filtered for the caller.
    `version` is a positive number or `current` (the highest live model version). Needs
    `READ_TABLE` on the name. Answers 403 with one text whether or not the model or version
    exists, 404 when the caller may read the name and the model or version is absent, and 422
    for a version that is not a bounded positive number or `current`.

    Parameters
    ----------
    env
        Environment name.
    path
        Dot-joined namespace path.
    name
        Model name.
    version
        A positive number, or ``current``.
    principal
        The authenticated caller.
    service
        The model service for this request.

    Returns
    -------
    ModelVersionOut
        The version; a task token gets no run identifiers.

    Raises
    ------
    lakana_core.errors.ValidationError
        Mapped to 422, if the version is not a bounded positive number or ``current``.
    lakana_core.errors.PermissionDenied
        Mapped to 403, with one text whether or not the model or the version exists.
    lakana_core.errors.NotFoundError
        Mapped to 404, if the caller may read the name and the model or version is absent.
    """
    number = parse_version(version, allow_current=True)
    found = service.get_version(principal, artifact_ref(env, path, name), number)
    return model_version_out(found, withhold_producer=is_task_caller(principal))


@router.get("/{name}/pointers", response_model=ModelPointerPage, responses=errors(403, 404))
def list_model_pointers(
    env: str,
    path: str,
    name: str,
    limit: int = Query(default=100, ge=1, le=1000),
    cursor: TableCursorParam = None,
    principal: PrincipalRef = Depends(get_principal),
    service: MlModelService = Depends(get_model_service),
) -> ModelPointerPage:
    """List the pointers of a model in this environment, one page at a time.

    Lists each pointer that stands now (`champion`, `challenger`, ...), by name, with the
    version it names and the deploy that set it: when, the commit, who and the project
    version. A task token sees neither who deployed it nor the project version. Needs
    `READ_TABLE` on the name. Answers 403 with one text whether or not the model exists, 404
    when the caller may read the name and no model has it, and 422 when the cursor is not one
    this list issued.

    Parameters
    ----------
    env
        The environment the pointers stand in.
    path
        The model's namespace, dot-joined.
    name
        The model's name.
    limit
        Most pointers returned (1 to 1,000).
    cursor
        The `next_cursor` of the previous page.
    principal
        The authenticated caller.
    service
        The model service for this request.

    Returns
    -------
    ModelPointerPage
        This page of pointers and the cursor of the next.

    Raises
    ------
    lakana_core.errors.PermissionDenied
        Mapped to 403 for a caller without `READ_TABLE`, the same text for a missing model.
    lakana_core.errors.NotFoundError
        Mapped to 404 when the caller may read the name and it names no model.
    lakana_core.errors.ValidationError
        Mapped to 422 for a cursor this list did not issue.
    """
    withhold = is_task_caller(principal)
    page = service.list_pointers(
        principal, artifact_ref(env, path, name), limit=limit, cursor=cursor
    )
    return ModelPointerPage(
        items=[pointer_out(view, withhold=withhold) for view in page.items],
        next_cursor=page.next_cursor,
    )


@router.get(
    "/{name}/pointers/{pointer}",
    response_model=ModelPointerDetailOut,
    responses=errors(403, 404),
)
def get_model_pointer(
    env: str,
    path: str,
    name: str,
    pointer: str,
    principal: PrincipalRef = Depends(get_principal),
    service: MlModelService = Depends(get_model_service),
) -> ModelPointerDetailOut:
    """Show one pointer of a model and the version it names.

    Answers the pointer as the list does, plus `version_record`: the version it names, with
    its files and record filtered for the caller, without features. Needs `READ_TABLE` on the
    name. Answers 403 with one text whether or not the model or the pointer exists, and 404
    (`model_pointer_not_found`) when the caller may read the name and the pointer does not
    stand in this environment.

    Parameters
    ----------
    env
        Environment name.
    path
        Dot-joined namespace path.
    name
        Model name.
    pointer
        The pointer's name, such as `champion`.
    principal
        The authenticated caller.
    service
        The model service for this request.

    Returns
    -------
    ModelPointerDetailOut
        The pointer and its version.

    Raises
    ------
    lakana_core.errors.PermissionDenied
        Mapped to 403, with one text whether or not the model or the pointer exists.
    lakana_core.errors.NotFoundError
        Mapped to 404, if the caller may read the name and the model or the pointer is absent.
    """
    withhold = is_task_caller(principal)
    found = service.get_pointer(principal, artifact_ref(env, path, name), pointer)
    return ModelPointerDetailOut(
        **pointer_out(found.pointer, withhold=withhold).model_dump(),
        version_record=model_version_out(found.version, withhold_producer=withhold),
    )


@router.get(
    "/{name}/pointers/{pointer}/history",
    response_model=ModelPointerMovePage,
    responses=errors(403, 404),
)
def list_model_pointer_history(
    env: str,
    path: str,
    name: str,
    pointer: str,
    limit: int = Query(default=100, ge=1, le=1000),
    cursor: TableCursorParam = None,
    principal: PrincipalRef = Depends(get_principal),
    service: MlModelService = Depends(get_model_service),
) -> ModelPointerMovePage:
    """List every move of one pointer of a model, newest first.

    Each move is a deploy, rollback or undeploy that set the pointer, moved it, claimed it for
    another repository or removed it: `from` and `to` (null when it did not stand, or was
    removed), `change`, when, the commit, who and the project version. A task token sees
    neither who made a move nor the project version. Needs `READ_TABLE` on the name. Answers
    403 with one text whether or not the model or the pointer exists, 404
    (`model_pointer_not_found`) when the caller may read the name and the pointer never stood
    in this environment, and 422 when the cursor is not one this list issued.

    Parameters
    ----------
    env
        The environment the pointer moved in.
    path
        The model's namespace, dot-joined.
    name
        The model's name.
    pointer
        The pointer's name, such as `champion`.
    limit
        Most moves returned (1 to 1,000).
    cursor
        Where the previous page ended: its `next_cursor`.
    principal
        Who asks.
    service
        The model service for this request.

    Returns
    -------
    ModelPointerMovePage
        This page of moves and the cursor of the next.

    Raises
    ------
    lakana_core.errors.PermissionDenied
        Mapped to 403 for a caller without `READ_TABLE`, the same text whatever exists.
    lakana_core.errors.NotFoundError
        Mapped to 404 when the caller may read the name and the model or the pointer is absent.
    lakana_core.errors.ValidationError
        Mapped to 422 for a cursor this list did not issue.
    """
    withhold = is_task_caller(principal)
    page = service.pointer_history(
        principal, artifact_ref(env, path, name), pointer, limit=limit, cursor=cursor
    )
    return ModelPointerMovePage(
        items=[pointer_move_out(move, withhold=withhold) for move in page.items],
        next_cursor=page.next_cursor,
    )


def ab_test_out(view: AbTestView, *, withhold: bool) -> AbTestOut:
    """Map an A/B test to the response model.

    Parameters
    ----------
    view
        The test, its sizes already filtered for the caller.
    withhold
        Leave out who started it and the run of its sizes, for a task token.

    Returns
    -------
    AbTestOut
        The response body.
    """
    sizes = view.sizes
    return AbTestOut(
        name=view.name,
        status=view.status,
        arms=dict(view.arms),
        started_at=view.started_at,
        started_commit=view.started_commit,
        started_by=None if withhold else view.started_by,
        ended_at=view.ended_at,
        sizes=None
        if sizes is None
        else AbTestSizesOut(
            run_id=None if withhold else sizes.run_id,
            recorded_at=sizes.recorded_at,
            arms=[
                AbTestArmSizeOut(arm=a.arm, table=a.table, entities=a.entities, rows=a.rows)
                for a in sizes.arms
            ],
        ),
        hidden_tables=view.hidden_tables,
    )


def ab_test_change_out(entry: AbTestHistoryEntry, *, withhold: bool) -> AbTestHistoryEntryOut:
    """Map one change of an A/B test to the response model.

    Parameters
    ----------
    entry
        The change.
    withhold
        Leave out who made it, for a task token.

    Returns
    -------
    AbTestHistoryEntryOut
        The response body.
    """
    return AbTestHistoryEntryOut(
        change=entry.change,
        before=None if entry.before is None else dict(entry.before),
        after=None if entry.after is None else dict(entry.after),
        moved_share=entry.moved_share,
        at=entry.at,
        commit_sha=entry.commit_sha,
        deployed_by=None if withhold else entry.deployed_by,
    )


# jscpd:ignore-start -- documented in the words of list_model_pointers; the code differs
@router.get("/{name}/ab-tests", response_model=AbTestPage, responses=errors(403, 404))
def list_model_ab_tests(
    env: str,
    path: str,
    name: str,
    status: AbTestStatus | None = Query(default=None, description="Only tests in this state."),
    limit: int = Query(default=100, ge=1, le=1000),
    cursor: TableCursorParam = None,
    principal: PrincipalRef = Depends(get_principal),
    service: MlModelService = Depends(get_model_service),
) -> AbTestPage:
    """List the A/B tests of a model in this environment, the newest started first.

    A project starts, widens and ends a test of a model it trains in `lakana.yaml`
    (`environments.<env>.models.ab_tests`); each deploy that changes one is recorded. Each test
    shows its arms and shares, when and by which commit it first started, whether it still runs,
    and the group sizes of its newest scoring run: the entities and rows each arm acted on, per
    prediction table. Sizes are shown only for the prediction tables the caller may read; the
    others are counted in `hidden_tables`. A task token sees no one who deployed and no run
    identifiers. Needs
    `READ_TABLE` on the name. Answers 403 with one text whether or not the model exists, 404
    when the caller may read the name and no model has it, and 422 when the cursor is not one
    this list issued.

    Parameters
    ----------
    env
        The environment the tests run in.
    path
        The model's namespace, dot-joined.
    name
        The model's name.
    status
        Only `running` or only `ended` tests.
    limit
        Most tests returned (1 to 1,000).
    cursor
        The `next_cursor` of the previous page; send the same `status`.
    principal
        The authenticated caller.
    service
        The model service for this request.

    Returns
    -------
    AbTestPage
        This page of tests and the cursor of the next.

    Raises
    ------
    lakana_core.errors.PermissionDenied
        Mapped to 403 for a caller without `READ_TABLE`, the same text for a missing model.
    lakana_core.errors.NotFoundError
        Mapped to 404 when the caller may read the name and it names no model.
    lakana_core.errors.ValidationError
        Mapped to 422 for a cursor this list did not issue.
    """
    withhold = is_task_caller(principal)
    page = service.list_ab_tests(
        principal, artifact_ref(env, path, name), status=status, limit=limit, cursor=cursor
    )
    return AbTestPage(
        items=[ab_test_out(view, withhold=withhold) for view in page.items],
        next_cursor=page.next_cursor,
    )


# jscpd:ignore-end


@router.get("/{name}/ab-tests/{test}", response_model=AbTestOut, responses=errors(403, 404))
def get_model_ab_test(
    env: str,
    path: str,
    name: str,
    test: str,
    principal: PrincipalRef = Depends(get_principal),
    service: MlModelService = Depends(get_model_service),
) -> AbTestOut:
    """Show one A/B test of a model, with the group sizes of its newest scoring run.

    Answers the test as the list does. Needs `READ_TABLE` on the name. Answers 403 with one
    text whether or not the model or the test exists, and 404 (`ab_test_not_found`) when the
    caller may read the name and no test of that name ever ran on the model in this
    environment.

    Parameters
    ----------
    env
        The environment.
    path
        The model's namespace, dot-joined.
    name
        The model's name.
    test
        The test's name, such as `retention_jan`.
    principal
        The authenticated caller.
    service
        The model service for this request.

    Returns
    -------
    AbTestOut
        The test.

    Raises
    ------
    lakana_core.errors.PermissionDenied
        Mapped to 403, with one text whether or not the model or the test exists.
    lakana_core.errors.NotFoundError
        Mapped to 404, if the caller may read the name and the model or the test is absent.
    """
    found = service.get_ab_test(principal, artifact_ref(env, path, name), test)
    return ab_test_out(found, withhold=is_task_caller(principal))


@router.get(
    "/{name}/ab-tests/{test}/history",
    response_model=AbTestHistoryPage,
    responses=errors(403, 404),
)
def list_model_ab_test_history(
    env: str,
    path: str,
    name: str,
    test: str,
    limit: int = Query(default=100, ge=1, le=1000),
    cursor: TableCursorParam = None,
    principal: PrincipalRef = Depends(get_principal),
    service: MlModelService = Depends(get_model_service),
) -> AbTestHistoryPage:
    """List every change of one A/B test of a model, newest first.

    Each change is a deploy, rollback or undeploy that started the test, changed its share,
    ended it or resumed it: the arms before and after, the share of entities that changed arm,
    when, the commit and who. A task token sees no one who deployed. Needs `READ_TABLE` on the
    name. Answers 403 with one text whether or not the model or the test exists, 404
    (`ab_test_not_found`) when the caller may read the name and no test of that name ever ran
    on the model in this environment, and 422 when the cursor is not one this list issued.

    Parameters
    ----------
    env
        The environment.
    path
        The model's namespace, dot-joined.
    name
        The model's name.
    test
        The test's name.
    limit
        Most changes returned (1 to 1,000).
    cursor
        The `next_cursor` of the previous page.
    principal
        The authenticated caller.
    service
        The model service for this request.

    Returns
    -------
    AbTestHistoryPage
        This page of changes and the cursor of the next.

    Raises
    ------
    lakana_core.errors.PermissionDenied
        Mapped to 403 for a caller without `READ_TABLE`, the same text whatever exists.
    lakana_core.errors.NotFoundError
        Mapped to 404 when the caller may read the name and the model or the test is absent.
    lakana_core.errors.ValidationError
        Mapped to 422 for a cursor this list did not issue.
    """
    withhold = is_task_caller(principal)
    page = service.ab_test_history(
        principal, artifact_ref(env, path, name), test, limit=limit, cursor=cursor
    )
    return AbTestHistoryPage(
        items=[ab_test_change_out(entry, withhold=withhold) for entry in page.items],
        next_cursor=page.next_cursor,
    )


# jscpd:ignore-start -- documented in the words of list_model_ab_test_history; the code differs
@router.get(
    "/{name}/ab-tests/{test}/runs",
    response_model=AbTestRunPage,
    responses=errors(403, 404),
)
def list_model_ab_test_runs(
    env: str,
    path: str,
    name: str,
    test: str,
    limit: int = Query(default=100, ge=1, le=1000),
    cursor: TableCursorParam = None,
    principal: PrincipalRef = Depends(get_principal),
    service: MlModelService = Depends(get_model_service),
) -> AbTestRunPage:
    """List the group sizes of each scoring run of an A/B test, newest recorded first.

    One item is one arm of one run in one prediction table: the distinct entities and the rows
    the run acted on in that arm, as the run's task reported them. Items of prediction tables
    the caller may not read are left out, and `hidden_tables` counts those tables. A task token
    sees no run identifiers. Needs
    `READ_TABLE` on the name. Answers 403 with one text whether or not the model or the test
    exists, 404 (`ab_test_not_found`) when the caller may read the name and no test of that
    name ever ran on the model in this environment, and 422 when the cursor is not one this
    list issued.

    Parameters
    ----------
    env
        The environment.
    path
        The model's namespace, dot-joined.
    name
        The model's name.
    test
        The test's name.
    limit
        Most items returned (1 to 1,000).
    cursor
        The `next_cursor` of the previous page.
    principal
        The authenticated caller.
    service
        The model service for this request.

    Returns
    -------
    AbTestRunPage
        This page of sizes, the cursor of the next, and how many tables are hidden.

    Raises
    ------
    lakana_core.errors.PermissionDenied
        Mapped to 403 for a caller without `READ_TABLE`, the same text whatever exists.
    lakana_core.errors.NotFoundError
        Mapped to 404 when the caller may read the name and the model or the test is absent.
    lakana_core.errors.ValidationError
        Mapped to 422 for a cursor this list did not issue.
    """
    withhold = is_task_caller(principal)
    page = service.ab_test_runs(
        principal, artifact_ref(env, path, name), test, limit=limit, cursor=cursor
    )
    return AbTestRunPage(
        items=[
            AbTestRunOut(
                run_id=None if withhold else item.run_id,
                recorded_at=item.recorded_at,
                table=item.table,
                arm=item.arm,
                entities=item.entities,
                rows=item.rows,
            )
            for item in page.items
        ],
        next_cursor=page.next_cursor,
        hidden_tables=page.hidden_tables,
    )


# jscpd:ignore-end


DRIFT_DEFAULT_DAYS = 30
"""How far back `GET .../drift` reads when the caller names no `days`."""

TASK_RUN_FILTER = (
    "A task token sees no run ids, so it may not filter drift results by run_id; leave run_id "
    "out, or ask with a user's token."
)
"""The refusal of `run_id` to a task token."""


@router.get("/{name}/drift", response_model=ModelDriftPage, responses=errors(403, 404))
def list_model_drift(
    env: str,
    path: str,
    name: str,
    request: Request,
    version: int | None = Query(default=None, ge=1, le=2**31 - 1),
    kind: Literal["feature", "prediction"] | None = Query(default=None),
    column: str | None = Query(default=None, max_length=1024),
    state: Literal["ok", "fired", "no_history", "no_metrics"] | None = Query(default=None),
    run_id: uuid.UUID | None = Query(default=None),
    days: int | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=1000),
    cursor: str | None = Query(default=None, max_length=256),
    principal: PrincipalRef = Depends(get_principal),
    service: MlModelService = Depends(get_model_service),
) -> ModelDriftPage:
    """List a model's drift results, newest judged first, then by version, kind and column.

    Each scoring run judges every version it scored: each feature of a scoring set against the
    version's training data (kind `feature`), and each prediction column a scoring asset's
    `drift:` names against the version's first run or its previous one (kind `prediction`), per
    segment of `by:`. A result links the version, the run and the snapshots it judged; a fired
    one carries its alert. Whoever may read the model sees every result with its values, since
    a value a policy restricted for the training or scoring read was never stored; a table the
    caller may not read is not named. A task token sees no run identifiers and no alert, and
    may not filter by `run_id` (403).

    Needs `READ_TABLE` on the name. Answers 403 with one text whether or not the model exists,
    404 when the caller may read the name and no model has it, and 422 for `days` outside 1 to
    the kept period (`drift_days_out_of_range`), a `limit` outside 1 to 1,000 or a cursor this
    list did not issue.

    Parameters
    ----------
    env
        Environment name.
    path
        Dot-joined namespace path.
    name
        Model name.
    request
        The current request, for `LAKANA_HEALTH__RETENTION_DAYS`.
    version
        Only this version's results.
    kind
        Only `feature` or only `prediction` results.
    column
        Only this feature or prediction column.
    state
        Only results in this state.
    run_id
        Only this scoring run's results.
    days
        How far back, from 1 to `LAKANA_HEALTH__RETENTION_DAYS` (90 by default); 30 (or that
        period, if shorter) when absent.
    limit
        Most results returned (1 to 1,000).
    cursor
        The `next_cursor` of the previous page; send the same filters.
    principal
        The authenticated caller.
    service
        The model service for this request.

    Returns
    -------
    ModelDriftPage
        This page of results and the cursor of the next.

    Raises
    ------
    lakana_core.errors.PermissionDenied
        Mapped to 403, with one text whether or not the model exists, and for a task token
        that names a `run_id`.
    lakana_core.errors.NotFoundError
        Mapped to 404, if the caller may read the name and no model has it.
    lakana_core.errors.ValidationError
        Mapped to 422, for `days` outside its range or a cursor this list did not issue.
    """
    withhold = is_task_caller(principal)
    if withhold and run_id is not None:
        # Whether a page came back would tell a task token which runs scored the model.
        raise PermissionDenied(TASK_RUN_FILTER)
    keep = request.app.state.settings.health.retention_days
    if days is None:
        days = min(DRIFT_DEFAULT_DAYS, keep)
    elif not 1 <= days <= keep:
        raise ValidationError(
            f"days must be between 1 and {keep} (got {days}), the period the platform keeps "
            "model drift results (LAKANA_HEALTH__RETENTION_DAYS); ask for fewer days.",
            code="drift_days_out_of_range",
        )
    which = DriftFilter(
        since=service.drift_since(days),
        version=version,
        kind=kind,
        column=column,
        state=state,
        run_id=run_id,
    )
    page = service.list_drift(
        principal,
        artifact_ref(env, path, name),
        which,
        limit=limit,
        cursor=cursor,
        withhold_run=withhold,
    )
    return ModelDriftPage(
        items=[drift_out(view) for view in page.items], next_cursor=page.next_cursor
    )


@router.get(
    "/{name}/versions/{version}/profile",
    response_model=ModelProfileOut,
    responses=errors(403, 404),
)
def get_model_version_profile(
    env: str,
    path: str,
    name: str,
    version: str,
    principal: PrincipalRef = Depends(get_principal),
    service: MlModelService = Depends(get_model_service),
) -> ModelProfileOut:
    """Show a model version's training profile: what its features held when it was trained.

    The worker profiles each training set right after the training run, at the snapshots the
    run read, as the run's principal; the profile is frozen with the version, so it outlives
    those snapshots, and every scoring run's features are judged against it. Whoever may read
    the model sees it whole: a feature from a table a row filter or column mask restricted for
    the training read is profiled as counts only (`counts_only`), with no value. A version
    trained before profiles were kept answers `state: none`. Reading it needs what reading the
    version needs, and the answers are the same: `GET .../versions/{version}`.

    Parameters
    ----------
    env
        Environment name.
    path
        Dot-joined namespace path.
    name
        Model name.
    version
        The version's number, or ``current`` for the highest live one.
    principal
        The authenticated caller.
    service
        The model service for this request.

    Returns
    -------
    ModelProfileOut
        The profile, one entry per profiled training set.

    Raises
    ------
    lakana_core.errors.ValidationError
        Mapped to 422, as for the version itself; so are `PermissionDenied` (403) and
        `NotFoundError` (404).
    """
    number = parse_version(version, allow_current=True)
    return profile_out(service.training_profile(principal, artifact_ref(env, path, name), number))


@router.get(
    "/{name}/comparisons",
    response_model=ModelComparisonPage,
    responses=errors(403, 404, 503),
)
def list_model_comparisons(
    env: str,
    path: str,
    name: str,
    limit: int = Query(default=100, ge=1, le=1000),
    cursor: TableCursorParam = None,
    principal: PrincipalRef = Depends(get_principal),
    service: MlModelService = Depends(get_model_service),
    graph: GraphService = Depends(get_graph_service),
) -> ModelComparisonPage:
    """List the tables downstream of a model that hold a comparison of its predictions.

    A team compares Champion with Challenger with `lakana.compare`, and the groups of an A/B
    test with `lakana.compare_groups`, in an asset of its own that writes a table. This finds
    those tables by lineage and shape: it walks down from the model at most two assets, as the
    caller, through the catalog graph, and lists each table whose columns hold every output
    column of one of the two helpers (``metrics`` or ``groups``). The walk examines at most 50
    tables; `truncated` says when more lay downstream. Only tables the caller may read are
    listed or counted, and the walk does not go through what the caller may not see (it needs
    `READ_ENVIRONMENT` to cross an asset). No data is read: read a table's rows with a query.
    The model is checked before the walk: without `READ_TABLE` on its name the answer is 403,
    worded the same whether or not the model exists or anything lies downstream; a readable
    name that is no model's is 404, and a cursor this list did not issue is 422.

    Parameters
    ----------
    env
        Environment name.
    path
        Dot-joined namespace path.
    name
        Model name.
    limit
        Most tables returned (1 to 1,000).
    cursor
        The `next_cursor` of the previous page.
    principal
        The authenticated caller.
    service
        The model service for this request.
    graph
        The catalog graph for this request, which decides what the caller may see.

    Returns
    -------
    ModelComparisonPage
        This page of tables, by name, the cursor of the next, and whether the search was cut.

    Raises
    ------
    lakana_core.errors.PermissionDenied
        Mapped to 403 for a caller without `READ_TABLE`, the same text for a missing model.
    lakana_core.errors.NotFoundError
        Mapped to 404 when the caller may read the name and it names no model.
    lakana_core.errors.ValidationError
        Mapped to 422 for a cursor this list did not issue, or a table's or view's name.
    lakana_core.errors.GraphBusyError
        Mapped to 503 when the walk ran past the graph's time budget; try again later.
    """
    page = service.list_comparisons(
        principal, artifact_ref(env, path, name), graph, limit=limit, cursor=cursor
    )
    return ModelComparisonPage(
        items=[
            ModelComparisonOut(
                table=item.table, kind=item.kind, by=list(item.by), columns=list(item.columns)
            )
            for item in page.items
        ],
        next_cursor=page.next_cursor,
        truncated=page.truncated,
    )
