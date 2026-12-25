"""The task-tokens resource of the platform API."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query

from lakana_core.auth import PrincipalRef
from lakana_core.identity.task_tokens import TASK_TOKEN_SORTS, TaskTokenService
from lakana_server.api.platform.listing import (
    OneOf,
    OrderParam,
    Page,
    Paging,
    get_paging,
)
from lakana_server.api.platform.schemas import TaskTokenMintIn, TaskTokenMintOut, TaskTokenOut
from lakana_server.api.responses import errors
from lakana_server.api.routing import AuthenticateFirstRoute
from lakana_server.deps import get_principal, get_task_token_service

router = APIRouter(
    route_class=AuthenticateFirstRoute,
    prefix="/api/v1/task-tokens",
    tags=["task-tokens"],
    responses=errors(401),
)


@router.get("", response_model=Page[TaskTokenOut], responses=errors(403))
def list_task_tokens(
    environment: str | None = Query(default=None, max_length=255),
    paging: Paging = Depends(get_paging),
    sort: Annotated[str, OneOf(TASK_TOKEN_SORTS)] | None = None,
    order: OrderParam = None,
    principal: PrincipalRef = Depends(get_principal),
    service: TaskTokenService = Depends(get_task_token_service),
) -> Page[TaskTokenOut]:
    """List the live task tokens.

    Lists the task tokens that are neither revoked nor expired, newest first (or in the order `sort`
    and `order` ask for), each with the principal it signs in as, its environment and asset scope,
    its dates and, for a token a worker minted for a task, the run, job and asset. The token values
    are never included. Needs the `ADMIN` role on the instance; a task or CI token is refused.
    `next_cursor` is the `cursor` of the next page and `null` on the last. An `environment` no token
    names gives an empty list, not a 404. Answers 422 for an unknown `sort` or `order`, or a cursor
    this list did not issue in this order; send the same sort with every page.

    Parameters
    ----------
    environment
        Only the tokens of this environment; every environment when left out.
    paging
        The page size, and where in the list the page starts.
    sort
        What the list is sorted by: `issued` (the default), `environment`, `purpose` (the
        job, else the asset; one minted by hand last), `acts_as` or `expires`.
    order
        `asc` or `desc`; by default `desc` for `issued`, `asc` for the others.
    principal
        The authenticated caller.
    service
        The task-token service for this request.

    Returns
    -------
    Page of TaskTokenOut
        The tokens of this page.
    """
    page = service.list_live(
        principal,
        environment=environment,
        limit=paging.limit,
        cursor=paging.cursor,
        sort=sort,
        order=order,
    )
    return Page(
        items=[
            TaskTokenOut(
                key_id=listed.token.key_id,
                principal=listed.principal,
                environment=listed.token.environment,
                asset_scope=listed.token.asset_scope,
                issued_at=listed.token.issued_at,
                expires_at=listed.token.expires_at,
                run_id=listed.run_id,
                job=listed.job,
                asset=listed.asset,
            )
            for listed in page.items
        ],
        next_cursor=paging.next(page.next_cursor),
    )


@router.post("", response_model=TaskTokenMintOut, status_code=201, responses=errors(403, 404))
def mint_task_token(
    body: TaskTokenMintIn,
    principal: PrincipalRef = Depends(get_principal),
    service: TaskTokenService = Depends(get_task_token_service),
) -> TaskTokenMintOut:
    """Mint a task token.

    Mints a short-lived token that acts for a principal in one environment, limited to the
    assets named in the request. The answer holds the token's value, shown this once. Needs
    `MINT_TASK_TOKEN` on the instance; minting a token for a principal other than yourself
    also needs the `ADMIN` role (403 otherwise). Answers 404 when the principal or
    environment does not exist, and the same for an environment the caller holds nothing in.

    Parameters
    ----------
    body
        The identity, environment, and asset scope to mint for.
    principal
        The authenticated caller.
    service
        The task-token service for this request.

    Returns
    -------
    TaskTokenMintOut
        The full token value — shown here exactly once.

    Raises
    ------
    lakana_core.errors.NotFoundError
        Mapped to 404 by `install_exception_handlers`.
    """
    minted = service.mint(
        principal,
        body.principal,
        environment=body.environment,
        asset_scope=body.asset_scope,
        ttl_seconds=body.ttl_seconds,
    )
    return TaskTokenMintOut(key_id=minted.key_id, token=minted.token)


@router.delete("/{key_id}", status_code=204, responses=errors(403, 404))
def revoke_task_token(
    key_id: str,
    principal: PrincipalRef = Depends(get_principal),
    service: TaskTokenService = Depends(get_task_token_service),
) -> None:
    """Revoke a task token.

    Ends the token before it expires. Revoking a token that is revoked already changes
    nothing. Needs `MINT_TASK_TOKEN` on the instance. An administrator may revoke any token
    and gets 404 for an unknown key id; anyone else may revoke only a token minted for
    themselves over REST and gets 403 otherwise, also for an unknown key id, so that key ids
    cannot be probed.

    Parameters
    ----------
    key_id
        The task token's key_id.
    principal
        The authenticated caller.
    service
        The task-token service for this request.

    Raises
    ------
    lakana_core.errors.NotFoundError
        Mapped to 404 by `install_exception_handlers`.
    """
    service.revoke(principal, key_id)
