"""Jobs of the platform API: list them, start one, pause and resume its schedule.

The server records and reads; the scheduler of the worker fires the schedules. A start by hand
or through the API goes through the same core code as `POST .../runs`, with the same permission
(`RUN`), but a busy project makes it wait (202) instead of refusing it (409).
"""

from __future__ import annotations

import dataclasses
import uuid
from typing import Annotated, Literal, cast

from fastapi import APIRouter, Depends, Path, Query, Response

from lakana_core.auth import AuthorizationService, PrincipalRef
from lakana_core.jobs.service import (
    JOB_SORTS,
    JobService,
    JobView,
    StartResult,
    WaitingStart,
    page_of_jobs,
)
from lakana_core.notifications.events import JOB_NOTIFY_EVENTS
from lakana_core.notifications.views import DeliveryView
from lakana_core.runs.operator import OperatorRights, job_actions, operator_rights_each, run_actions
from lakana_server.api.platform.listing import OneOf, OrderParam, Page, Paging, get_paging
from lakana_server.api.platform.runs import run_out
from lakana_server.api.platform.schemas import (
    DeliveryOut,
    DeployTriggerOut,
    JobOut,
    JobRunRequest,
    JobStartOut,
    NotifyOut,
    NotifyTestOut,
    OnDemandTriggerOut,
    ScheduleTriggerOut,
    WaitingStartOut,
)
from lakana_server.api.responses import errors
from lakana_server.api.routing import AuthenticateFirstRoute
from lakana_server.deps import get_grant_authorization, get_job_service, get_principal

router = APIRouter(
    route_class=AuthenticateFirstRoute,
    prefix="/api/v1/environments/{env}",
    tags=["jobs"],
    responses=errors(401),
)

_JOB = Annotated[str, Path(min_length=1, max_length=255)]


def _rights_of(authz: AuthorizationService, principal: PrincipalRef, env: str) -> OperatorRights:
    """Ask what the caller may do on the jobs of one environment.

    Parameters
    ----------
    authz
        The authorization service.
    principal
        The caller.
    env
        The environment.

    Returns
    -------
    OperatorRights
        The caller's operator rights there.
    """
    return operator_rights_each(authz, principal, [env])[env]


def _job_out(view: JobView, rights: OperatorRights) -> JobOut:
    """Build a job body, with the reason as `WaitReason.to_json` writes it.

    Parameters
    ----------
    view
        The job.
    rights
        What the caller may do in the job's environment; `deploy` decides whether the secret's
        name is included.

    Returns
    -------
    JobOut
        The body.
    """
    fields = dataclasses.asdict(view)
    for name in ("on_deploy", "notify", "cron", "timezone", "paused", "next_run_at"):
        del fields[name]
    fields["select"] = list(view.select)
    fields["waiting_for"] = None if view.waiting_for is None else view.waiting_for.to_json()
    triggers: list[ScheduleTriggerOut | DeployTriggerOut | OnDemandTriggerOut] = []
    if view.cron is not None and view.timezone is not None:
        triggers.append(
            ScheduleTriggerOut(
                cron=view.cron,
                timezone=view.timezone,
                paused=view.paused,
                next_run_at=None if view.paused else view.next_run_at,
            )
        )
    if view.on_deploy:
        triggers.append(DeployTriggerOut())
    triggers.append(OnDemandTriggerOut())
    notify = None
    if view.notify is not None:
        notify = NotifyOut(
            format=cast("Literal['json', 'slack', 'teams']", view.notify.format),
            events=list(JOB_NOTIFY_EVENTS),
            secret=view.notify.webhook if rights.deploy else None,
        )
    return JobOut(**fields, triggers=triggers, actions=list(job_actions(rights)), notify=notify)


def _waiting_out(waiting: WaitingStart) -> WaitingStartOut:
    """Build a waiting-start body.

    Parameters
    ----------
    waiting
        The waiting start.

    Returns
    -------
    WaitingStartOut
        The body, with its sentence.
    """
    return WaitingStartOut(**dataclasses.asdict(waiting), message=waiting.message)


def _start_out(result: StartResult, rights: OperatorRights) -> JobStartOut:
    """Build a start body.

    Parameters
    ----------
    result
        What the start did.
    rights
        What the caller may do in the job's environment.

    Returns
    -------
    JobStartOut
        The run, or the waiting start.
    """
    return JobStartOut(
        run=None if result.run is None else run_out(result.run, run_actions(rights)),
        waiting=None if result.waiting is None else _waiting_out(result.waiting),
    )


@router.get("/jobs", response_model=Page[JobOut], responses=errors(403, 404))
def list_jobs(
    env: str,
    repository: str | None = Query(default=None, max_length=255),
    sort: Annotated[str, OneOf(JOB_SORTS)] | None = None,
    order: OrderParam = None,
    paging: Paging = Depends(get_paging),
    principal: PrincipalRef = Depends(get_principal),
    service: JobService = Depends(get_job_service),
    authz: AuthorizationService = Depends(get_grant_authorization),
) -> Page[JobOut]:
    """List jobs.

    Lists the jobs of the repositories deployed in the environment, by repository and then name, or
    in the order `sort` and `order` ask for. Needs `READ_ENVIRONMENT`. Answers 404 when the
    environment or the repository asked for does not exist, and 422 for an unknown `sort` or
    `order`.

    Parameters
    ----------
    env
        Environment name.
    repository
        Only this repository's jobs.
    sort
        What the list is sorted by: `name`, `status` (the last run's), `last_run` or
        `next_run`; by repository, then name, when absent. A job without a value comes last.
    order
        `asc` or `desc`; by default `desc` for `last_run` (the latest first), `asc` for the
        others.
    paging
        The page size, and where in the list the page starts.
    principal
        The authenticated caller.
    service
        The job service.
    authz
        The authorization service, asked what the caller may do on each job.

    Returns
    -------
    Page of JobOut
        By repository, then job name, unless sorted otherwise.
    """
    rights = _rights_of(authz, principal, env)
    page = page_of_jobs(
        service.list(principal, env, repository),
        sort=sort,
        order=order,
        limit=paging.limit,
        cursor=paging.cursor,
    )
    return Page(
        items=[_job_out(view, rights) for view in page.items],
        next_cursor=paging.next(page.next_cursor),
    )


@router.get("/jobs/{job}", response_model=JobOut, responses=errors(403, 404, 409))
def get_job(
    env: str,
    job: _JOB,
    repository: str | None = Query(default=None, max_length=255),
    principal: PrincipalRef = Depends(get_principal),
    service: JobService = Depends(get_job_service),
    authz: AuthorizationService = Depends(get_grant_authorization),
) -> JobOut:
    """Show a job.

    Shows the job with its triggers. Needs `READ_ENVIRONMENT`. Answers 404 when the
    environment or repository does not exist or no deployed repository declares the job (the
    message lists the jobs that exist), and 409 when several repositories declare it and
    none was named.

    Parameters
    ----------
    env
        Environment name.
    job
        The job's name.
    repository
        The repository; needed only when several repositories declare the job.
    principal
        The authenticated caller.
    service
        The job service.
    authz
        The authorization service, asked what the caller may do on each job.

    Returns
    -------
    JobOut
        The job, as the list shows it.
    """
    view = service.get(principal, env, job, repository)
    return _job_out(view, _rights_of(authz, principal, env))


@router.post(
    "/jobs/{job}/runs",
    response_model=JobStartOut,
    status_code=201,
    responses={
        202: {"model": JobStartOut, "description": "The project is busy: the start waits."},
        **errors(403, 404, 409),
    },
)
def start_job(
    env: str,
    job: _JOB,
    body: JobRunRequest,
    response: Response,
    principal: PrincipalRef = Depends(get_principal),
    service: JobService = Depends(get_job_service),
    authz: AuthorizationService = Depends(get_grant_authorization),
) -> JobStartOut:
    """Start a job.

    Starts a run of the job. Answers 201 with the queued run, or 202 with the waiting start
    and the run it waits for when the project is busy. A paused job can be started. Needs
    `RUN` on the environment. Answers 404 when the environment, repository or job does not
    exist or is not deployed (the message lists the jobs that exist), 409 when there is no
    run service account in a protected environment or it is inactive, and 422 when the job's
    selection matches nothing.

    Parameters
    ----------
    env
        Environment name.
    job
        The job's name.
    body
        The repository.
    response
        The response, to set 202.
    principal
        The authenticated caller.
    service
        The job service.
    authz
        The authorization service, asked what the caller may do on each job.

    Returns
    -------
    JobStartOut
        The run or the waiting start.
    """
    result = service.start(principal, env, body.repository, job)
    if result.waiting is not None:
        response.status_code = 202
    return _start_out(result, _rights_of(authz, principal, env))


@router.post("/jobs/{job}/pause", response_model=JobOut, responses=errors(403, 404, 409))
def pause_job(
    env: str,
    job: _JOB,
    body: JobRunRequest,
    principal: PrincipalRef = Depends(get_principal),
    service: JobService = Depends(get_job_service),
    authz: AuthorizationService = Depends(get_grant_authorization),
) -> JobOut:
    """Pause a job's schedule.

    Needs `DEPLOY` on the environment; a CI token is always refused. Answers 404 when the
    environment, repository or job does not exist or is not deployed, and 409 when the job
    has no schedule here.

    Parameters
    ----------
    env
        Environment name.
    job
        The job's name.
    body
        The repository.
    principal
        The authenticated caller.
    service
        The job service.
    authz
        The authorization service, asked what the caller may do on each job.

    Returns
    -------
    JobOut
        The job.
    """
    view = service.pause(principal, env, body.repository, job)
    return _job_out(view, _rights_of(authz, principal, env))


@router.post("/jobs/{job}/resume", response_model=JobOut, responses=errors(403, 404))
def resume_job(
    env: str,
    job: _JOB,
    body: JobRunRequest,
    principal: PrincipalRef = Depends(get_principal),
    service: JobService = Depends(get_job_service),
    authz: AuthorizationService = Depends(get_grant_authorization),
) -> JobOut:
    """Resume a job's schedule.

    The schedule continues from now. Needs `DEPLOY` on the environment; a CI token is always
    refused. Answers 404 when the environment, repository or job does not exist or is not
    deployed.

    Parameters
    ----------
    env
        Environment name.
    job
        The job's name.
    body
        The repository.
    principal
        The authenticated caller.
    service
        The job service.
    authz
        The authorization service, asked what the caller may do on each job.

    Returns
    -------
    JobOut
        The job.
    """
    view = service.resume(principal, env, body.repository, job)
    return _job_out(view, _rights_of(authz, principal, env))


@router.post(
    "/jobs/{job}/notify-test",
    response_model=NotifyTestOut,
    status_code=202,
    responses=errors(403, 404, 409),
)
def notify_test(
    env: str,
    job: _JOB,
    body: JobRunRequest,
    principal: PrincipalRef = Depends(get_principal),
    service: JobService = Depends(get_job_service),
) -> NotifyTestOut:
    """Send a test message to a job's webhook.

    Queues a test message and answers 202 with a delivery id; a worker sends it, and the
    delivery shows how it went. Offered as `notify_test` in a job's `actions`. Needs `DEPLOY`
    on the environment; a CI token is always refused. Answers 404 when the environment,
    repository or job does not exist or is not deployed, and 409 when the job has no usable
    `notify:` setting in the environment.

    Parameters
    ----------
    env
        Environment name.
    job
        The job's name.
    body
        The repository.
    principal
        The authenticated caller.
    service
        The job service.

    Returns
    -------
    NotifyTestOut
        The delivery id.
    """
    return NotifyTestOut(delivery_id=service.notify_test(principal, env, body.repository, job))


@router.get("/notifications/{delivery_id}", response_model=DeliveryOut, responses=errors(403, 404))
def get_notification(
    env: str,
    delivery_id: uuid.UUID,
    principal: PrincipalRef = Depends(get_principal),
    service: JobService = Depends(get_job_service),
) -> DeliveryOut:
    """Show one notification delivery.

    A test has no run, so the right to read a run does not reach it; whoever may test a
    webhook may read the result. Needs `DEPLOY`, `RUN` or `READ_ENVIRONMENT`; a CI token is
    always refused. Answers 404 when the delivery does not exist in the environment.

    Parameters
    ----------
    env
        Environment name.
    delivery_id
        The notification delivery's id, as returned when the test was queued.
    principal
        The authenticated caller.
    service
        The job service.

    Returns
    -------
    DeliveryOut
        Its state, attempts and short result.
    """
    view: DeliveryView = service.delivery(principal, env, delivery_id)
    return DeliveryOut(**vars(view))
