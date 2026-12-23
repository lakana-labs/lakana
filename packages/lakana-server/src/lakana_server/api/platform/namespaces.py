"""The namespaces resource of the platform API.

Paths here are dot-joined for human readability (`gold.sales`), converted to
and from `NamespacePath` at this boundary. The Iceberg router uses a
different, spec-mandated encoding for the same underlying value.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from lakana_core.auth import PrincipalRef
from lakana_core.catalog.service import CatalogService
from lakana_core.identifiers import NamespacePath
from lakana_server.api.platform.catalog import _no_nul
from lakana_server.api.platform.listing import (
    Page,
    Paging,
    get_paging,
)
from lakana_server.api.platform.schemas import NamespaceCreate, NamespaceOut
from lakana_server.api.responses import errors
from lakana_server.api.routing import AuthenticateFirstRoute
from lakana_server.deps import get_catalog, get_principal, get_write_principal, with_break_glass

router = APIRouter(
    route_class=AuthenticateFirstRoute,
    prefix="/api/v1/environments/{env}/namespaces",
    tags=["namespaces"],
    responses=errors(401),
)


def _to_out(path: NamespacePath, properties: dict[str, str]) -> NamespaceOut:
    """Build a response body from a path and its properties.

    Parameters
    ----------
    path
        The namespace path.
    properties
        Its properties.

    Returns
    -------
    NamespaceOut
        The dot-joined response body.
    """
    return NamespaceOut(path=".".join(path.parts), properties=properties)


@router.post("", response_model=NamespaceOut, status_code=201, responses=errors(403, 404, 409))
def create_namespace(
    env: str,
    body: NamespaceCreate,
    principal: PrincipalRef = Depends(get_principal),
    catalog: CatalogService = Depends(get_catalog),
) -> NamespaceOut:
    """Create a namespace.

    Needs `CREATE_NAMESPACE`. Answers 404 when the environment does not exist and 409 when
    the namespace exists.

    Parameters
    ----------
    env
        Environment name.
    body
        The namespace to create.
    principal
        The authenticated caller.
    catalog
        The catalog service for this request.

    Returns
    -------
    NamespaceOut
        The created namespace.

    Raises
    ------
    lakana_core.errors.AlreadyExistsError
        Mapped to 409 by `install_exception_handlers` if the namespace
        already exists.
    """
    path = NamespacePath.from_parts(body.path.split("."))
    ns = catalog.create_namespace(
        with_break_glass(principal, body.break_glass_reason), env, path, body.properties
    )
    return _to_out(path, ns.properties)


@router.get("/{path}", response_model=NamespaceOut, responses=errors(403, 404))
def get_namespace(
    env: str,
    path: str,
    principal: PrincipalRef = Depends(get_principal),
    catalog: CatalogService = Depends(get_catalog),
) -> NamespaceOut:
    """Show a namespace.

    The namespace is named by its dotted path. Needs `READ_NAMESPACE`. Answers 404 when it
    does not exist.

    Parameters
    ----------
    env
        Environment name.
    path
        Dot-joined namespace path.
    principal
        The authenticated caller.
    catalog
        The catalog service for this request.

    Returns
    -------
    NamespaceOut
        The namespace.

    Raises
    ------
    lakana_core.errors.NotFoundError
        Mapped to 404 by `install_exception_handlers`.
    """
    parsed = NamespacePath.from_parts(path.split("."))
    ns = catalog.load_namespace(principal, env, parsed)
    return _to_out(parsed, ns.properties)


@router.get("", response_model=Page[NamespaceOut], responses=errors(403, 404))
def list_namespaces(
    env: str,
    parent: str | None = Query(default=None, max_length=255),
    depth: int | None = Query(default=None),
    paging: Paging = Depends(get_paging),
    principal: PrincipalRef = Depends(get_principal),
    catalog: CatalogService = Depends(get_catalog),
) -> Page[NamespaceOut]:
    """List the namespaces of an environment.

    Lists the namespaces of the environment at every depth, not only the top level, in the order of
    their path parts. Needs `READ_NAMESPACE` on the environment; a namespace the caller may not
    read, such as one outside a task token's scope, is left out. Answers 404 when the environment
    does not exist and 422 for a `depth` other than 1 or a cursor this list did not issue.
    `next_cursor` is the `cursor` of the next page and `null` on the last.

    Parameters
    ----------
    env
        Environment name.
    parent
        Dot-joined path; only the namespaces below it, at every depth (the parent itself is
        left out).
    depth
        ``1`` keeps only the direct children of `parent`, or the top-level namespaces without
        one.
    paging
        The page size, and where in the list the page starts.
    principal
        The authenticated caller.
    catalog
        The catalog service for this request.

    Returns
    -------
    Page of NamespaceOut
        The namespaces of this page that the caller may read, each with its own properties.
    """
    _no_nul("parent", parent)
    page = catalog.list_namespace_page(
        principal,
        env,
        NamespacePath.from_parts(parent.split(".")) if parent else None,
        depth=depth,
        limit=paging.limit,
        cursor=paging.cursor,
    )
    return Page(
        items=[_to_out(path, namespace.properties) for path, namespace in page.items],
        next_cursor=paging.next(page.next_cursor),
    )


@router.delete("/{path}", status_code=204, responses=errors(403, 404, 409))
def drop_namespace(
    env: str,
    path: str,
    principal: PrincipalRef = Depends(get_write_principal),
    catalog: CatalogService = Depends(get_catalog),
) -> None:
    """Drop a namespace.

    From the web interface it needs a passkey touch within the last 15 minutes (403
    `step_up_required`); a token never does.

    Needs `DROP_NAMESPACE`. Answers 404 when the namespace does not exist and 409 while it
    still holds tables or child namespaces.

    Parameters
    ----------
    env
        Environment name.
    path
        Dot-joined namespace path.
    principal
        The authenticated caller, with any `?break_glass_reason=` attached.
    catalog
        The catalog service for this request.

    Raises
    ------
    lakana_core.errors.StepUpRequired
        Mapped to 403 when a browser session's last passkey touch is over 15 minutes old.
    lakana_core.errors.NotFoundError
        Mapped to 404: the namespace does not exist.
    lakana_core.errors.ConflictError
        Mapped to 409 while the namespace holds tables, artifacts or child namespaces.
    """
    catalog.drop_namespace(principal, env, NamespacePath.from_parts(path.split(".")))
