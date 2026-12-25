"""Runs and the scheduler status of the platform API.

The server creates runs and reads them; the worker executes them (rule 2).
"""

from __future__ import annotations

import dataclasses
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy.orm import Session

from lakana_core.auth import AuthorizationService, PrincipalRef
from lakana_core.runs.check_rows import submit_check_rows
from lakana_core.runs.checks import CheckResultView
from lakana_core.runs.operator import operator_rights_each, run_actions
from lakana_core.runs.selection import Selection
from lakana_core.runs.service import (
    RUN_SORTS,
    RunService,
    RunView,
    TaskLogView,
    TaskRunView,
    WorkerView,
)
from lakana_server.api.platform.listing import (
    OneOf,
    OrderParam,
    Page,
    Paging,
    get_paging,
    split_values,
)
from lakana_server.api.platform.schemas import (
    CheckResultOut,
    CheckResultPage,
    CheckRowsRequest,
    FailedRunOut,
    FailedRunsOut,
    FailureOut,
    NotificationOut,
    QuerySubmitOut,
    RunCreate,
    RunOut,
    RunPageOut,
    SchedulerOut,
    TaskAttemptOut,
    TaskHistoryEntryOut,
    TaskHistoryPage,
    TaskLogOut,
    TaskRunOut,
    WorkerCachesOut,
    WorkerMemoryOut,
    WorkerOut,
)
from lakana_server.api.responses import errors
from lakana_server.api.routing import AuthenticateFirstRoute
from lakana_server.deps import get_grant_authorization, get_principal, get_run_service, get_session

router = APIRouter(
    route_class=AuthenticateFirstRoute,
    prefix="/api/v1/environments/{env}",
    tags=["runs"],
    responses=errors(401),
)
scheduler_router = APIRouter(
    route_class=AuthenticateFirstRoute, prefix="/api/v1", tags=["runs"], responses=errors(401)
)
all_runs_router = APIRouter(
    route_class=AuthenticateFirstRoute,
    prefix="/api/v1/runs",
    tags=["runs"],
    responses=errors(401),
)


def _task_out(task: TaskRunView) -> TaskRunOut:
    """Build a task body, with the reason as `WaitReason.to_json` writes it.

    Parameters
    ----------
    task
        The task.

    Returns
    -------
    TaskRunOut
        The body. `waiting_for` holds only the fields its code uses, which
        `dataclasses.asdict` would not give.
    """
    fields = dataclasses.asdict(task)
    fields["waiting_for"] = None if task.waiting_for is None else task.waiting_for.to_json()
    return TaskRunOut(**fields)


def run_words(
    authz: AuthorizationService, principal: PrincipalRef, environments: Iterable[str]
) -> dict[str, tuple[str, ...]]:
    """Ask what the caller may do on the runs of each environment, once.

    Parameters
    ----------
    authz
        The authorization service.
    principal
        The caller.
    environments
        The environments of the runs to answer.

    Returns
    -------
    dict of str to tuple of str
        The run words per distinct environment.
    """
    rights = operator_rights_each(authz, principal, environments)
    return {name: run_actions(r) for name, r in rights.items()}


def run_out(view: RunView, actions: Sequence[str] = ()) -> RunOut:
    """Build a run body.

    Parameters
    ----------
    view
        The run.
    actions
        The words of what the caller's rights allow on it (`lakana_core.runs.operator`).

    Returns
    -------
    RunOut
        The body.
    """
    fields = dataclasses.asdict(view)
    fields["project_version_id"] = fields.pop("job_version_id")
    fields["tasks"] = [_task_out(task) for task in view.tasks]
    fields["notifications"] = [NotificationOut(**vars(n)) for n in view.notifications]
    return RunOut(**fields, actions=list(actions))


def _log_out(view: TaskLogView) -> TaskLogOut:
    """Build a task-log body.

    Parameters
    ----------
    view
        The log.

    Returns
    -------
    TaskLogOut
        The body.
    """
    return TaskLogOut(
        run_id=view.run_id,
        asset=view.asset,
        text=view.text,
        attempts=[TaskAttemptOut(**dataclasses.asdict(a)) for a in view.attempts],
        next_offset=view.next_offset,
        more=view.more,
        complete=view.complete,
        reset=view.reset,
    )


def _check_out(view: CheckResultView) -> CheckResultOut:
    """Build a check-result body.

    Parameters
    ----------
    view
        The result.

    Returns
    -------
    CheckResultOut
        The body.
    """
    return CheckResultOut(**dataclasses.asdict(view))


@router.post("/runs", response_model=RunOut, status_code=202, responses=errors(403, 404, 409))
def start_run(
    env: str,
    body: RunCreate,
    principal: PrincipalRef = Depends(get_principal),
    service: RunService = Depends(get_run_service),
    authz: AuthorizationService = Depends(get_grant_authorization),
) -> RunOut:
    """Start a run.

    Starts a run of the repository's deployed project version and answers 202. Needs `RUN`
    on the environment. Answers 404 when the environment or repository does not exist or is
    not deployed, 409 when another run of the deployment is active, there is no run service
    account in a protected environment, or the one bound is inactive, and 422 when the
    selection is malformed or matches nothing.

    Parameters
    ----------
    env
        Environment name.
    body
        Repository and selection.
    principal
        The authenticated caller.
    service
        The run service.
    authz
        The authorization service, asked what the caller may do on each run.

    Returns
    -------
    RunOut
        The queued run.
    """
    selection = Selection(
        patterns=tuple(body.select), upstream=body.upstream, downstream=body.downstream
    )
    view = service.start(principal, env, body.repository, selection)
    return run_out(view, run_words(authz, principal, [env])[env])


@dataclass(frozen=True)
class RunFilters:
    """What a list of runs is narrowed to and sorted by.

    The two lists take the same ones: `get_run_filters` declares and documents them once.
    """

    repository: str | None
    status: list[str]
    trigger: list[str]
    job: str | None
    since: datetime | None
    sort: str | None
    order: str | None


def get_run_filters(
    repository: str | None = Query(default=None, max_length=255),
    status: list[str] = Query(default=[], max_length=16),
    trigger: list[str] = Query(default=[], max_length=16),
    job: str | None = Query(default=None, max_length=255),
    since: datetime | None = None,
    sort: Annotated[str, OneOf(RUN_SORTS)] | None = None,
    order: OrderParam = None,
) -> RunFilters:
    """Read the filters and the sort of a list of runs.

    Parameters
    ----------
    repository
        Only this repository's runs.
    status
        Only runs in these statuses (`queued`, `running`, `succeeded`, `failed`,
        `cancelled`); repeat the parameter or separate the values with commas.
    trigger
        Only runs started this way (`schedule`, `on_demand`, `deploy`); repeat or separate
        with commas.
    job
        Only runs of this job.
    since
        Only runs created at or after this ISO 8601 time, with a time zone
        (`2026-10-18T00:00:00Z`).
    sort
        What the list is sorted by: `created` (the default), `name` (the job's, else the
        repository's, in any letter case), `status`, `environment`, `trigger` (a run started
        with `lakana run`, which has none, last), `duration` (to now for one still going; one
        not started last) or `tasks` (how many); runs of one value come newest first.
    order
        `asc` or `desc`; by default `desc` for `created` (the newest first), `duration` (the
        longest first) and `tasks` (the most first), `asc` for the others.

    Returns
    -------
    RunFilters
        What the client asked for, its lists of values flattened.
    """
    return RunFilters(
        repository=repository,
        status=split_values(status),
        trigger=split_values(trigger),
        job=job,
        since=since,
        sort=sort,
        order=order,
    )


def _run_page(
    environment: str | None,
    filters: RunFilters,
    paging: Paging,
    principal: PrincipalRef,
    service: RunService,
    authz: AuthorizationService,
) -> RunPageOut:
    """Answer one page of runs: of one environment, or of every one the caller may read.

    Parameters
    ----------
    environment
        Only this environment, refused when the caller may not read it; `None` for every one.
    filters
        The filters and the sort.
    paging
        The page size, and where in the list the page starts.
    principal
        The authenticated caller.
    service
        The run service.
    authz
        The authorization service, asked what the caller may do on each row.

    Returns
    -------
    RunPageOut
        The rows and the cursor of the next page.
    """
    views, next_cursor = service.list_all_runs_page(
        principal,
        environment=environment,
        limit=paging.limit,
        cursor=paging.cursor,
        repository=filters.repository,
        status=filters.status,
        trigger=filters.trigger,
        job=filters.job,
        since=filters.since,
        sort=filters.sort,
        order=filters.order,
    )
    words = run_words(authz, principal, [view.environment for view in views])
    return RunPageOut(
        items=[run_out(view, words[view.environment]) for view in views],
        next_cursor=paging.next(next_cursor),
    )


@router.get("/runs", response_model=RunPageOut, responses=errors(403, 404))
def list_runs(
    env: str,
    filters: RunFilters = Depends(get_run_filters),
    paging: Paging = Depends(get_paging),
    principal: PrincipalRef = Depends(get_principal),
    service: RunService = Depends(get_run_service),
    authz: AuthorizationService = Depends(get_grant_authorization),
) -> RunPageOut:
    """List runs.

    Lists runs, newest first, one page at a time, or in the order `sort` and `order` ask for: runs
    of one name or state come newest first. `next_cursor` is the `cursor` of the next page and
    `null` on the last; send the same filters and sort with every page. Needs `READ_ENVIRONMENT`.
    Answers 404 when the environment or repository does not exist and 422 for a `limit` outside 1 to
    1,000, an unknown status, trigger, `sort` or `order`, a `since` without a time zone, or a
    `cursor` this server did not issue for this list in this order.

    Parameters
    ----------
    env
        Environment name.
    filters
        The filters and the sort, the same for one environment and for every one.
    paging
        The page size, and where in the list the page starts.
    principal
        The authenticated caller.
    service
        The run service.
    authz
        The authorization service, asked what the caller may do on each run.

    Returns
    -------
    RunPageOut
        Without tasks.
    """
    return _run_page(env, filters, paging, principal, service, authz)


@router.get(
    "/jobs/{job}/tasks/{task}/attempts",
    response_model=TaskHistoryPage,
    responses=errors(403, 404, 409),
)
def task_history(
    env: str,
    job: Annotated[str, Path(min_length=1, max_length=255)],
    task: Annotated[str, Path(min_length=1, max_length=255)],
    repository: str | None = Query(default=None, max_length=255),
    paging: Paging = Depends(get_paging),
    principal: PrincipalRef = Depends(get_principal),
    service: RunService = Depends(get_run_service),
) -> TaskHistoryPage:
    """List a task's attempts across runs.

    Lists the attempts of one task of one job over all its runs, newest first, with what each used
    (peak memory, processor time, bytes read), to see which task needs the most memory or whether it
    grows from run to run. Needs `RUN` or `READ_ENVIRONMENT`. Answers an empty list for a task the
    project declares that has not run yet, 404 when the environment or repository does not exist or
    the job or task is unknown (no deployed project declares it and no run attempted it), 409 when
    several repositories ran a job of this name and none was named, and 422 for a `limit` outside 1
    to 1,000 or a `cursor` this server did not issue.

    Parameters
    ----------
    env
        Environment name.
    job
        The job's name.
    task
        The task's name (its table, such as `silver.orders`).
    repository
        The repository; needed only when several repositories ran a job of this name.
    paging
        The page size, and where in the list the page starts.
    principal
        The authenticated caller.
    service
        The run service.

    Returns
    -------
    TaskHistoryPage
        The attempts and the cursor of the next page.
    """
    entries, next_cursor = service.task_attempts(
        principal, env, job, task, repository=repository, limit=paging.limit, cursor=paging.cursor
    )
    return TaskHistoryPage(
        items=[TaskHistoryEntryOut(**dataclasses.asdict(e)) for e in entries],
        next_cursor=paging.next(next_cursor),
    )


@router.get("/runs/{run_id}", response_model=RunOut, responses=errors(403, 404))
def get_run(
    env: str,
    run_id: uuid.UUID,
    principal: PrincipalRef = Depends(get_principal),
    service: RunService = Depends(get_run_service),
    authz: AuthorizationService = Depends(get_grant_authorization),
) -> RunOut:
    """Show a run.

    Shows the run with its tasks. Needs `RUN` or `READ_ENVIRONMENT`. Answers 404 when the
    run does not exist in the environment.

    Parameters
    ----------
    env
        Environment name.
    run_id
        The run's id.
    principal
        The authenticated caller.
    service
        The run service.
    authz
        The authorization service, asked what the caller may do on each run.

    Returns
    -------
    RunOut
        The run.
    """
    view = service.get(principal, env, run_id)
    return run_out(view, run_words(authz, principal, [env])[env])


@router.get(
    "/runs/{run_id}/checks", response_model=Page[CheckResultOut], responses=errors(403, 404)
)
def get_run_checks(
    env: str,
    run_id: uuid.UUID,
    paging: Paging = Depends(get_paging),
    principal: PrincipalRef = Depends(get_principal),
    service: RunService = Depends(get_run_service),
) -> Page[CheckResultOut]:
    """List the check results of a run.

    Needs `RUN` or `READ_ENVIRONMENT`. Answers 404 when the run does not exist in the
    environment.

    Parameters
    ----------
    env
        Environment name.
    run_id
        The run's id.
    paging
        The page size, and where in the list the page starts.
    principal
        The authenticated caller.
    service
        The run service.

    Returns
    -------
    Page of CheckResultOut
        By task, then by check name.
    """
    page = paging.cut(service.checks(principal, env, run_id), lambda v: (v.task, v.check))
    return Page(items=[_check_out(v) for v in page.items], next_cursor=page.next_cursor)


@router.post(
    "/runs/{run_id}/checks/rows",
    response_model=QuerySubmitOut,
    status_code=202,
    responses=errors(403, 404, 409),
)
def show_check_rows(
    env: str,
    run_id: uuid.UUID,
    body: CheckRowsRequest,
    principal: PrincipalRef = Depends(get_principal),
    session: Session = Depends(get_session),
    authorization: AuthorizationService = Depends(get_grant_authorization),
) -> QuerySubmitOut:
    """Queue a query for the rows a check found.

    Queues an ordinary query of the caller that shows the rows a check found in a run, and
    answers 202 like the query submit route. It runs the check's SQL under the caller's own
    grants, row filters and column masks, and reads the table at the snapshot the check
    read. The body names the check only. Needs `RUN` or `READ_ENVIRONMENT`, and
    `SUBMIT_QUERY`; a task is refused. Answers 404 when the environment or run does not
    exist or the run has no result for the check, and 409 when the check read no snapshot or
    the run's project version no longer holds its SQL.

    Parameters
    ----------
    env
        Environment name.
    run_id
        The run's id.
    body
        The check, ``<namespace>.<table>/<check>``.
    principal
        The authenticated caller.
    session
        The request's database session.
    authorization
        The authorization service.

    Returns
    -------
    QuerySubmitOut
        The queued query's id; poll it and fetch its result with the query routes.

    Raises
    ------
    lakana_core.errors.PermissionDenied
        Mapped to 403, without either right, or for a task.
    lakana_core.errors.NotFoundError
        Mapped to 404: no such environment or run, or the run has no result for the check.
    lakana_core.errors.ConflictError
        Mapped to 409: the check read no snapshot, so it has no rows to show, or the run's
        project version no longer holds its SQL.
    """
    run = submit_check_rows(
        session, authorization, principal, environment=env, run_id=run_id, check=body.check
    )
    return QuerySubmitOut(query_id=str(run.id))


@router.get("/checks", response_model=CheckResultPage, responses=errors(403, 404))
def list_checks(
    env: str,
    table: str | None = Query(default=None, max_length=1024),
    check: str | None = Query(
        default=None,
        max_length=1024,
        description="Only this check's results, named `<namespace>.<table>/<check>`.",
    ),
    paging: Paging = Depends(get_paging),
    principal: PrincipalRef = Depends(get_principal),
    service: RunService = Depends(get_run_service),
) -> CheckResultPage:
    """List the check results of an environment.

    Lists check results, newest first, one page at a time. Needs `READ_ENVIRONMENT`. Answers
    404 when the environment does not exist and 422 for a `limit` below 1 or a `cursor` this
    server did not issue.

    Parameters
    ----------
    env
        Environment name.
    table
        Only this table's results (dotted name).
    check
        Only this check's results, named ``<namespace>.<table>/<check>`` as each result's
        `name` is.
    paging
        The page size, and where in the list the page starts.
    principal
        The authenticated caller.
    service
        The run service.

    Returns
    -------
    CheckResultPage
        The page and the cursor of the next one.
    """
    items, next_cursor, hidden = service.list_checks(
        principal, env, table=table, check=check, limit=paging.limit, cursor=paging.cursor
    )
    return CheckResultPage(
        items=[_check_out(v) for v in items], next_cursor=paging.next(next_cursor), hidden=hidden
    )


@router.post("/runs/{run_id}/cancel", response_model=RunOut, responses=errors(403, 404, 409))
def cancel_run(
    env: str,
    run_id: uuid.UUID,
    principal: PrincipalRef = Depends(get_principal),
    service: RunService = Depends(get_run_service),
    authz: AuthorizationService = Depends(get_grant_authorization),
) -> RunOut:
    """Cancel a run.

    Asks for the run to stop. Needs `RUN`. Answers 404 when the run does not exist in the
    environment and 409 when it has finished.

    Parameters
    ----------
    env
        Environment name.
    run_id
        The run's id.
    principal
        The authenticated caller.
    service
        The run service.
    authz
        The authorization service, asked what the caller may do on each run.

    Returns
    -------
    RunOut
        The run with `cancel_requested`.
    """
    view = service.cancel(principal, env, run_id)
    return run_out(view, run_words(authz, principal, [env])[env])


@router.post(
    "/runs/{run_id}/resume", response_model=RunOut, status_code=202, responses=errors(403, 404, 409)
)
def resume_run(
    env: str,
    run_id: uuid.UUID,
    principal: PrincipalRef = Depends(get_principal),
    service: RunService = Depends(get_run_service),
    authz: AuthorizationService = Depends(get_grant_authorization),
) -> RunOut:
    """Resume a run.

    Starts the failed, upstream-failed or cancelled part of a finished run again, and
    answers 202. Needs `RUN`. Answers 404 when the run does not exist or its repository is
    no longer deployed, 409 when the run is still active, the current project version
    changed, or as for starting a run, and 422 when no task failed, was upstream failed or
    was cancelled.

    Parameters
    ----------
    env
        Environment name.
    run_id
        The run to resume.
    principal
        The authenticated caller.
    service
        The run service.
    authz
        The authorization service, asked what the caller may do on each run.

    Returns
    -------
    RunOut
        The new run.
    """
    view = service.resume(principal, env, run_id)
    return run_out(view, run_words(authz, principal, [env])[env])


@router.get(
    "/runs/{run_id}/tasks/{asset}/log", response_model=TaskLogOut, responses=errors(403, 404)
)
def task_log(
    env: str,
    run_id: uuid.UUID,
    asset: str,
    offset: int | None = Query(
        None, ge=0, description="Read the log from this byte; omit for the whole log."
    ),
    principal: PrincipalRef = Depends(get_principal),
    service: RunService = Depends(get_run_service),
) -> TaskLogOut:
    """Show a task's log.

    Returns the task's log text and its attempts. With `offset`, only the text from that
    byte on (at most 1 MiB, ending before a half character), and the `next_offset` to
    continue from. Needs `RUN` or `READ_ENVIRONMENT`. Answers 404 when the run or task does
    not exist.

    Parameters
    ----------
    env
        Environment name.
    run_id
        The run's id.
    asset
        The task's dotted table name.
    offset
        The byte to read from.
    principal
        The authenticated caller.
    service
        The run service.

    Returns
    -------
    TaskLogOut
        Text, where to continue, and attempts.
    """
    return _log_out(service.task_log(principal, env, run_id, asset, offset))


@scheduler_router.get("/scheduler", response_model=SchedulerOut, responses=errors(403))
def scheduler_status(
    principal: PrincipalRef = Depends(get_principal),
    service: RunService = Depends(get_run_service),
) -> SchedulerOut:
    """Show the scheduler.

    Reports which server holds the scheduler and how long the queues are. Needs
    `MANAGE_ENVIRONMENT` on the instance.

    Parameters
    ----------
    principal
        The authenticated caller.
    service
        The run service.

    Returns
    -------
    SchedulerOut
        Holder, heartbeat and counts.
    """
    return SchedulerOut(**dataclasses.asdict(service.scheduler_status(principal)))


@scheduler_router.get("/workers", response_model=Page[WorkerOut], responses=errors(403))
def list_workers(
    paging: Paging = Depends(get_paging),
    principal: PrincipalRef = Depends(get_principal),
    service: RunService = Depends(get_run_service),
) -> Page[WorkerOut]:
    """List the workers.

    Lists the registered workers and what each is doing. Needs `MANAGE_ENVIRONMENT` on the
    instance.

    Parameters
    ----------
    paging
        The page size, and where in the list the page starts.
    principal
        The authenticated caller.
    service
        The run service.

    Returns
    -------
    Page of WorkerOut
        By id. `status` is `alive` or `lost`; `takes` is `all`, `interactive` or `pipeline`;
        the three run ids say what it is doing; `caches` the sizes of its caches; `memory`
        the memory it last reported.
    """
    page = paging.cut(service.list_workers(principal), lambda w: (w.id,))
    return Page(items=[worker_out(w) for w in page.items], next_cursor=page.next_cursor)


@all_runs_router.get("", response_model=RunPageOut, responses=errors(403, 404))
def list_all_runs(
    environment: str | None = Query(default=None, max_length=255),
    filters: RunFilters = Depends(get_run_filters),
    paging: Paging = Depends(get_paging),
    principal: PrincipalRef = Depends(get_principal),
    service: RunService = Depends(get_run_service),
    authz: AuthorizationService = Depends(get_grant_authorization),
) -> RunPageOut:
    """List the runs of every environment you may read.

    Without `environment`, lists the runs of every environment where you hold `READ_ENVIRONMENT`,
    newest first, in one list. An environment you may not read is left out, so this is never a 403
    or a 404. With `environment`, it answers exactly what `GET /api/v1/environments/{env}/runs`
    answers, with its 403 and 404, in this body. Each run names its `environment` and comes without
    tasks. `sort` and `order` order the list as on the list of one environment. Send `next_cursor`
    back as `cursor` with the same filters and sort for the next page; a cursor of the list of one
    environment is refused with 422 here. Answers 404 when `repository` does not exist and 422 for a
    `limit` outside 1 to 1,000, an unknown status, trigger, `sort` or `order`, a `since` without a
    time zone, or a `cursor` this server did not issue for this list in this order.

    Parameters
    ----------
    environment
        Only this environment.
    filters
        The filters and the sort, the same for one environment and for every one.
    paging
        The page size, and where in the list the page starts.
    principal
        The authenticated caller.
    service
        The run service.
    authz
        The authorization service, asked what the caller may do on each run.

    Returns
    -------
    RunPageOut
        The runs and the cursor of the next page (`null` on the last).
    """
    return _run_page(environment, filters, paging, principal, service, authz)


@all_runs_router.get("/failed", response_model=FailedRunsOut, responses=errors(403, 404))
def list_failed_runs(
    environment: str | None = Query(default=None, max_length=255),
    paging: Paging = Depends(get_paging),
    principal: PrincipalRef = Depends(get_principal),
    service: RunService = Depends(get_run_service),
    authz: AuthorizationService = Depends(get_grant_authorization),
) -> FailedRunsOut:
    """List the jobs whose newest finished run failed.

    Lists, for every environment you may read (`READ_ENVIRONMENT`), each job whose newest finished
    run within the last seven days failed (or, for runs outside a job, each repository's), newest
    end first: the same rule as Home's Needs your attention, so the two never disagree. A later
    success or a later cancelled run hides an earlier failure. Each row names the run's first failed
    task and why it failed; a run that failed without a failed task has `task` and `failure` null
    and says why in `run.error_message`. An environment you may not read is left out, never refused.
    With `environment`, only its runs: 403 without `READ_ENVIRONMENT` on it and 404 when it does not
    exist. `next_cursor` is the `cursor` of the next page and `null` on the last. Answers 422 for a
    `limit` outside 1 to 1,000 or a `cursor` this server did not issue for this list.

    Parameters
    ----------
    environment
        Only this environment's runs.
    paging
        The page size, and where in the list the page starts.
    principal
        The authenticated caller.
    service
        The run service.
    authz
        The authorization service, asked what the caller may do on each run.

    Returns
    -------
    FailedRunsOut
        The rows and whether more were left out.
    """
    views, next_cursor = service.failed_page(
        principal, environment=environment, limit=paging.limit, cursor=paging.cursor
    )
    words = run_words(authz, principal, [view.run.environment for view in views])
    return FailedRunsOut(
        items=[
            FailedRunOut(
                run=run_out(view.run, words[view.run.environment]),
                task=view.task,
                failure=(
                    None if view.failure is None else FailureOut(**dataclasses.asdict(view.failure))
                ),
            )
            for view in views
        ],
        next_cursor=paging.next(next_cursor),
    )


def worker_out(w: WorkerView) -> WorkerOut:
    """Write a worker as the API shows it, in the worker list and the instance status.

    Parameters
    ----------
    w
        The worker.

    Returns
    -------
    WorkerOut
        The worker, run ids as text.
    """
    return WorkerOut(
        id=w.id,
        host=w.host,
        version=w.version,
        started_at=w.started_at,
        heartbeat_at=w.heartbeat_at,
        status=w.status,
        takes=w.takes,
        query_run_id=None if w.query_run_id is None else str(w.query_run_id),
        deploy_run_id=None if w.deploy_run_id is None else str(w.deploy_run_id),
        task_run_id=None if w.task_run_id is None else str(w.task_run_id),
        caches=None
        if w.caches is None or w.caches_measured_at is None
        else WorkerCachesOut(**dataclasses.asdict(w.caches), measured_at=w.caches_measured_at),
        memory=None
        if w.memory is None or w.memory_measured_at is None
        else WorkerMemoryOut(**dataclasses.asdict(w.memory), measured_at=w.memory_measured_at),
        replaced=w.replaced,
    )
