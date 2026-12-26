"""The tokens resource of the platform API, nested under a principal."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query

from lakana_core.auth import PrincipalRef
from lakana_core.identity.pats import TOKEN_SORTS, ListedPat, PatService
from lakana_core.pagination import instant_key
from lakana_server.api.platform.listing import (
    OneOf,
    OrderParam,
    Page,
    Paging,
    get_paging,
)
from lakana_server.api.platform.schemas import TokenIssueIn, TokenIssueOut, TokenOut
from lakana_server.api.responses import errors
from lakana_server.api.routing import AuthenticateFirstRoute
from lakana_server.deps import get_pat_service, get_principal

router = APIRouter(
    route_class=AuthenticateFirstRoute,
    prefix="/api/v1/principals/{name}/tokens",
    tags=["tokens"],
    responses=errors(401),
)


all_router = APIRouter(
    route_class=AuthenticateFirstRoute,
    prefix="/api/v1/tokens",
    tags=["tokens"],
    responses=errors(401),
)


def _token_out(listed: ListedPat) -> TokenOut:
    """Build the response body of a listed token.

    Parameters
    ----------
    listed
        The token and its owner's name.

    Returns
    -------
    TokenOut
        The token's public fields, never its secret.
    """
    row = listed.token
    return TokenOut(
        key_id=row.key_id,
        name=row.name,
        owner=listed.owner,
        created_at=row.created_at,
        last_used_at=row.last_used_at,
        expires_at=row.expires_at,
        revoked_at=row.revoked_at,
        exceeds_policy=listed.exceeds_policy,
    )


@router.post("", response_model=TokenIssueOut, status_code=201, responses=errors(403, 404))
def issue_token(
    name: str,
    body: TokenIssueIn,
    principal: PrincipalRef = Depends(get_principal),
    service: PatService = Depends(get_pat_service),
) -> TokenIssueOut:
    """Issue a personal access token.

    From the web interface it needs a passkey touch within the last 15 minutes (403
    `step_up_required`); a token is never asked for a touch, and no token (personal, task or
    CI) of a non-administrator can create a personal token.

    Issues a token that signs in as the principal. The answer holds the token's full value,
    which is shown this once and cannot be read again. For another principal it needs the
    `ADMIN` role on the instance. For oneself, unless one is an administrator, it works only
    from the web interface: no token (personal, task or CI) of a non-administrator can create a
    personal token, so a stolen token cannot mint replacements (403). Answers 404 when there is
    no such principal.

    The token expires: after `expires_in_days`, or after 90 days when it is left out (or the
    instance's shorter maximum). The maximum is 90 days for people and for service accounts
    unless an administrator changed it (1 to 365, `PATCH /api/v1/settings/sign-in`); a longer
    expiry answers 422 naming the limit. A token that never expires (`no_expiry`) is refused
    with 422 unless an administrator allows it on the instance; each one is recorded in the
    audit log. The operator's bootstrap token is not issued here and never expires.

    Parameters
    ----------
    name
        The principal the PAT authenticates as.
    body
        The PAT's label and expiry.
    principal
        The authenticated caller.
    service
        The PAT service for this request.

    Returns
    -------
    TokenIssueOut
        The full token value — shown here exactly once.

    Raises
    ------
    lakana_core.errors.NotFoundError
        Mapped to 404 by `install_exception_handlers`.
    """
    issued = service.issue(
        principal,
        name,
        name=body.name,
        expires_in_days=body.expires_in_days,
        no_expiry=body.no_expiry,
    )
    return TokenIssueOut(
        key_id=issued.key_id, name=issued.name, token=issued.token, expires_at=issued.expires_at
    )


@router.get("", response_model=Page[TokenOut], responses=errors(403, 404))
def list_tokens(
    name: str,
    paging: Paging = Depends(get_paging),
    principal: PrincipalRef = Depends(get_principal),
    service: PatService = Depends(get_pat_service),
) -> Page[TokenOut]:
    """List the tokens of a principal.

    Lists the principal's personal access tokens, revoked and expired ones too, each with its
    owner and its creation, last-use, expiry and revocation times, and `exceeds_policy` for a
    working token that lives longer than the instance's token policy would let a new one. The
    token values are never included. Anyone may list their own with a personal token or a web
    session; anyone else's needs the `ADMIN` role on the instance, and is refused alike whether
    or not the principal exists. Answers 404 when there is no such principal.

    Parameters
    ----------
    name
        The principal whose PATs to list.
    paging
        The page size, and where in the list the page starts.
    principal
        The authenticated caller.
    service
        The PAT service for this request.

    Returns
    -------
    Page of TokenOut
        Every PAT for that principal.

    Raises
    ------
    lakana_core.errors.NotFoundError
        Mapped to 404 by `install_exception_handlers`.
    """
    page = paging.cut(
        service.list(principal, name),
        lambda listed: (instant_key(listed.token.created_at), listed.token.key_id),
    )
    return Page(items=[_token_out(listed) for listed in page.items], next_cursor=page.next_cursor)


@all_router.get("", response_model=Page[TokenOut], responses=errors(403, 404))
def list_all_tokens(
    owner: str | None = Query(default=None, max_length=255),
    paging: Paging = Depends(get_paging),
    sort: Annotated[str, OneOf(TOKEN_SORTS)] | None = None,
    order: OrderParam = None,
    principal: PrincipalRef = Depends(get_principal),
    service: PatService = Depends(get_pat_service),
) -> Page[TokenOut]:
    """List every owner's live tokens.

    Lists the personal access tokens that are neither revoked nor expired, newest first (or in the
    order `sort` and `order` ask for), each with its owner, its expiry and `exceeds_policy` for a
    token that lives longer than the instance's token policy would let a new one. The token values
    are never included. Needs the `ADMIN` role on the instance; a task or CI token is refused.
    `next_cursor` is the `cursor` of the next page and `null` on the last. Answers 404 when `owner`
    names no principal. Answers 422 for an unknown `sort` or `order`, or a cursor this list did not
    issue in this order; send the same sort with every page.

    Parameters
    ----------
    owner
        Only this principal's tokens.
    paging
        The page size, and where in the list the page starts.
    sort
        What the list is sorted by: `created` (the default), `owner`, `name`, `last_used` or
        `expires`; a token with no recorded use or that never ends comes last.
    order
        `asc` or `desc`; by default `desc` for `created` and `last_used`, `asc` for the others.
    principal
        The authenticated caller.
    service
        The PAT service for this request.

    Returns
    -------
    Page of TokenOut
        The tokens of this page.

    Raises
    ------
    lakana_core.errors.NotFoundError
        Mapped to 404 by `install_exception_handlers`.
    """
    page = service.list_all(
        principal, owner=owner, limit=paging.limit, cursor=paging.cursor, sort=sort, order=order
    )
    return Page(
        items=[_token_out(listed) for listed in page.items],
        next_cursor=paging.next(page.next_cursor),
    )


@router.delete("/{key_id}", status_code=204, responses=errors(403, 404))
def revoke_token(
    name: str,
    key_id: str,
    principal: PrincipalRef = Depends(get_principal),
    service: PatService = Depends(get_pat_service),
) -> None:
    """Revoke a personal access token.

    The token stops working at once. Anyone may revoke their own with a personal token or a
    web session, without a passkey touch; anyone else's needs the `ADMIN` role on the
    instance. Answers 404 when the principal or the token does not exist.

    Parameters
    ----------
    name
        The principal the PAT belongs to.
    key_id
        The PAT's key_id.
    principal
        The authenticated caller.
    service
        The PAT service for this request.

    Raises
    ------
    lakana_core.errors.NotFoundError
        Mapped to 404 by `install_exception_handlers`.
    """
    service.revoke(principal, name, key_id)
