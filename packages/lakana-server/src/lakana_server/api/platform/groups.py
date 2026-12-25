"""The groups resource of the platform API."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query

from lakana_core.auth import PrincipalRef
from lakana_core.identity.groups import GROUP_SORTS, GroupService
from lakana_core.identity.pictures import PictureService
from lakana_core.identity.principals import PrincipalService
from lakana_server.api.platform.listing import (
    OneOf,
    OrderParam,
    Page,
    Paging,
    get_paging,
)
from lakana_server.api.platform.principals import principals_out
from lakana_server.api.platform.schemas import GroupCreate, GroupOut, PrincipalOut
from lakana_server.api.responses import errors
from lakana_server.api.routing import AuthenticateFirstRoute
from lakana_server.deps import (
    get_group_service,
    get_managed_write_principal,
    get_picture_service,
    get_principal,
    get_principal_service,
)

router = APIRouter(
    route_class=AuthenticateFirstRoute,
    prefix="/api/v1/groups",
    tags=["groups"],
    responses=errors(401),
)


@router.post("", response_model=GroupOut, status_code=201, responses=errors(403, 409))
def create_group(
    body: GroupCreate,
    principal: PrincipalRef = Depends(get_managed_write_principal),
    service: GroupService = Depends(get_group_service),
) -> GroupOut:
    """Create a group.

    Answers 409 when an access file manages the scope; `override_managed` with
    `override_reason` overrides it (ADMIN on the instance; audited).

    Needs the `ADMIN` role on the instance. Answers 409 when the name is taken.

    Parameters
    ----------
    body
        The group to create.
    principal
        The authenticated caller.
    service
        The group service for this request.

    Returns
    -------
    GroupOut
        The created group.

    Raises
    ------
    lakana_core.errors.AlreadyExistsError
        Mapped to 409 by `install_exception_handlers`.
    """
    created = service.create_group(principal, name=body.name)
    return GroupOut.model_validate(created)


@router.get("", response_model=Page[GroupOut], responses=errors(403, 404))
def list_groups(
    q: str | None = Query(default=None, max_length=255),
    member: str | None = Query(default=None, max_length=255),
    paging: Paging = Depends(get_paging),
    sort: Annotated[str, OneOf(GROUP_SORTS)] | None = None,
    order: OrderParam = None,
    principal: PrincipalRef = Depends(get_principal),
    service: GroupService = Depends(get_group_service),
) -> Page[GroupOut]:
    """List groups.

    Lists the groups, newest first, or in the order `sort` and `order` ask for. `member` lists only
    the groups that principal belongs to now, and answers 404 when no principal has that name. Needs
    the `ADMIN` role on the instance. `next_cursor` is the `cursor` of the next page and `null` on
    the last. Answers 422 for an unknown `sort` or `order`, or a cursor this list did not issue in
    this order; send the same sort with every page.

    Parameters
    ----------
    q
        Only groups whose name contains this text, in any letter case.
    member
        Only the groups this principal belongs to.
    paging
        The page size, and where in the list the page starts.
    sort
        What the list is sorted by: `created` (the default) or `name`.
    order
        `asc` or `desc`; by default `desc` for `created`, `asc` for `name`.
    principal
        The authenticated caller.
    service
        The group service for this request.

    Returns
    -------
    Page of GroupOut
        The groups of this page.
    """
    page = service.list_groups(
        principal,
        q=q,
        member=member,
        limit=paging.limit,
        cursor=paging.cursor,
        sort=sort,
        order=order,
    )
    return Page(
        items=[GroupOut.model_validate(row) for row in page.items],
        next_cursor=paging.next(page.next_cursor),
    )


@router.delete("/{name}", status_code=204, responses=errors(403, 404, 409))
def delete_group(
    name: str,
    principal: PrincipalRef = Depends(get_managed_write_principal),
    service: GroupService = Depends(get_group_service),
) -> None:
    """Delete a group.

    Needs the `ADMIN` role on the instance. Answers 404 when there is no such group and 409
    while an active grant, row filter or column mask still names it.

    Answers 409 when an access file manages the scope; `override_managed` with
    `override_reason` overrides it (ADMIN on the instance; audited).

    From the web interface it needs a passkey touch within the last 15 minutes (403
    `step_up_required`); a token never does.

    Parameters
    ----------
    name
        Group name.
    principal
        The authenticated caller.
    service
        The group service for this request.

    Raises
    ------
    lakana_core.errors.NotFoundError
        Mapped to 404 by `install_exception_handlers`.
    lakana_core.errors.ConflictError
        Mapped to 409 by `install_exception_handlers`, if any active grant,
        row filter, or column mask still references the group.
    """
    service.delete_group(principal, name)


@router.get("/{name}/members", response_model=Page[PrincipalOut], responses=errors(403, 404))
def list_members(
    name: str,
    paging: Paging = Depends(get_paging),
    principal: PrincipalRef = Depends(get_principal),
    service: GroupService = Depends(get_group_service),
    pictures: PictureService = Depends(get_picture_service),
    principals: PrincipalService = Depends(get_principal_service),
) -> Page[PrincipalOut]:
    """List the members of a group.

    Needs the `ADMIN` role on the instance. Answers 404 when there is no such group.

    Parameters
    ----------
    name
        The group's name.
    paging
        The page size, and where in the list the page starts.
    principal
        The authenticated caller.
    service
        The group service for this request.
    pictures
        The picture service, for each member's picture etag.
    principals
        The principal service, for whether each member holds or has held ADMIN.

    Returns
    -------
    Page of PrincipalOut
        Every member of the group, ordered by name.

    Raises
    ------
    lakana_core.errors.NotFoundError
        Mapped to 404 by `install_exception_handlers`.
    """
    page = paging.cut(service.list_members(principal, name), lambda member: (member.name,))
    return Page(
        items=principals_out(page.items, pictures, principals, principal),
        next_cursor=page.next_cursor,
    )


@router.put("/{name}/members/{principal_name}", status_code=204, responses=errors(403, 404, 409))
def add_member(
    name: str,
    principal_name: str,
    principal: PrincipalRef = Depends(get_managed_write_principal),
    service: GroupService = Depends(get_group_service),
) -> None:
    """Add a principal to a group.

    From the web interface it needs a passkey touch within the last 15 minutes (403
    `step_up_required`); a token never does.

    Answers 409 when an access file manages the scope; `override_managed` with
    `override_reason` overrides it (ADMIN on the instance; audited).

    Adding a principal that is a member already changes nothing. Needs the `ADMIN` role on
    the instance. Answers 404 when the group or the principal does not exist.

    Parameters
    ----------
    name
        Group name.
    principal_name
        Principal to add.
    principal
        The authenticated caller.
    service
        The group service for this request.

    Raises
    ------
    lakana_core.errors.NotFoundError
        Mapped to 404 by `install_exception_handlers`.
    """
    service.add_member(principal, name, principal_name)


@router.delete("/{name}/members/{principal_name}", status_code=204, responses=errors(403, 404, 409))
def remove_member(
    name: str,
    principal_name: str,
    principal: PrincipalRef = Depends(get_managed_write_principal),
    service: GroupService = Depends(get_group_service),
) -> None:
    """Remove a principal from a group.

    From the web interface it needs a passkey touch within the last 15 minutes (403
    `step_up_required`); a token never does.

    Answers 409 when an access file manages the scope; `override_managed` with
    `override_reason` overrides it (ADMIN on the instance; audited).

    Needs the `ADMIN` role on the instance. Answers 404 when the group or the principal does
    not exist.

    Parameters
    ----------
    name
        Group name.
    principal_name
        Principal to remove.
    principal
        The authenticated caller.
    service
        The group service for this request.

    Raises
    ------
    lakana_core.errors.NotFoundError
        Mapped to 404 by `install_exception_handlers`.
    """
    service.remove_member(principal, name, principal_name)
