"""The row-filters resource of the platform API.

A filter's `namespace` is dot-joined (`gold.sales`) in requests and answers; this
module converts it to and from the form the database stores, like `grants.py`.
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from lakana_core.auth import PrincipalRef
from lakana_core.models import RowFilter
from lakana_core.policy.row_filters import RowFilterService
from lakana_core.policy.shown import ROW_FILTER_SORTS, ShownPolicy
from lakana_server.api.platform.listing import (
    OneOf,
    OrderParam,
    Page,
    Paging,
    get_paging,
)
from lakana_server.api.platform.namespace_forms import dotted_namespace, joined_namespace
from lakana_server.api.platform.schemas import RowFilterCreate, RowFilterOut
from lakana_server.api.platform.subjects import SubjectNames, subject_names
from lakana_server.api.responses import errors
from lakana_server.api.routing import AuthenticateFirstRoute
from lakana_server.deps import (
    check_statement,
    get_managed_write_principal,
    get_principal,
    get_row_filter_service,
    get_session,
)

router = APIRouter(
    route_class=AuthenticateFirstRoute,
    prefix="/api/v1/row-filters",
    tags=["row-filters"],
    responses=errors(401),
)


def _to_out(row: RowFilter, shown: ShownPolicy, names: SubjectNames) -> RowFilterOut:
    """Build a response body from a RowFilter row.

    Parameters
    ----------
    row
        The row to convert.
    shown
        How a listing shows the filter: its expression in the table's current column names, and
        whether the filter is bound.
    names
        The names of the row's principal or group.

    Returns
    -------
    RowFilterOut
        The response body, with `namespace` converted to its dotted form.
    """
    return RowFilterOut(
        id=row.id,
        principal_id=row.principal_id,
        group_id=row.group_id,
        environment=row.environment,
        namespace=dotted_namespace(row.namespace),
        table=row.table,
        expression=shown.expression,
        created_by=row.created_by,
        created_at=row.created_at,
        bound=shown.bound,
        principal=names.principal(row.principal_id),
        group=names.group(row.group_id),
    )


@router.post("", response_model=RowFilterOut, status_code=201, responses=errors(403, 404, 409))
def create_row_filter(
    body: RowFilterCreate,
    request: Request,
    principal: PrincipalRef = Depends(get_managed_write_principal),
    service: RowFilterService = Depends(get_row_filter_service),
    session: Session = Depends(get_session),
) -> RowFilterOut:
    """Create a row filter.

    From the web interface it needs a passkey touch within the last 15 minutes (403
    `step_up_required`); a token never does.

    Answers 409 when an access file manages the scope; `override_managed` with
    `override_reason` overrides it (ADMIN on the instance; audited).

    Restricts which rows of a table a principal or group sees, by a SQL condition. The
    filter binds to the table, not its name. Needs `MANAGE_POLICY` on the instance. Answers
    404 when the principal, group or table does not exist and 422 for a condition that is
    not valid or is longer than the server's statement limit.

    Parameters
    ----------
    body
        The row filter to create.
    request
        The request, used to reach the statement length limit.
    principal
        The authenticated caller.
    service
        The row filter service for this request.
    session
        The request's database session, to name the people and groups the answer is for.

    Returns
    -------
    RowFilterOut
        The created row filter.

    Raises
    ------
    lakana_core.errors.ValidationError
        Mapped to 422 by `install_exception_handlers`, including for an expression longer than
        `LAKANA_QUERY_LIMITS__MAX_STATEMENT_CHARS`.
    lakana_core.errors.NotFoundError
        Mapped to 404.
    """
    check_statement(request, body.expression, "The row-filter expression")
    created = service.create(
        principal,
        principal=body.principal,
        group=body.group,
        environment=body.environment,
        namespace=joined_namespace(body.namespace),
        table=body.table,
        expression=body.expression,
    )
    return _to_out(
        created,
        service.shown(principal, [created])[created.id],
        subject_names(session, [created]),
    )


@router.get("", response_model=Page[RowFilterOut], responses=errors(403, 404))
def list_row_filters(
    principal_name: str | None = None,
    group_name: str | None = None,
    environment: str | None = None,
    namespace: str | None = None,
    table: str | None = None,
    paging: Paging = Depends(get_paging),
    sort: Annotated[str, OneOf(ROW_FILTER_SORTS)] | None = None,
    order: OrderParam = None,
    principal: PrincipalRef = Depends(get_principal),
    service: RowFilterService = Depends(get_row_filter_service),
    session: Session = Depends(get_session),
) -> Page[RowFilterOut]:
    """List row filters.

    Lists the active row filters, newest first, or in the order `sort` and `order` ask for. Every
    filter is optional, and they combine: `principal_name` or `group_name` (not both) for whom a row
    filter is made to, and `environment`, with `namespace` and then `table`, for where it applies
    (`namespace` needs `environment`, and `table` needs `namespace`; 422 otherwise). Needs
    `MANAGE_POLICY` on the instance. Answers 404 when no principal or group has the name given.
    `next_cursor` is the `cursor` of the next page and `null` on the last. Answers 422 for an
    unknown `sort` or `order`, or a cursor this list did not issue in this order; send the same sort
    with every page.

    Parameters
    ----------
    principal_name
        Only the row filters made to this principal.
    group_name
        Only the row filters made to this group.
    environment
        Only the row filters in this environment.
    namespace
        Only the row filters on tables of this dot-joined namespace.
    table
        Only the row filters on this table.
    paging
        The page size, and where in the list the page starts.
    sort
        What the list is sorted by: `created` (the default), `who` or `on`.
    order
        `asc` or `desc`; by default `desc` for `created`, `asc` for the others.
    principal
        The authenticated caller.
    service
        The row filter service for this request.
    session
        The request's database session, to name the people and groups the answer is for.

    Returns
    -------
    Page of RowFilterOut
        The matching row filters.
    """
    page = service.list_page(
        principal,
        principal_name=principal_name,
        group_name=group_name,
        environment=environment,
        namespace=None if namespace is None else joined_namespace(namespace),
        table=table,
        limit=paging.limit,
        cursor=paging.cursor,
        sort=sort,
        order=order,
    )
    shown = service.shown(principal, page.items)
    names = subject_names(session, page.items)
    return Page(
        items=[_to_out(row, shown[row.id], names) for row in page.items],
        next_cursor=paging.next(page.next_cursor),
    )


@router.delete("/{row_filter_id}", status_code=204, responses=errors(403, 404, 409))
def revoke_row_filter(
    row_filter_id: uuid.UUID,
    principal: PrincipalRef = Depends(get_managed_write_principal),
    service: RowFilterService = Depends(get_row_filter_service),
) -> None:
    """Revoke a row filter.

    From the web interface it needs a passkey touch within the last 15 minutes (403
    `step_up_required`); a token never does.

    Answers 409 when an access file manages the scope; `override_managed` with
    `override_reason` overrides it (ADMIN on the instance; audited).

    Needs `MANAGE_POLICY` on the instance, and the `ADMIN` role for a row filter that applies to
    the caller (403 `policy_applies_to_you`). Answers 404 when there is no such row filter.

    Parameters
    ----------
    row_filter_id
        The row filter's id.
    principal
        The authenticated caller.
    service
        The row filter service for this request.

    Raises
    ------
    lakana_core.errors.NotFoundError
        Mapped to 404 by `install_exception_handlers`.
    """
    service.revoke(principal, row_filter_id)
