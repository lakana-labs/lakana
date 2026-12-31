"""What the instance used in a period, for its administrators."""

from __future__ import annotations

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from lakana_core.auth import AuthorizationService, PrincipalRef
from lakana_core.usage.reading import UsageBy, read_usage
from lakana_server.api.platform.listing import OneOf, Paging, get_paging
from lakana_server.api.platform.schemas import UsageItemOut, UsagePage
from lakana_server.api.responses import errors
from lakana_server.api.routing import AuthenticateFirstRoute
from lakana_server.deps import get_grant_authorization, get_principal, get_session

router = APIRouter(
    route_class=AuthenticateFirstRoute,
    prefix="/api/v1/usage",
    tags=["usage"],
    responses=errors(401),
)


@router.get("", response_model=UsagePage, responses=errors(403, 404))
def list_usage(
    since: date | None = Query(
        default=None, description="The first UTC day; 30 days up to `until` when left out."
    ),
    until: date | None = Query(
        default=None, description="The last UTC day, itself included; today when left out."
    ),
    by: Annotated[
        str,
        OneOf(UsageBy),
        Query(description="How fine the answer is."),
    ] = UsageBy.ENVIRONMENT.value,
    environment: str | None = Query(default=None, description="Only this environment."),
    paging: Paging = Depends(get_paging),
    principal: PrincipalRef = Depends(get_principal),
    session: Session = Depends(get_session),
    authz: AuthorizationService = Depends(get_grant_authorization),
) -> UsagePage:
    """List what the instance used: worker time, memory, bytes and storage (administrator only).

    One entry per environment and `kind`, with `by` also per repository, asset or table, over whole
    UTC days, both ends included. Days are kept for 13 months. A figure that does not apply or is
    not known is `null`. `memory_gib_seconds` is an upper bound: the peak of each process times
    how long it ran. Interactive queries count for their environment with their worker time
    alone, and no entry says whose work it was. `complete` is `false` while the period includes
    today, whose figures still grow, or while its last day has no record of the storage. Needs
    the ADMIN role on the instance through a personal credential; anyone else gets a 403,
    whichever environment they name.

    Parameters
    ----------
    since
        The first day.
    until
        The last day.
    by
        How fine the answer is.
    environment
        Only this environment.
    paging
        The page size, and where in the list the page starts.
    principal
        The authenticated caller.
    session
        The request's database session.
    authz
        The request's authorization service.

    Returns
    -------
    UsagePage
        The entries, by environment, kind, repository and name.
    """
    report = read_usage(
        session,
        authz,
        principal,
        since=since,
        until=until,
        by=UsageBy(by),
        environment=environment,
        limit=paging.limit,
        cursor=paging.cursor,
    )
    return UsagePage(
        items=[UsageItemOut(**vars(item)) for item in report.items],
        next_cursor=paging.next(report.next_cursor),
        since=report.since,
        until=report.until,
        complete=report.complete,
        storage_days=report.storage_days,
        measured_worker_seconds=report.measured_worker_seconds,
    )
