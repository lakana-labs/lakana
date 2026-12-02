"""Renaming a namespace or a table of the platform API.

Every other route names a namespace or table by its dotted path, which splits on every dot. A
rename names the old name by its parts, one string each, so that a name with a dot inside one
part, from before dots were refused, can be renamed: no query can name such a table until
it is (`lakana_core.catalog.legacy_names`). The new name follows the rules of a new name.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from lakana_core.auth import PrincipalRef
from lakana_core.catalog.service import CatalogService
from lakana_core.identifiers import NamespacePath, TableRef
from lakana_server.api.platform.schemas import NamespaceRenameIn, RenamedOut, TableRenameIn
from lakana_server.api.responses import errors
from lakana_server.api.routing import AuthenticateFirstRoute
from lakana_server.deps import get_catalog, get_principal, with_break_glass

router = APIRouter(
    route_class=AuthenticateFirstRoute,
    prefix="/api/v1/environments/{env}",
    tags=["namespaces"],
    responses=errors(401),
)


@router.post("/namespace-renames", response_model=RenamedOut, responses=errors(403, 404, 409))
def rename_namespace(
    env: str,
    body: NamespaceRenameIn,
    principal: PrincipalRef = Depends(get_principal),
    catalog: CatalogService = Depends(get_catalog),
) -> RenamedOut:
    """Rename a namespace's last part, with everything below it.

    Its child namespaces, tables, views and artifacts move with it, and no data moves. Grants,
    row filters and column masks of its tables stay bound to the tables; grants on the
    namespace and below it move to the new path. Needs `MANAGE_ENVIRONMENT`. Answers 404 when
    no namespace has this path or lies below it, 409 when the new path is taken or a deployed
    project builds a table below it, and 422 when the new name breaks the rules of a new name.

    Parameters
    ----------
    env
        Environment name.
    body
        The namespace's parts and its new last part.
    principal
        The authenticated caller.
    catalog
        The catalog service for this request.

    Returns
    -------
    RenamedOut
        The new dotted path.
    """
    renamed = catalog.rename_namespace(
        with_break_glass(principal, body.break_glass_reason),
        env,
        NamespacePath.from_parts(body.path, allow_dots=True),
        body.new_name,
    )
    return RenamedOut(environment=env, name=str(renamed))


@router.post("/table-renames", response_model=RenamedOut, responses=errors(403, 404, 409))
def rename_table(
    env: str,
    body: TableRenameIn,
    principal: PrincipalRef = Depends(get_principal),
    catalog: CatalogService = Depends(get_catalog),
) -> RenamedOut:
    """Rename a table, view or external table in its namespace.

    No data moves; its grants, row filters, column masks and history stay with it. Needs
    `DROP_TABLE` on the table and `CREATE_TABLE` on the new name. Answers 404 when it does not
    exist or is an artifact, 409 when the new name is taken or a deployed project builds the
    table or declares the new name (rename it in git instead), and 422 when the new name
    breaks the rules of a new name.

    Parameters
    ----------
    env
        Environment name.
    body
        The table's namespace parts, its name and its new name.
    principal
        The authenticated caller.
    catalog
        The catalog service for this request.

    Returns
    -------
    RenamedOut
        The new dotted name.
    """
    renamed = catalog.rename_in_place(
        with_break_glass(principal, body.break_glass_reason),
        TableRef(env, NamespacePath.from_parts(body.namespace, allow_dots=True), body.name),
        body.new_name,
    )
    return RenamedOut(environment=env, name=renamed.dotted())
