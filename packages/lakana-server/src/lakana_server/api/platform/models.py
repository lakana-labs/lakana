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

from fastapi import APIRouter, Depends, Query

from lakana_core.ab.read import AbTestHistoryEntry, AbTestStatus, AbTestView
from lakana_core.artifacts.service import ArtifactSource
from lakana_core.auth import PrincipalRef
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
    ModelFeatureOut,
    ModelInputOut,
    ModelOut,
    ModelPage,
    ModelPointerDetailOut,
    ModelPointerMoveOut,
    ModelPointerMovePage,
    ModelPointerOut,
    ModelPointerPage,
    ModelTrainingSetOut,
    ModelTrainingTableOut,
    ModelVersionOut,
    ModelVersionPage,
)
from lakana_server.api.responses import errors
from lakana_server.api.routing import AuthenticateFirstRoute
from lakana_server.deps import get_model_service, get_principal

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


def model_out(info: ModelInfo) -> ModelOut:
    """Map the service's view of a model to the response model.

    Parameters
    ----------
    info
        The model.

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
    responses=errors(403, 404, 409),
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

    After the version is stored, its params and metrics are appended to the model's tables
    ``<model>__params`` and ``<model>__metrics``; when that fails, the version is stored all the
    same and answers ``tracked: false``, and a repeated commit writes what is missing.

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
        Mapped to 403, if the caller may not write the name or is not the model's task.
    lakana_core.errors.ValidationError
        Mapped to 422, if the record or a source is refused.
    lakana_core.errors.NotFoundError
        Mapped to 404, if the model or a source does not exist.
    lakana_core.errors.ConflictError
        Mapped to 409, if the upload cannot be committed.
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
    limit
        Most models returned (1 to 1,000).
    cursor
        The `next_cursor` of the previous page; send the same `namespace`.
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
        Mapped to 422, if the namespace path is malformed or the cursor is not valid.
    """
    parsed = None if namespace is None else NamespacePath.from_parts(namespace.split("."))
    page = service.list_models(principal, env, parsed, limit=limit, cursor=cursor)
    return ModelPage(items=[model_out(info) for info in page.items], next_cursor=page.next_cursor)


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
    return model_out(service.get_model(principal, artifact_ref(env, path, name)))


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
