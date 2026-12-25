"""Deploys, deployments, project versions and orphans of the platform API.

The server only queues and reads: the worker fetches, validates and records.
"""

from __future__ import annotations

import dataclasses
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request, Response

from lakana_core.auth import AuthorizationService, PrincipalRef
from lakana_core.errors import ValidationError
from lakana_core.models import DeployKind
from lakana_core.pagination import instant_key
from lakana_core.projects.deploys import (
    DEPLOY_SORTS,
    ORPHAN_SORTS,
    DeploymentView,
    DeployRunView,
    DeployService,
)
from lakana_core.projects.stored_credentials import StoredCredentialService
from lakana_core.runs.operator import deploy_actions, operator_rights_each
from lakana_server.api.platform.listing import (
    OneOf,
    OrderParam,
    Page,
    Paging,
    get_paging,
)
from lakana_server.api.platform.schemas import (
    AbTestChangeOut,
    DeployAccepted,
    DeployCreate,
    DeployCredentialOut,
    DeployJobStartOut,
    DeploymentOut,
    DeployOut,
    DeployPageOut,
    OrphanOut,
    OrphansOut,
    PointerMoveOut,
    ProjectVersionOut,
    RunAsIn,
    StoredCredentialListOut,
    StoredCredentialRotatedOut,
)
from lakana_server.api.responses import errors
from lakana_server.api.routing import AuthenticateFirstRoute
from lakana_server.deps import (
    get_deploy_service,
    get_grant_authorization,
    get_principal,
    get_stored_credential_service,
)

router = APIRouter(
    route_class=AuthenticateFirstRoute,
    prefix="/api/v1/environments/{env}",
    tags=["deploys"],
    responses=errors(401),
)
all_deploys_router = APIRouter(
    route_class=AuthenticateFirstRoute,
    prefix="/api/v1/deploys",
    tags=["deploys"],
    responses=errors(401),
)


def deploy_words(
    authz: AuthorizationService, principal: PrincipalRef, environments: Iterable[str]
) -> dict[str, tuple[str, ...]]:
    """Ask what the caller may do on the deploys of each environment, once.

    Parameters
    ----------
    authz
        The authorization service.
    principal
        The caller.
    environments
        The environments of the deploys to answer.

    Returns
    -------
    dict of str to tuple of str
        The deploy words per distinct environment.
    """
    rights = operator_rights_each(authz, principal, environments)
    return {name: deploy_actions(r) for name, r in rights.items()}


def _to_out(view: DeployRunView, actions: Sequence[str] = ()) -> DeployOut:
    """Build a response body.

    Parameters
    ----------
    view
        The run's view.
    actions
        The words of what the caller's rights allow on it (`lakana_core.runs.operator`).

    Returns
    -------
    DeployOut
        The body.
    """
    return DeployOut(
        id=view.id,
        environment=view.environment,
        repository=view.repository,
        kind=view.kind.value,
        status=view.status.value,
        requested_ref=view.requested_ref,
        resolved_sha=view.resolved_sha,
        commit_subject=view.commit_subject,
        rollback_to_project_version_id=view.rollback_to_job_version_id,
        error_message=view.error_message,
        diff=view.diff,
        project_version_id=view.job_version_id,
        principal_id=view.principal_id,
        submitted_by=view.submitted_by,
        created_at=view.created_at,
        started_at=view.started_at,
        finished_at=view.finished_at,
        hidden_adopted=view.hidden_adopted,
        checks=view.checks,
        warnings=view.warnings,
        waiting_for=None if view.waiting_for is None else view.waiting_for.to_json(),
        job_starts=[DeployJobStartOut(**dataclasses.asdict(start)) for start in view.job_starts],
        jobs=None if view.jobs is None else list(view.jobs),
        actions=list(actions),
        credentials=[
            DeployCredentialOut(path=c.path, line=c.line, rule=c.rule, excused=c.excused)
            for c in view.credentials
        ],
        pointer_moves=[
            PointerMoveOut(
                model=move.model,
                pointer=move.pointer,
                from_version=move.before,
                to_version=move.after,
                change=move.change,
            )
            for move in view.pointer_moves
        ],
        ab_test_changes=[
            AbTestChangeOut(
                model=change.model,
                test=change.test,
                change=change.change,
                before=None if change.before is None else dict(change.before),
                after=None if change.after is None else dict(change.after),
                moved_share=change.moved_share,
            )
            for change in view.ab_test_changes
        ],
    )


@router.post("/deploys", response_model=DeployAccepted, status_code=202, responses=errors(403, 404))
def create_deploy(
    env: str,
    body: DeployCreate,
    principal: PrincipalRef = Depends(get_principal),
    service: DeployService = Depends(get_deploy_service),
) -> DeployAccepted:
    """Queue a deploy, dry run or rollback.

    Queues the work for a worker and answers 202 with the deploy's id; poll it to see how it
    went. Needs `DEPLOY` on the environment. A CI token may queue only one deploy or dry run
    of its own repository and signed commit. Answers 404 when the environment or repository
    does not exist and 422 when the request is malformed or a rollback has no target.

    Parameters
    ----------
    env
        Environment name.
    body
        The request.
    principal
        The authenticated caller.
    service
        The deploy service.

    Returns
    -------
    DeployAccepted
        The queued run's id and status.
    """
    view = service.submit(
        principal,
        env,
        repository=body.repository,
        kind=DeployKind(body.kind),
        ref=body.ref,
        to_sha=body.to_sha,
        to_previous=body.to_previous,
    )
    return DeployAccepted(id=view.id, status=view.status.value)


@dataclass(frozen=True)
class DeployFilters:
    """What a list of deploys is narrowed to and sorted by.

    The two lists take the same ones: `get_deploy_filters` declares and documents them once.
    """

    repository: str | None
    sort: str | None
    order: str | None


def get_deploy_filters(
    repository: str | None = Query(default=None, max_length=255),
    sort: Annotated[str, OneOf(DEPLOY_SORTS)] | None = None,
    order: OrderParam = None,
) -> DeployFilters:
    """Read the filters and the sort of a list of deploys.

    Parameters
    ----------
    repository
        Only this repository's deploys.
    sort
        What the list is sorted by: `created` (the default), `status`, `kind`, `repository`
        or `who` (whoever asked; a deploy whose submitter was deleted last); deploys of one
        value come newest first.
    order
        `asc` or `desc`; by default `desc` for `created` (the newest first), `asc` for
        `status`.

    Returns
    -------
    DeployFilters
        What the client asked for, its lists of values flattened.
    """
    return DeployFilters(
        repository=repository,
        sort=sort,
        order=order,
    )


def _deploy_page(
    environment: str | None,
    filters: DeployFilters,
    paging: Paging,
    principal: PrincipalRef,
    service: DeployService,
    authz: AuthorizationService,
) -> DeployPageOut:
    """Answer one page of deploys: of one environment, or of every one the caller may read.

    Parameters
    ----------
    environment
        Only this environment, refused when the caller may not read it; `None` for every one.
    filters
        The filters and the sort.
    paging
        The page size, and where in the list the page starts.
    principal
        The authenticated caller.
    service
        The deploy service.
    authz
        The authorization service, asked what the caller may do on each row.

    Returns
    -------
    DeployPageOut
        The rows and the cursor of the next page.
    """
    views, next_cursor = service.list_all_deploys_page(
        principal,
        environment=environment,
        limit=paging.limit,
        cursor=paging.cursor,
        repository=filters.repository,
        sort=filters.sort,
        order=filters.order,
    )
    words = deploy_words(authz, principal, [view.environment for view in views])
    return DeployPageOut(
        items=[_to_out(view, words[view.environment]) for view in views],
        next_cursor=paging.next(next_cursor),
    )


@router.get("/deploys", response_model=DeployPageOut, responses=errors(403, 404))
def list_deploys(
    env: str,
    filters: DeployFilters = Depends(get_deploy_filters),
    paging: Paging = Depends(get_paging),
    principal: PrincipalRef = Depends(get_principal),
    service: DeployService = Depends(get_deploy_service),
    authz: AuthorizationService = Depends(get_grant_authorization),
) -> DeployPageOut:
    """List an environment's deploys.

    Lists the deploy history, newest first, one page at a time, or in the order `sort` and `order`
    ask for: deploys of one state come newest first. `next_cursor` is the `cursor` of the next page
    and `null` on the last; send the same `repository` and sort with every page. Needs
    `READ_ENVIRONMENT`. Answers 404 when the environment or repository does not exist and 422 for a
    `limit` outside 1 to 1,000, an unknown `sort` or `order`, or a `cursor` this server did not
    issue for this list in this order.

    Parameters
    ----------
    env
        Environment name.
    filters
        Which repository's deploys, and the sort: the same for one environment and for every one.
    paging
        The page size, and where in the list the page starts.
    principal
        The authenticated caller.
    service
        The deploy service.
    authz
        The authorization service, asked what the caller may do on each deploy.

    Returns
    -------
    DeployPageOut
        Newest first.
    """
    return _deploy_page(env, filters, paging, principal, service, authz)


@router.get("/deploys/{deploy_id}", response_model=DeployOut, responses=errors(403, 404))
def get_deploy(
    env: str,
    deploy_id: uuid.UUID,
    principal: PrincipalRef = Depends(get_principal),
    service: DeployService = Depends(get_deploy_service),
    authz: AuthorizationService = Depends(get_grant_authorization),
) -> DeployOut:
    """Show one deploy.

    Needs `DEPLOY` or `READ_ENVIRONMENT`. A CI token can see only the deploys it queued.
    Answers 404 when the deploy does not exist in the environment.

    Parameters
    ----------
    env
        Environment name.
    deploy_id
        The deploy's id, as returned when it was queued.
    principal
        The authenticated caller.
    service
        The deploy service.
    authz
        The authorization service, asked what the caller may do on each deploy.

    Returns
    -------
    DeployOut
        The run.
    """
    view = service.get(principal, env, deploy_id)
    return _to_out(view, deploy_words(authz, principal, [env])[env])


def _deployment_out(view: DeploymentView) -> DeploymentOut:
    """Build a deployment body.

    Parameters
    ----------
    view
        The deployment.

    Returns
    -------
    DeploymentOut
        The body.
    """
    return DeploymentOut(
        repository=view.repository,
        project_version_id=view.job_version_id,
        commit_sha=view.commit_sha,
        updated_at=view.updated_at,
        run_as=view.run_as,
    )


@router.get("/deployments", response_model=Page[DeploymentOut], responses=errors(403, 404))
def list_deployments(
    env: str,
    paging: Paging = Depends(get_paging),
    principal: PrincipalRef = Depends(get_principal),
    service: DeployService = Depends(get_deploy_service),
) -> Page[DeploymentOut]:
    """List what is deployed in an environment.

    Lists, per repository, the project version that is currently deployed. Needs
    `READ_ENVIRONMENT`. Answers 404 when the environment does not exist.

    Parameters
    ----------
    env
        Environment name.
    paging
        The page size, and where in the list the page starts.
    principal
        The authenticated caller.
    service
        The deploy service.

    Returns
    -------
    Page of DeploymentOut
        Sorted by repository.
    """
    page = paging.cut(service.deployments(principal, env), lambda row: (row.repository,))
    return Page(items=[_deployment_out(row) for row in page.items], next_cursor=page.next_cursor)


@router.put("/deployments/{repo}/run-as", response_model=DeploymentOut, responses=errors(403, 404))
def set_run_as(
    env: str,
    repo: str,
    body: RunAsIn,
    principal: PrincipalRef = Depends(get_principal),
    service: DeployService = Depends(get_deploy_service),
) -> DeploymentOut:
    """Set the service account a deployment runs as.

    From the web interface it needs a passkey touch within the last 15 minutes (403
    `step_up_required`); a token never does.

    Binds the service account whose rights the runs of this deployment use to write. Needs
    `MANAGE_ENVIRONMENT` on the environment, and the `ADMIN` role for a service account that is an
    administrator (403 `admin_binding_needs_admin`). Answers 404 when the environment, repository,
    deployment or service account does not exist (one message for a missing or non-service
    account) and 422 when the service account is deactivated.

    Parameters
    ----------
    env
        Environment name.
    repo
        Repository name.
    body
        The principal to bind.
    principal
        The authenticated caller.
    service
        The deploy service.

    Returns
    -------
    DeploymentOut
        The deployment with its binding.
    """
    return _deployment_out(service.set_run_as(principal, env, repo, body.principal))


@router.delete("/deployments/{repo}/run-as", status_code=204, responses=errors(403, 404))
def clear_run_as(
    env: str,
    repo: str,
    principal: PrincipalRef = Depends(get_principal),
    service: DeployService = Depends(get_deploy_service),
) -> None:
    """Remove the service account of a deployment.

    Removes the binding. Needs `MANAGE_ENVIRONMENT` on the environment. Answers 404 when the
    environment, repository or deployment does not exist.

    Parameters
    ----------
    env
        Environment name.
    repo
        Repository name.
    principal
        The authenticated caller.
    service
        The deploy service.
    """
    service.clear_run_as(principal, env, repo)


@router.delete("/deployments/{repo}", status_code=204, responses=errors(403, 404, 409))
def undeploy(
    env: str,
    repo: str,
    request: Request,
    expected_project_version_id: uuid.UUID | None = Query(default=None),
    principal: PrincipalRef = Depends(get_principal),
    service: DeployService = Depends(get_deploy_service),
) -> Response:
    """Remove a deployment.

    Removes the repository's deployment and its binding in the environment; the tables and
    data stay. Needs `DEPLOY` on the environment; a CI token is always refused. Answers 404
    when the environment, repository or deployment does not exist, and 409 while a run, or a
    deploy or rollback, of the repository is queued or running there, and when the deployment
    is not at `expected_project_version_id` (optional: the project version the caller saw).

    Parameters
    ----------
    env
        Environment name.
    repo
        Repository name.
    request
        The current request, to refuse a repeated `expected_project_version_id`.
    expected_project_version_id
        The project version the caller saw as current; omitted, whatever is current goes.
    principal
        The authenticated caller.
    service
        The deploy service.

    Returns
    -------
    Response
        204.

    Raises
    ------
    ValidationError
        If `expected_project_version_id` is sent more than once.
    """
    if len(request.query_params.getlist("expected_project_version_id")) > 1:
        raise ValidationError("expected_project_version_id must be sent at most once.")
    service.undeploy(principal, env, repo, expected_project_version_id=expected_project_version_id)
    return Response(status_code=204)


@router.get(
    "/project-versions/{project_version_id}",
    response_model=ProjectVersionOut,
    responses=errors(403, 404, 503),
)
def get_project_version(
    env: str,
    project_version_id: uuid.UUID,
    request: Request,
    sql: bool = Query(
        default=True,
        description="`false` leaves out every asset's and check's SQL and records nothing; "
        "each entry still says whether its SQL would be shown.",
    ),
    asset: str | None = Query(
        default=None,
        description="Only this asset's SQL (by table) is answered, and only its file is recorded.",
    ),
    check: str | None = Query(
        default=None,
        description="Only this check's SQL (by name) is answered, and only its file is recorded.",
    ),
    principal: PrincipalRef = Depends(get_principal),
    service: DeployService = Depends(get_deploy_service),
) -> ProjectVersionOut:
    """Show a project version.

    Shows the version's manifest, limited to what the caller may see. Needs
    `READ_ENVIRONMENT`. Answers 404 when the environment has no such project version.

    An asset's or check's SQL is the text of a project file, so it is shown only under the
    rule of a table's "Defined in" file: to a reader of every table the file uses, with no
    row filter or column mask on any of them, for a file that reads no raw path or connection
    and that Lakana recorded at deploy. Every asset and check carries `content_reason` and
    `content_message`: both `null` when its SQL is shown, otherwise `restricted`,
    `not_recorded`, `not_scanned` or `scan_incomplete` and the sentence that says what to do.
    Each file shown is recorded in the audit log (`SOURCE_VIEWED`); when that fails, the answer
    is 503 and shows nothing.

    To record only the sources someone opens, ask for less: `sql=false` leaves out every asset's
    and check's SQL and records nothing, and `asset` (a table) or `check` (a check's name) answers
    only that entry's SQL and records only its file. Every entry still carries `content_reason`,
    `content_message`, `hidden_credentials` and `credential_message`, as without them. More than
    one of `sql=false`, `asset` and `check`, or one of them sent twice, is a 422; an asset or
    check the version does not have is a 404. `deployed_by_name` names who first deployed the
    version, and is `null` once that principal is deleted.

    Every value that looks like a credential, in the SQL, in `config` (from `lakana.yaml`), in an
    asset's `metadata` and in a check's `description`, is shown as `••••`, as the deploy stored
    it; an entry's `hidden_credentials` and `credential_message` say how many and why, and
    `normalized_sql` is left out when its `sql` hides one. Of a version deployed before
    credentials were scanned, which the worker has not scanned yet, the SQL is `not_scanned` and
    each of those strings is `null`; when the worker's scan of the version ran out of time, the SQL
    it did not reach is `scan_incomplete`, which says to deploy the same commit again.

    Parameters
    ----------
    env
        Environment name.
    project_version_id
        The project version's id.
    request
        The request; its app holds the audit window.
    sql
        `False` asks for no SQL.
    asset
        The one asset, by table, whose SQL is asked for.
    check
        The one check, by name, whose SQL is asked for.
    principal
        The authenticated caller.
    service
        The deploy service.

    Returns
    -------
    ProjectVersionOut
        The project version.

    Raises
    ------
    ValidationError
        If more than one of `sql=false`, `asset` and `check` is sent, or one of them twice.
    """
    if any(len(request.query_params.getlist(name)) > 1 for name in ("sql", "asset", "check")):
        raise ValidationError("Send each of sql, asset and check at most once.")
    if (not sql) + (asset is not None) + (check is not None) > 1:
        raise ValidationError("Ask for at most one of sql=false, asset and check.")
    entry: tuple[Literal["asset", "check"], str] | None = None
    if asset is not None:
        entry = ("asset", asset)
    elif check is not None:
        entry = ("check", check)
    view = service.job_version(
        principal,
        env,
        project_version_id,
        window_minutes=request.app.state.settings.audit.view_window_minutes,
        sql=sql,
        entry=entry,
    )
    return ProjectVersionOut(
        id=view.id,
        environment=view.environment,
        repository=view.repository,
        commit_sha=view.commit_sha,
        code_uri=view.code_uri,
        code_sha256=view.code_sha256,
        deployed_by=view.deployed_by,
        created_at=view.created_at,
        manifest=view.manifest,
        deployed_by_name=view.deployed_by_name,
    )


@router.get("/orphans", response_model=OrphansOut, responses=errors(403, 404))
def list_orphans(
    env: str,
    paging: Paging = Depends(get_paging),
    sort: Annotated[str, OneOf(ORPHAN_SORTS)] | None = None,
    order: OrderParam = None,
    principal: PrincipalRef = Depends(get_principal),
    service: DeployService = Depends(get_deploy_service),
) -> OrphansOut:
    """List tables no project produces any more, one page at a time.

    Lists the tables that earlier project versions produced and the current ones do not,
    including dropped ones that can still be restored (`exists` is false), by repository or in
    the order `sort` and `order` ask for. Needs `READ_ENVIRONMENT`. Answers 404 when the
    environment does not exist and 422 for an unknown `sort` or `order`, or a cursor this list
    did not issue in this order.

    Parameters
    ----------
    env
        Environment name.
    paging
        The page size, and where in the list the page starts.
    sort
        What the list is sorted by: `repository` (the default, then the table), `name` (the
        table's name) or `kind`.
    order
        `asc` or `desc`; `asc` by default.
    principal
        The authenticated caller.
    service
        The deploy service.

    Returns
    -------
    OrphansOut
        Readable orphans and a hidden count.
    """
    report = service.orphans(
        principal, env, limit=paging.limit, cursor=paging.cursor, sort=sort, order=order
    )
    return OrphansOut(
        items=[
            OrphanOut(
                repository=o.repository,
                table=o.table,
                kind=o.kind,
                exists=o.exists,
                actions=list(o.actions),
            )
            for o in report.orphans
        ],
        hidden=report.hidden,
        next_cursor=paging.next(report.next_cursor),
    )


@router.get(
    "/stored-credentials",
    response_model=Page[StoredCredentialListOut],
    responses=errors(403, 404),
)
def list_stored_credentials(
    env: str,
    paging: Paging = Depends(get_paging),
    principal: PrincipalRef = Depends(get_principal),
    service: StoredCredentialService = Depends(get_stored_credential_service),
) -> Page[StoredCredentialListOut]:
    """List the lines of stored project versions that look like a credential, newest first.

    The scan of the versions deployed before credentials were scanned finds them; each is one
    line of one file of one repository, in every stored version that holds it, until someone
    marks it rotated. Never a value: the file, line, rule and commit. Needs
    `READ_ENVIRONMENT`. Answers 404 when the environment does not exist.

    Parameters
    ----------
    env
        Environment name.
    paging
        The page size, and where in the list the page starts.
    principal
        The authenticated caller.
    service
        The stored credential service.

    Returns
    -------
    Page of StoredCredentialListOut
        Stored versions' lines, grouped, the newest first.
    """
    page = paging.cut(
        service.groups(principal, env),
        lambda group: (instant_key(group.found_at), str(group.id)),
        descending=True,
    )
    return Page(
        items=[
            StoredCredentialListOut(
                id=str(group.id),
                repository=group.repository,
                path=group.path,
                line=group.line,
                rule=group.rule,
                commit=group.commit,
                project_version_id=group.project_version_id,
                versions=group.versions,
                found_at=group.found_at,
            )
            for group in page.items
        ],
        next_cursor=page.next_cursor,
    )


@router.post(
    "/stored-credentials/{credential_id}/rotated",
    response_model=StoredCredentialRotatedOut,
    responses=errors(403, 404),
)
def mark_stored_credential_rotated(
    env: str,
    credential_id: uuid.UUID,
    principal: PrincipalRef = Depends(get_principal),
    service: StoredCredentialService = Depends(get_stored_credential_service),
) -> StoredCredentialRotatedOut:
    """Say that a stored credential was rotated, so it is no longer listed.

    Marks every stored version's row of the same repository, file, line and rule, with who
    and when, and records `CREDENTIAL_ROTATED` in the audit log. A later scan that finds the
    line in another stored version lists it again. Rotate the credential where it was issued
    first: this changes nothing in storage. Needs `MANAGE_ENVIRONMENT`; a browser session whose
    last passkey touch is older than 15 minutes is asked for one first (403 `step_up_required`); a
    token never is. Answers 404 when the environment or the row does not exist there.

    Parameters
    ----------
    env
        Environment name.
    credential_id
        The `id` the list or Needs your attention gave.
    principal
        The authenticated caller.
    service
        The stored credential service.

    Returns
    -------
    StoredCredentialRotatedOut
        How many rows were marked.
    """
    return StoredCredentialRotatedOut(marked=service.mark_rotated(principal, env, credential_id))


@all_deploys_router.get("", response_model=DeployPageOut, responses=errors(403, 404))
def list_all_deploys(
    environment: str | None = Query(default=None, max_length=255),
    filters: DeployFilters = Depends(get_deploy_filters),
    paging: Paging = Depends(get_paging),
    principal: PrincipalRef = Depends(get_principal),
    service: DeployService = Depends(get_deploy_service),
    authz: AuthorizationService = Depends(get_grant_authorization),
) -> DeployPageOut:
    """List the deploys of every environment you may read.

    Without `environment`, lists the deploys of every environment where you hold `READ_ENVIRONMENT`,
    newest first, in one list. An environment you may not read is left out, so this is never a 403
    or a 404. With `environment`, it answers exactly what `GET /api/v1/environments/{env}/deploys`
    answers, with its 403 and 404, in this body. Each deploy names its `environment`; `jobs` is
    `null` here, read one deploy for it. Send `next_cursor` back as `cursor` with the same
    `repository` and sort for the next page; `sort` and `order` order the list as on the list of one
    environment, and a cursor of that list is refused with 422 here. Answers 404 when `repository`
    does not exist and 422 for a `limit` outside 1 to 1,000, an unknown `sort` or `order`, or a
    `cursor` this server did not issue for this list in this order.

    Parameters
    ----------
    environment
        Only this environment.
    filters
        Which repository's deploys, and the sort: the same for one environment and for every one.
    paging
        The page size, and where in the list the page starts.
    principal
        The authenticated caller.
    service
        The deploy service.
    authz
        The authorization service, asked what the caller may do on each deploy.

    Returns
    -------
    DeployPageOut
        The deploys and the cursor of the next page (`null` on the last).
    """
    return _deploy_page(environment, filters, paging, principal, service, authz)
