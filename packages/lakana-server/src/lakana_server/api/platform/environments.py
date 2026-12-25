"""The environments resource of the platform API."""

from __future__ import annotations

from datetime import datetime
from typing import cast

from fastapi import APIRouter, Depends, Query, Response

from lakana_core.auth import PrincipalRef
from lakana_core.catalog.orphaned_locations import DEFAULT_OLDER_THAN_DAYS
from lakana_core.catalog.service import CatalogService
from lakana_core.config import StorageConfig
from lakana_core.pagination import instant_key
from lakana_server.api.platform.listing import Page, Paging, get_paging
from lakana_server.api.platform.schemas import (
    EnvironmentCreate,
    EnvironmentOut,
    EnvironmentPatch,
    EnvironmentRetentionIn,
    EnvironmentStorageOut,
    EnvironmentStorageUpdate,
    EnvironmentUsageOut,
    OrphanedLocationsDeleteIn,
    OrphanedLocationsOut,
    RawClaimOut,
    RawEntryOut,
    RawPageOut,
)
from lakana_server.api.responses import errors
from lakana_server.api.routing import AuthenticateFirstRoute
from lakana_server.deps import get_catalog, get_principal

router = APIRouter(
    route_class=AuthenticateFirstRoute,
    prefix="/api/v1/environments",
    tags=["environments"],
    responses=errors(401),
)


@router.post("", response_model=EnvironmentOut, status_code=201, responses=errors(403, 409))
def create_environment(
    body: EnvironmentCreate,
    principal: PrincipalRef = Depends(get_principal),
    catalog: CatalogService = Depends(get_catalog),
) -> EnvironmentOut:
    """Create an environment.

    From the web interface it needs a passkey touch within the last 15 minutes (403
    `step_up_required`); a token never does.

    Needs `MANAGE_ENVIRONMENT` on the instance. Answers 409 when an environment of that name
    exists.

    Parameters
    ----------
    body
        The environment to create.
    principal
        The authenticated caller.
    catalog
        The catalog service for this request.

    Returns
    -------
    EnvironmentOut
        The created environment.

    Raises
    ------
    lakana_core.errors.AlreadyExistsError
        Mapped to 409 by `install_exception_handlers`.
    """
    env = catalog.create_environment(
        principal,
        name=body.name,
        storage=StorageConfig(
            scheme=body.storage.scheme, root=body.storage.root, options=body.storage.options
        ),
        is_protected=body.is_protected,
        properties=body.properties,
    )
    return EnvironmentOut.model_validate(env)


@router.get("/{name}/storage", response_model=EnvironmentStorageOut, responses=errors(403, 404))
def get_environment_storage(
    name: str,
    principal: PrincipalRef = Depends(get_principal),
    catalog: CatalogService = Depends(get_catalog),
) -> EnvironmentStorageOut:
    """Show an environment's storage: its root, its secret and the keys of its options.

    Never a value: an option can hold an inline credential, so the answer names only its key,
    which says what `PATCH /api/v1/environments/{name}/storage` with `options` would replace.
    Needs `MANAGE_ENVIRONMENT` on the instance, as changing the storage does. Answers 404 when
    there is no such environment, or it is deleted.

    Parameters
    ----------
    name
        Environment name.
    principal
        The authenticated caller; needs `MANAGE_ENVIRONMENT` on the instance.
    catalog
        The catalog service for this request.

    Returns
    -------
    EnvironmentStorageOut
        The root, the storage secret's name and the sorted option keys.

    Raises
    ------
    lakana_core.errors.NotFoundError
        Mapped to 404 by `install_exception_handlers`.
    """
    return EnvironmentStorageOut.model_validate(catalog.environment_storage(principal, name))


@router.patch("/{name}/storage", response_model=EnvironmentOut, responses=errors(403, 404))
def update_environment_storage(
    name: str,
    body: EnvironmentStorageUpdate,
    principal: PrincipalRef = Depends(get_principal),
    catalog: CatalogService = Depends(get_catalog),
) -> EnvironmentOut:
    """Change an environment's storage.

    From the web interface it needs a passkey touch within the last 15 minutes (403
    `step_up_required`); a token never does.

    Replaces the environment's storage options and the secret that holds its storage
    credential. Needs `MANAGE_ENVIRONMENT` on the instance; while the environment has a
    storage secret, changing the options also needs `MANAGE_SECRET` in it. Answers 404 when
    there is no such environment.

    Parameters
    ----------
    name
        Environment name.
    body
        The fields to update; each is left unchanged if omitted.
    principal
        The authenticated caller.
    catalog
        The catalog service for this request.

    Returns
    -------
    EnvironmentOut
        The updated environment.

    Raises
    ------
    lakana_core.errors.NotFoundError
        Mapped to 404 by `install_exception_handlers`.
    """
    env = catalog.update_environment_storage(
        principal, name, options=body.options, secret_ref=body.secret_ref
    )
    return EnvironmentOut.model_validate(env)


@router.patch("/{name}", response_model=EnvironmentOut, responses=errors(403, 404))
def set_environment_protection(
    name: str,
    body: EnvironmentPatch,
    principal: PrincipalRef = Depends(get_principal),
    catalog: CatalogService = Depends(get_catalog),
) -> EnvironmentOut:
    """Protect or unprotect an environment.

    From the web interface it needs a passkey touch within the last 15 minutes (403
    `step_up_required`); a token never does.

    Sets the environment's protected flag. A protected environment refuses changes that
    would lose data (deleting it, a retention that expires tables) until the flag is
    cleared. Needs `MANAGE_ENVIRONMENT` on the instance, and to clear the flag the `ADMIN` role
    while a retention there would let go of a table with a row filter or column mask that applies to
    the caller (403 `policy_applies_to_you`). Answers 404 when there is no such environment.

    Parameters
    ----------
    name
        Environment name.
    body
        The new `is_protected` value.
    principal
        The authenticated caller.
    catalog
        The catalog service for this request.

    Returns
    -------
    EnvironmentOut
        The updated environment.

    Raises
    ------
    lakana_core.errors.NotFoundError
        Mapped to 404 by `install_exception_handlers`.
    """
    env = catalog.set_environment_protection(principal, name, body.is_protected)
    return EnvironmentOut.model_validate(env)


@router.put("/{name}/retention", response_model=EnvironmentOut, responses=errors(403, 404))
def set_environment_retention(
    name: str,
    body: EnvironmentRetentionIn,
    principal: PrincipalRef = Depends(get_principal),
    catalog: CatalogService = Depends(get_catalog),
) -> EnvironmentOut:
    """Set the default retention of an environment's tables.

    Sets, or turns off, the retention of the environment's tables that set none of their
    own. Needs `MANAGE_ENVIRONMENT`, and the `ADMIN` role to set or shorten it while a row filter or
    column mask on one of those tables applies to the caller (403 `policy_applies_to_you`).
    Answers 404 when there is no such environment and 422
    when the days are out of range or the environment is protected.

    Parameters
    ----------
    name
        Environment name.
    body
        The days, or `null` for off.
    principal
        The authenticated caller; needs `MANAGE_ENVIRONMENT` on the environment.
    catalog
        The catalog service for this request.

    Returns
    -------
    EnvironmentOut
        The environment.

    Raises
    ------
    lakana_core.errors.NotFoundError
        Mapped to 404.
    lakana_core.errors.ValidationError
        Mapped to 422: days out of range, or a protected environment.
    """
    env = catalog.set_environment_retention(principal, name, body.days)
    return EnvironmentOut.model_validate(env)


@router.get("/{name}", response_model=EnvironmentOut, responses=errors(403, 404))
def get_environment(
    name: str,
    principal: PrincipalRef = Depends(get_principal),
    catalog: CatalogService = Depends(get_catalog),
) -> EnvironmentOut:
    """Show an environment.

    Needs `READ_ENVIRONMENT`. Answers 404 when there is no such environment.

    Parameters
    ----------
    name
        Environment name.
    principal
        The authenticated caller.
    catalog
        The catalog service for this request.

    Returns
    -------
    EnvironmentOut
        The environment.

    Raises
    ------
    lakana_core.errors.NotFoundError
        Mapped to 404 by `install_exception_handlers`.
    """
    return EnvironmentOut.model_validate(catalog.get_environment(principal, name))


@router.get("", response_model=Page[EnvironmentOut])
def list_environments(
    deleted: bool = False,
    paging: Paging = Depends(get_paging),
    principal: PrincipalRef = Depends(get_principal),
    catalog: CatalogService = Depends(get_catalog),
) -> Page[EnvironmentOut]:
    """List environments.

    Lists the environments the caller may read. With `deleted` set, lists instead the
    deleted environments whose files are not deleted yet, oldest deletion first, each with
    its `purge_after`. A caller who may read none gets an empty list.

    Parameters
    ----------
    deleted
        `true` lists the deleted environments whose files are not deleted yet, oldest
        deletion first, each with its `purge_after`, instead.
    paging
        The page size, and where in the list the page starts.
    principal
        The authenticated caller.
    catalog
        The catalog service for this request.

    Returns
    -------
    Page of EnvironmentOut
        Every environment the caller may read.

    Notes
    -----
    The list is filtered by `CatalogService.list_environments`.
    """
    if deleted:
        page = paging.cut(
            catalog.list_deleted_environments(principal),
            lambda env: (instant_key(cast("datetime", env.deleted_at)), str(env.id)),
        )
    else:
        page = paging.cut(
            catalog.list_environments(principal),
            lambda env: (instant_key(env.created_at), str(env.id)),
        )
    return Page(
        items=[EnvironmentOut.model_validate(env) for env in page.items],
        next_cursor=page.next_cursor,
    )


@router.delete("/{name}", status_code=204, responses=errors(403, 404, 409))
def delete_environment(
    name: str,
    purge: bool = False,
    principal: PrincipalRef = Depends(get_principal),
    catalog: CatalogService = Depends(get_catalog),
) -> None:
    """Delete an environment.

    Deletes the environment. Its tables can be restored until its `purge_after` time, which
    `GET /api/v1/environments?deleted=true` shows. Needs `MANAGE_ENVIRONMENT`, and the `ADMIN` role
    while a row filter or column mask in the environment applies to the caller (403
    `policy_applies_to_you`). Answers 404 when
    there is no such environment (or it is already deleted and `purge` is not set), 409 while a
    repository is still deployed in it and 422 when it is protected. With `purge`, a signed-in
    browser needs a passkey touch within the last 15 minutes (403 `step_up_required`, nothing
    deleted); a token is never asked.

    Parameters
    ----------
    name
        Environment name.
    purge
        `true` makes everything due at once: the worker's next clean-up deletes the tables'
        files and the environment cannot be restored. Also accepted for an environment that is
        already deleted.
    principal
        The authenticated caller; needs `MANAGE_ENVIRONMENT` on the environment.
    catalog
        The catalog service for this request.

    Raises
    ------
    lakana_core.errors.NotFoundError
        Mapped to 404 by `install_exception_handlers`; also for an environment already deleted
        without `purge`.
    lakana_core.errors.ConflictError
        A repository is still deployed; mapped to 409.
    lakana_core.errors.ValidationError
        The environment is protected; mapped to 422.
    lakana_core.errors.StepUpRequired
        `purge` from a browser whose last passkey touch is older than 15 minutes; mapped to 403.
    """
    catalog.delete_environment(principal, name, purge=purge)


@router.post("/{name}/restore", response_model=EnvironmentOut, responses=errors(403, 404, 409))
def restore_environment(
    name: str,
    principal: PrincipalRef = Depends(get_principal),
    catalog: CatalogService = Depends(get_catalog),
) -> EnvironmentOut:
    """Restore a deleted environment.

    Brings back an environment within its undo period, with the tables it dropped. Needs
    `MANAGE_ENVIRONMENT`. Answers 404 when there is no such environment and 409 when it is
    not deleted, its undo period has ended or the clean-up has started deleting its files.

    Parameters
    ----------
    name
        Environment name.
    principal
        The authenticated caller; needs `MANAGE_ENVIRONMENT` on the environment.
    catalog
        The catalog service for this request.

    Returns
    -------
    EnvironmentOut
        The restored environment.

    Raises
    ------
    lakana_core.errors.NotFoundError
        No environment of that name; mapped to 404.
    lakana_core.errors.ConflictError
        It is not deleted, its undo period has ended, or the clean-up has started deleting its
        files; mapped to 409.
    """
    return EnvironmentOut.model_validate(catalog.restore_environment(principal, name))


@router.post("/{name}/purge-rows", status_code=204, responses=errors(403, 404, 409))
def purge_environment_rows(
    name: str,
    principal: PrincipalRef = Depends(get_principal),
    catalog: CatalogService = Depends(get_catalog),
) -> Response:
    """Remove a deleted environment whose storage cannot be reached, rows only.

    From the web interface it needs a passkey touch within the last 15 minutes (403
    `step_up_required`); a token never does.

    Removes the environment from the catalog, with its records of dropped tables, and frees
    its name. Its files, if there are any, are not touched. Only for a deleted environment
    whose storage root is in a scheme Lakana never supported, which the worker's clean-up
    skips; a storage secret that cannot be used does not count. Needs `MANAGE_ENVIRONMENT` on
    the instance. Answers 404 when no environment has the name, and 409 when it is not deleted,
    its storage can still be reached, or its root contains `::` (releases before 0.18.0 wrote
    files to the part before it).

    Parameters
    ----------
    name
        Environment name.
    principal
        The authenticated caller; needs `MANAGE_ENVIRONMENT` on the instance.
    catalog
        The catalog service for this request.

    Returns
    -------
    Response
        204.

    Raises
    ------
    lakana_core.errors.NotFoundError
        No environment of that name; mapped to 404.
    lakana_core.errors.ConflictError
        It is not deleted, its storage can still be reached, or its root contains `::`
        (releases before 0.18.0 wrote files to the part before it); mapped to 409.
    """
    catalog.purge_environment_rows(principal, name)
    return Response(status_code=204)


@router.get("/{name}/usage", response_model=EnvironmentUsageOut, responses=errors(403, 404))
def environment_usage(
    name: str,
    principal: PrincipalRef = Depends(get_principal),
    catalog: CatalogService = Depends(get_catalog),
) -> EnvironmentUsageOut:
    """Show how much storage an environment uses.

    Reports the size of the environment's tables from the catalog, without reading storage.
    Needs `MANAGE_ENVIRONMENT`. Answers 404 when there is no such environment.

    Parameters
    ----------
    name
        Environment name.
    principal
        The authenticated caller; needs `MANAGE_ENVIRONMENT` on the environment.
    catalog
        The catalog service for this request.

    Returns
    -------
    EnvironmentUsageOut
        Its tables, dropped tables, artifacts and code archives, as the worker's housekeeping
        last measured them.

    Raises
    ------
    lakana_core.errors.NotFoundError
        No environment of that name; mapped to 404.
    """
    return EnvironmentUsageOut.model_validate(catalog.environment_usage(principal, name))


@router.get(
    "/{name}/orphaned-locations",
    response_model=OrphanedLocationsOut,
    responses=errors(403, 404, 502, 503),
)
def list_orphaned_locations(
    name: str,
    older_than_days: int = DEFAULT_OLDER_THAN_DAYS,
    principal: PrincipalRef = Depends(get_principal),
    catalog: CatalogService = Depends(get_catalog),
) -> OrphanedLocationsOut:
    """List table directories without a location record.

    Lists the directories that older releases left under the environment's storage with no
    table to own them. Deletes nothing. Needs `MANAGE_ENVIRONMENT` on the instance. Answers
    404 when there is no such environment, 422 when `older_than_days` is out of range, 502 when
    the environment's storage refused its credentials (fix them; asking again does not help),
    and 503 when the storage did not answer (ask again after `Retry-After`).

    Parameters
    ----------
    name
        Environment name; a deleted environment is accepted.
    older_than_days
        A directory with a file newer than this many days (1 to 3,650) is listed as recent.
    principal
        The authenticated caller; needs `MANAGE_ENVIRONMENT` on the instance.
    catalog
        The catalog service for this request.

    Returns
    -------
    OrphanedLocationsOut
        The directories found within the time limit.

    Raises
    ------
    lakana_core.errors.NotFoundError
        No environment of that name; mapped to 404.
    lakana_core.errors.ValidationError
        `older_than_days` out of range; mapped to 422.
    lakana_core.errors.StorageRefusedError
        The storage refused the environment's credentials; mapped to 502.
    lakana_core.errors.StorageUnavailableError
        The storage did not answer; mapped to 503.
    """
    found = catalog.find_orphaned_locations(principal, name, older_than_days=older_than_days)
    return OrphanedLocationsOut.model_validate(found)


@router.post(
    "/{name}/orphaned-locations/delete",
    response_model=OrphanedLocationsOut,
    responses=errors(403, 404, 502, 503),
)
def delete_orphaned_locations(
    name: str,
    body: OrphanedLocationsDeleteIn,
    principal: PrincipalRef = Depends(get_principal),
    catalog: CatalogService = Depends(get_catalog),
) -> OrphanedLocationsOut:
    """Delete table directories without a location record.

    From the web interface it needs a passkey touch within the last 15 minutes (403
    `step_up_required`); a token never does.

    Deletes the directories that older releases left under the environment's storage and
    whose files are older than `older_than_days`. Needs `MANAGE_ENVIRONMENT` on the
    instance. Answers 404 when there is no such environment, 422 when `older_than_days` is
    out of range, 502 when the environment's storage refused its credentials, and 503 when it
    did not answer; either comes before anything is deleted.

    Parameters
    ----------
    name
        Environment name; a deleted environment is accepted.
    body
        How old the newest file of a directory must be.
    principal
        The authenticated caller; needs `MANAGE_ENVIRONMENT` on the instance.
    catalog
        The catalog service for this request.

    Returns
    -------
    OrphanedLocationsOut
        Each directory, deleted or with the reason it was kept; `complete` is false when the
        time limit stopped the call, and the next call continues.

    Raises
    ------
    lakana_core.errors.NotFoundError
        No environment of that name; mapped to 404.
    lakana_core.errors.ValidationError
        `older_than_days` out of range; mapped to 422.
    lakana_core.errors.StorageRefusedError
        The storage refused the environment's credentials; mapped to 502.
    lakana_core.errors.StorageUnavailableError
        The storage did not answer; mapped to 503.
    lakana_core.errors.StepUpRequired
        From a browser whose last passkey touch is older than 15 minutes; mapped to 403.
    """
    report = catalog.delete_orphaned_locations(
        principal, name, older_than_days=body.older_than_days
    )
    return OrphanedLocationsOut.model_validate(report)


@router.get("/{env}/raw", response_model=RawPageOut, responses=errors(403, 404, 502, 503))
def list_raw(
    env: str,
    path: str = Query(
        default="raw", max_length=1024, description="The folder: raw, or a folder below it."
    ),
    paging: Paging = Depends(get_paging),
    principal: PrincipalRef = Depends(get_principal),
    catalog: CatalogService = Depends(get_catalog),
) -> RawPageOut:
    """List one folder of `raw/`, to choose the location of an external table.

    One level of one folder, one page at a time: its folders and files (with their sizes), in
    key order. An entry inside an external table's folder says so, and names the table when you
    may read it. Needs `CREATE_TABLE` on an existing namespace of the environment, the right to
    register an external table there; each folder read is recorded in the audit log
    (`ACTIVITY_VIEWED`, view `raw_files`), once per folder within
    `LAKANA_AUDIT__VIEW_WINDOW_MINUTES`. Answers 403 without that right, 404 when the
    environment does not exist, 422 for a path that is not `raw` or a folder below it (no `..`,
    no leading `/`), a cursor of another list, or a storage that is neither local nor S3 (it
    cannot list one page without reading the whole folder), 502 when the storage refused the
    environment's credentials and 503 when it did not answer or the read could not be recorded.

    Parameters
    ----------
    env
        Environment name.
    path
        The folder, such as ``raw/orders``.
    paging
        The page size, and where in the list the page starts.
    principal
        The authenticated caller.
    catalog
        The catalog service for this request.

    Returns
    -------
    RawPageOut
        The folder, its entries and the next cursor.
    """
    page = catalog.list_raw(principal, env, path=path, cursor=paging.cursor, limit=paging.limit)
    return RawPageOut(
        path=page.path,
        items=[
            RawEntryOut(
                name=item.name,
                kind=item.kind,
                size=item.size,
                claimed_by=RawClaimOut(table=item.claimed_by) if item.claimed else None,
            )
            for item in page.items
        ],
        next_cursor=paging.next(page.next_cursor),
    )
