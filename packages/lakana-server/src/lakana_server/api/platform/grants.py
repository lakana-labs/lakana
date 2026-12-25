"""The grants resource of the platform API.

`namespace` crosses this boundary dot-joined (`gold.sales`), converted to
and from the unit-separator storage form here — matching
`namespaces.py`'s existing convention for the same underlying value.
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from lakana_core.auth import Action, PrincipalRef, Securable, SecurableKind
from lakana_core.grants.admin import ineffective_note
from lakana_core.grants.explain import PermissionReport
from lakana_core.grants.roles import Role
from lakana_core.grants.service import GRANT_SORTS, GrantService, scope_filter
from lakana_core.models import Grant
from lakana_core.pagination import parse_choices
from lakana_server.api.platform.listing import (
    OneOf,
    OrderParam,
    Page,
    Paging,
    get_paging,
)
from lakana_server.api.platform.namespace_forms import dotted_namespace, joined_namespace
from lakana_server.api.platform.schemas import (
    GrantCreate,
    GrantOut,
    PermissionOut,
    PermissionsOut,
    ScopeOut,
    ViaOut,
)
from lakana_server.api.platform.subjects import SubjectNames, subject_names
from lakana_server.api.responses import errors
from lakana_server.api.routing import AuthenticateFirstRoute
from lakana_server.deps import (
    get_grant_service,
    get_managed_write_principal,
    get_principal,
    get_session,
)

router = APIRouter(
    route_class=AuthenticateFirstRoute,
    prefix="/api/v1/grants",
    tags=["grants"],
    responses=errors(401),
)


def _to_out(grant: Grant, names: SubjectNames) -> GrantOut:
    """Build a response body from a Grant row.

    Parameters
    ----------
    grant
        The row to convert.
    names
        The names of the grant's principal or group.

    Returns
    -------
    GrantOut
        The response body, with `namespace` converted to its dotted form.
    """
    return GrantOut(
        id=grant.id,
        principal_id=grant.principal_id,
        group_id=grant.group_id,
        role=grant.role,
        action=grant.action,
        kind=grant.kind,
        environment=grant.environment,
        namespace=dotted_namespace(grant.namespace),
        table=grant.table,
        granted_by=grant.granted_by,
        granted_at=grant.granted_at,
        note=ineffective_note(grant.action),
        principal=names.principal(grant.principal_id),
        group=names.group(grant.group_id),
    )


@router.post("", response_model=GrantOut, status_code=201, responses=errors(403, 404, 409))
def create_grant(
    body: GrantCreate,
    principal: PrincipalRef = Depends(get_managed_write_principal),
    service: GrantService = Depends(get_grant_service),
    session: Session = Depends(get_session),
) -> GrantOut:
    """Grant a role or an action.

    From the web interface it needs a passkey touch within the last 15 minutes (403
    `step_up_required`); a token never does.

    Answers 409 when an access file manages the scope; `override_managed` with
    `override_reason` overrides it (ADMIN on the instance; audited). Answers 409 too, creating
    nothing, when the principal or group already holds the same role or action on the same
    object; the message names that grant's id.

    Gives a principal or a group a role or a single action on the instance, an environment,
    a namespace or a table. Needs the `ADMIN` role on the instance. Answers 404 when the
    principal, group or object does not exist and 422 when the grant is not valid for that
    object.

    Parameters
    ----------
    body
        The grant to create.
    principal
        The authenticated caller.
    service
        The grant service for this request.
    session
        The request's database session, to name the people and groups the answer is for.

    Returns
    -------
    GrantOut
        The created grant.

    Raises
    ------
    lakana_core.errors.ValidationError
        Mapped to 422 by `install_exception_handlers`.
    lakana_core.errors.NotFoundError
        Mapped to 404.
    lakana_core.errors.AlreadyExistsError
        Mapped to 409, when the same grant is in force.
    """
    created = service.grant(
        principal,
        principal=body.principal,
        group=body.group,
        role=body.role,
        action=body.action,
        kind=body.kind,
        environment=body.environment,
        namespace=joined_namespace(body.namespace),
        table=body.table,
    )
    return _to_out(created, subject_names(session, [created]))


@router.get("", response_model=Page[GrantOut], responses=errors(403, 404))
def list_grants(
    principal_name: str | None = Query(default=None, max_length=255),
    group_name: str | None = Query(default=None, max_length=255),
    action: str | None = Query(default=None, max_length=64),
    role: str | None = Query(default=None, max_length=32),
    environment: str | None = Query(default=None, max_length=255),
    namespace: str | None = Query(default=None, max_length=1024),
    table: str | None = Query(default=None, max_length=255),
    kind: str | None = Query(default=None, max_length=32),
    paging: Paging = Depends(get_paging),
    sort: Annotated[str, OneOf(GRANT_SORTS)] | None = None,
    order: OrderParam = None,
    principal: PrincipalRef = Depends(get_principal),
    service: GrantService = Depends(get_grant_service),
    session: Session = Depends(get_session),
) -> Page[GrantOut]:
    """List grants.

    Lists the active grants, newest first, or in the order `sort` and `order` ask for. Every filter
    is optional and narrows the list, except that `principal_name` and `group_name` exclude each
    other, and so do `role` and `action` (422 when both are given). The object filter matches
    exactly: `table` with `namespace` and `environment` lists the grants on that table, `namespace`
    with `environment` those on the namespace, `environment` alone those on the environment. `kind`
    lists the grants on every object of one kind, in any letter case: `INSTANCE` those on the whole
    instance, which apply to everything in it; with an object filter it must be that object's kind
    (422 otherwise). Needs the `ADMIN` role on the instance. Answers 404 when no principal or group
    has the name given. `next_cursor` is the `cursor` of the next page and `null` on the last.
    Answers 422 for an unknown `sort` or `order`, or a cursor this list did not issue in this order;
    send the same sort with every page.

    Parameters
    ----------
    principal_name
        Only grants made to this principal.
    group_name
        Only grants made to this group.
    action
        Only grants that give this action (in any letter case): the action, or a role that
        carries it.
    role
        Only grants of exactly this role (in any letter case).
    environment
        The environment of the object filter.
    namespace
        The dot-joined namespace of the object filter.
    table
        The table of the object filter.
    kind
        Only grants on objects of this kind: `INSTANCE`, `ENVIRONMENT`, `NAMESPACE` or `TABLE`.
    paging
        The page size, and where in the list the page starts.
    sort
        What the list is sorted by: `granted` (the default), `who`, `what` or `on`.
    order
        `asc` or `desc`; by default `desc` for `granted`, `asc` for the others.
    principal
        The authenticated caller.
    service
        The grant service for this request.
    session
        The request's database session, to name the people and groups the answer is for.

    Returns
    -------
    Page of GrantOut
        The matching grants.
    """
    actions = parse_choices("action", [action], Action, any_case=True) if action else ()
    roles = parse_choices("role", [role], Role, any_case=True) if role else ()
    kinds = parse_choices("kind", [kind], SecurableKind, any_case=True) if kind else ()
    page = service.list_grants(
        principal,
        principal_name=principal_name,
        group_name=group_name,
        action=actions[0] if actions else None,
        role=roles[0] if roles else None,
        scope=scope_filter(environment, namespace, table),
        kind=kinds[0] if kinds else None,
        limit=paging.limit,
        cursor=paging.cursor,
        sort=sort,
        order=order,
    )
    names = subject_names(session, page.items)
    return Page(
        items=[_to_out(row, names) for row in page.items], next_cursor=paging.next(page.next_cursor)
    )


def scope_out(securable: Securable) -> ScopeOut:
    """Write an object for a response, its namespace dot-joined.

    Parameters
    ----------
    securable
        The object.

    Returns
    -------
    ScopeOut
        Its kind and names.
    """
    return ScopeOut(
        kind=securable.kind,
        environment=securable.environment,
        namespace=".".join(securable.namespace.parts) if securable.namespace is not None else None,
        table=securable.table,
    )


def permissions_out(report: PermissionReport, next_cursor: str | None) -> PermissionsOut:
    """Build the response body of an explanation.

    Parameters
    ----------
    report
        The explanation, with the actions of one page.
    next_cursor
        The cursor of the next page, or `None` on the last.

    Returns
    -------
    PermissionsOut
        The same, with every object written by `scope_out`.
    """
    return PermissionsOut(
        principal=report.principal,
        active=report.active,
        scope=scope_out(report.scope),
        items=[
            PermissionOut(
                action=p.action,
                allowed=p.allowed,
                via=[
                    ViaOut(
                        kind=v.kind,
                        grant_id=v.grant_id,
                        group=v.group,
                        role=v.role,
                        scope=scope_out(v.scope),
                    )
                    for v in p.via
                ],
                reason=p.reason,
            )
            for p in report.permissions
        ],
        next_cursor=next_cursor,
        note=report.note,
    )


@router.delete("/{grant_id}", status_code=204, responses=errors(403, 404, 409))
def revoke_grant(
    grant_id: uuid.UUID,
    principal: PrincipalRef = Depends(get_managed_write_principal),
    service: GrantService = Depends(get_grant_service),
) -> None:
    """Revoke a grant.

    From the web interface it needs a passkey touch within the last 15 minutes (403
    `step_up_required`); a token never does.

    Answers 409 when an access file manages the scope; `override_managed` with
    `override_reason` overrides it (ADMIN on the instance; audited).

    Needs the `ADMIN` role on the instance. Answers 404 when there is no such grant and 409
    when revoking it would leave the instance without an active administrator.

    Parameters
    ----------
    grant_id
        The grant's id.
    principal
        The authenticated caller.
    service
        The grant service for this request.

    Raises
    ------
    lakana_core.errors.NotFoundError
        Mapped to 404 by `install_exception_handlers`.
    lakana_core.errors.ConflictError
        Mapped to 409 — revoking this grant would leave zero active
        instance admins.
    """
    service.revoke(principal, grant_id)
