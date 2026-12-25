"""Run resources: `Client.runs`, `Client.scheduler` and `Client.workers`."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator, Sequence
from datetime import datetime
from typing import Any, cast

from lakana._http import (
    HttpTransport,
    csv_param,
    every_page,
    page_of,
    query_params,
    request_list,
    route_of_a_newer_server,
)
from lakana._models import (
    AttemptResources,
    FailedRun,
    Failure,
    ImpactUse,
    ImpactWarning,
    Notification,
    Page,
    PolicyWarning,
    Run,
    RunTask,
    SchedulerStatus,
    TaskAttempt,
    TaskHistoryEntry,
    TaskLog,
    WorkerCaches,
    WorkerInfo,
    WorkerMemory,
)
from lakana._routes import ROUTES
from lakana.errors import RunFailed
from lakana.resources.checks import _check_result_from_json
from lakana.resources.queries import _waiting_for_from_json

_FINISHED = frozenset({"succeeded", "failed", "cancelled"})
_LIST_ALL_INSTEAD = "list one environment with `lakana runs list --env ENV`"
"""What to do instead of `Runs.list()` of every environment against a server without it."""

_FAILED_INSTEAD = (
    "read the runs of one environment with `lakana runs list --env ENV --status failed`"
)
"""What to do instead of `Runs.failed` against a server without `GET /api/v1/runs/failed`."""


def _when(value: str | None) -> datetime | None:
    """Parse an optional ISO timestamp.

    Parameters
    ----------
    value
        The timestamp or `None`.

    Returns
    -------
    datetime or None
        The parsed value.
    """
    return datetime.fromisoformat(value) if value is not None else None


def _notification_from_json(data: dict[str, Any]) -> Notification:
    """Build a `Notification` from a `NotificationOut` body.

    Parameters
    ----------
    data
        The decoded body.

    Returns
    -------
    Notification
        The notification.
    """
    return Notification(
        id=data["id"],
        event=data["event"],
        state=data["state"],
        attempts=data["attempts"],
        max_attempts=data["max_attempts"],
        last_result=data["last_result"],
        delivered_at=_when(data["delivered_at"]),
        created_at=_when(data.get("created_at")),
    )


def _failure_from_json(data: object) -> Failure | None:
    """Build a `Failure` from the `failure` value of a task or an attempt.

    A failure is only a help for the reader, so a value that cannot be read never fails a
    command: anything but an object with a string `code`, `cause` and `next_step` is `None`.

    Parameters
    ----------
    data
        The decoded value, normally an object, or `None` (a task with no error, or a server that
        predates the field). Fields this SDK does not know are ignored; an unknown code is kept
        as is; a `connection` or `error_type` that is not text is `None`.

    Returns
    -------
    Failure or None
        The failure, or `None`.
    """
    if not isinstance(data, dict):
        return None
    code, cause, next_step = data.get("code"), data.get("cause"), data.get("next_step")
    if not (isinstance(code, str) and isinstance(cause, str) and isinstance(next_step, str)):
        return None
    connection, error_type = data.get("connection"), data.get("error_type")
    return Failure(
        code,
        cause,
        next_step,
        connection=connection if isinstance(connection, str) else None,
        error_type=error_type if isinstance(error_type, str) else None,
    )


def _policy_warnings_from_json(data: object) -> tuple[PolicyWarning, ...]:
    """Build the `policy_warnings` of a task.

    A warning is a help for the reader, so an entry that cannot be read never fails a command: it
    is left out.

    Parameters
    ----------
    data
        The decoded list, or `None` from a server that predates the field.

    Returns
    -------
    tuple of PolicyWarning
        The warnings that could be read, in order.
    """
    found: list[PolicyWarning] = []
    for entry in data if isinstance(data, list) else ():
        if not isinstance(entry, dict):
            continue
        texts = [entry.get(key) for key in ("kind", "column", "change", "policy_id", "message")]
        if all(isinstance(t, str) for t in texts):
            kind, column, change, policy_id, message = cast(list[str], texts)
            found.append(PolicyWarning(kind, column, change, policy_id, message))
    return tuple(found)


def _impact_warnings_from_json(data: object) -> tuple[ImpactWarning, ...]:
    """Build the `impact_warnings` of a task.

    A warning is a help for the reader, so an entry that cannot be read never fails a command: it
    is left out, and so is a use that cannot be read.

    Parameters
    ----------
    data
        The decoded list, or `None` from a server that predates the field.

    Returns
    -------
    tuple of ImpactWarning
        The warnings that could be read, in order.
    """
    found: list[ImpactWarning] = []
    for entry in data if isinstance(data, list) else ():
        if not isinstance(entry, dict):
            continue
        table, column, message = entry.get("table"), entry.get("column"), entry.get("message")
        if not (isinstance(table, str) and isinstance(column, str) and isinstance(message, str)):
            continue
        uses: list[ImpactUse] = []
        raw = entry.get("uses")
        for use in raw if isinstance(raw, list) else ():
            texts = (
                [use.get(key) for key in ("kind", "name", "repository")]
                if isinstance(use, dict)
                else []
            )
            if texts and all(isinstance(t, str) for t in texts):
                kind, name, repository = cast(list[str], texts)
                uses.append(ImpactUse(kind, name, repository))
        found.append(ImpactWarning(table, column, tuple(uses), message))
    return tuple(found)


def _run_from_json(data: dict[str, Any]) -> Run:
    """Build a `Run` from a `RunOut` body.

    Parameters
    ----------
    data
        The decoded body.

    Returns
    -------
    Run
        The run.
    """
    return Run(
        id=data["id"],
        environment=data["environment"],
        repository=data["repository"],
        project_version_id=data["project_version_id"],
        commit_sha=data["commit_sha"],
        kind=data["kind"],
        status=data["status"],
        cancel_requested=data["cancel_requested"],
        triggered_by=data["triggered_by"],
        run_as=data["run_as"],
        resumed_from_run_id=data["resumed_from_run_id"],
        selection=data["selection"],
        error_message=data["error_message"],
        created_at=datetime.fromisoformat(data["created_at"]),
        started_at=_when(data["started_at"]),
        finished_at=_when(data["finished_at"]),
        tasks=[
            RunTask(
                asset=t["asset"],
                status=t["status"],
                attempt=t["attempt"],
                max_attempts=t["max_attempts"],
                timeout_seconds=t["timeout_seconds"],
                next_attempt_at=_when(t["next_attempt_at"]),
                started_at=_when(t["started_at"]),
                finished_at=_when(t["finished_at"]),
                error_message=t["error_message"],
                query_run_id=t["query_run_id"],
                rows_written=t["rows_written"],
                waiting_for=_waiting_for_from_json(t.get("waiting_for")),
                kind=t.get("kind", "asset"),
                checks=tuple(_check_result_from_json(c) for c in t.get("checks", ())),
                hidden_checks=t.get("hidden_checks", 0),
                kept_check=t.get("kept_check", False),
                setting_back=t.get("setting_back", False),
                failure=_failure_from_json(t.get("failure")),
                schema_note=note if isinstance(note := t.get("schema_note"), str) else None,
                policy_warnings=_policy_warnings_from_json(t.get("policy_warnings")),
                impact_warnings=_impact_warnings_from_json(t.get("impact_warnings")),
                attempts=tuple(
                    AttemptResources(
                        attempt=a["attempt"],
                        peak_memory_bytes=a.get("peak_memory_bytes"),
                        cpu_seconds=a.get("cpu_seconds"),
                        bytes_read=a.get("bytes_read"),
                        engine_version=a.get("engine_version"),
                        lakana_version=a.get("lakana_version"),
                    )
                    for a in t.get("attempts", ())
                ),
            )
            for t in data["tasks"]
        ],
        job=data.get("job"),
        trigger=data.get("trigger"),
        scheduled_for=_when(data.get("scheduled_for")),
        missed=data.get("missed", 0),
        notifications=[_notification_from_json(n) for n in data.get("notifications", ())],
        failed_tasks=data.get("failed_tasks", 0),
        actions=tuple(data.get("actions", [])),
        total_tasks=data.get("total_tasks", 0),
        ended_tasks=data.get("ended_tasks", 0),
        drift_due=data.get("drift_due", 0),
    )


def _task_history_entry_from_json(data: dict[str, Any]) -> TaskHistoryEntry:
    """Build a `TaskHistoryEntry` from one entry of a task's history.

    Parameters
    ----------
    data
        The entry.

    Returns
    -------
    TaskHistoryEntry
        The attempt.
    """
    return TaskHistoryEntry(
        run_id=data["run_id"],
        attempt=data["attempt"],
        status=data["status"],
        started_at=datetime.fromisoformat(data["started_at"]),
        finished_at=_when(data["finished_at"]),
        duration_seconds=data["duration_seconds"],
        peak_memory_bytes=data.get("peak_memory_bytes"),
        cpu_seconds=data.get("cpu_seconds"),
        bytes_read=data.get("bytes_read"),
        engine_version=data.get("engine_version"),
        lakana_version=data.get("lakana_version"),
        failure_code=data.get("failure_code"),
    )


def _failed_run_from_json(data: dict[str, Any]) -> FailedRun:
    """Build a `FailedRun` from one entry of the list of failed runs.

    Parameters
    ----------
    data
        The entry.

    Returns
    -------
    FailedRun
        The run, its first failed task and why it failed.
    """
    return FailedRun(
        run=_run_from_json(data["run"]),
        task=data["task"],
        failure=_failure_from_json(data["failure"]),
    )


class Runs:
    """Start, follow, cancel and resume runs.

    Parameters
    ----------
    transport
        The HTTP transport.
    """

    def __init__(self, transport: HttpTransport) -> None:
        self._transport = transport

    def start(
        self,
        environment: str,
        repository: str,
        *,
        select: Sequence[str] = (),
        upstream: bool = False,
        downstream: bool = False,
    ) -> Run:
        """Start a run of the deployed project version (needs `RUN`).

        Parameters
        ----------
        environment
            Environment name.
        repository
            Repository name.
        select
            Shell-glob patterns over dotted table names; empty runs everything.
        upstream
            Add every ancestor of the matched assets.
        downstream
            Add every descendant of the matched assets.

        Returns
        -------
        Run
            The queued run.

        Raises
        ------
        lakana.errors.Conflict
            If a run is already active (its id is in the message), or no run
            principal is bound in a protected environment.
        lakana.errors.ValidationError
            If a pattern matches nothing.
        """
        response = self._transport.request(
            ROUTES["runs.start"],
            path_params={"env": environment},
            json={
                "repository": repository,
                "select": list(select),
                "upstream": upstream,
                "downstream": downstream,
            },
        )
        return _run_from_json(response.json())

    # `list` and `iter` take the same filters and each documents them: a public method states its
    # own parameters.
    # jscpd:ignore-start
    def list(
        self,
        environment: str | None = None,
        *,
        repository: str | None = None,
        status: str | Sequence[str] | None = None,
        trigger: str | Sequence[str] | None = None,
        job: str | None = None,
        since: datetime | None = None,
        sort: str | None = None,
        order: str | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> Page[Run]:
        """List one page of the runs of an environment, or of every environment, without tasks.

        `iter` walks every page. Without `environment`, the list spans the environments where
        you hold `READ_ENVIRONMENT`; one where you do not is left out, so that list is never
        refused for a missing right. Each run names its `environment`.

        Parameters
        ----------
        environment
            The environment; `None` for every environment you may read.
        repository
            Only this repository's runs.
        status
            Only runs in this status or one of these (``queued``, ``running``, ``succeeded``,
            ``failed``, ``cancelled``).
        trigger
            Only runs started this way or one of these (``schedule``, ``on_demand``,
            ``deploy``).
        job
            Only runs of this job.
        since
            Only runs created at or after this time, which needs a time zone.
        sort
            What the runs are sorted by: ``created`` (the default), ``name`` (the job's, else
            the repository's, in any letter case), ``status``, ``environment``, ``trigger``,
            ``duration`` (the longest first) or ``tasks`` (the most first); runs of one value
            come newest first. Send the same sort with every page.
        order
            ``asc`` or ``desc``; by default ``desc`` for ``created``, ``asc`` for the others.
        limit
            Most runs returned (1 to 1,000); `None` leaves it to the server (100).
        cursor
            A previous page's `next_cursor`. Send the same filters with every page.

        Returns
        -------
        Page of Run
            The runs, newest first, and the cursor of the next page (`None` on the last).

        Raises
        ------
        lakana.errors.PermissionDenied
            With `environment`, if you may not read it.
        lakana.errors.NotFound
            If `environment` or `repository` does not exist; or, without `environment` and with
            a sentence saying so, if the server is older than this package and has no
            `GET /api/v1/runs`.
        lakana.errors.ValidationError
            If `environment` is empty, `limit` is outside 1 to 1,000, a filter value is unknown,
            `since` has no time zone, or `cursor` is not one the server issued for this list.
        """
        response = request_list(
            self._transport,
            one=ROUTES["runs.list"],
            every=ROUTES["runs.list_all"],
            environment=environment,
            params=query_params(
                repository=repository,
                status=csv_param(status),
                trigger=csv_param(trigger),
                job=job,
                since=None if since is None else since.isoformat(),
                sort=sort,
                order=order,
                limit=limit,
                cursor=cursor,
            ),
            instead=_LIST_ALL_INSTEAD,
        )
        return page_of(response, _run_from_json)

    def iter(
        self,
        environment: str | None = None,
        *,
        repository: str | None = None,
        status: str | Sequence[str] | None = None,
        trigger: str | Sequence[str] | None = None,
        job: str | None = None,
        since: datetime | None = None,
        sort: str | None = None,
        order: str | None = None,
        page_size: int = 100,
    ) -> Iterator[Run]:
        """Yield every matching run of an environment, or of every environment, page by page.

        Parameters
        ----------
        environment
            The environment; `None` for every environment you may read.
        repository
            Only this repository's runs.
        status
            Only runs in this status or one of these.
        trigger
            Only runs started this way or one of these.
        job
            Only runs of this job.
        since
            Only runs created at or after this time, which needs a time zone.
        sort
            What the runs are sorted by: ``created`` (the default), ``name`` (the job's, else
            the repository's, in any letter case), ``status``, ``environment``, ``trigger``,
            ``duration`` (the longest first) or ``tasks`` (the most first); runs of one value
            come newest first. Send the same sort with every page.
        order
            ``asc`` or ``desc``; by default ``desc`` for ``created``, ``asc`` for the others.
        page_size
            Runs per request (1 to 1,000).

        Returns
        -------
        Iterator of Run
            Each run, once, in the order of `list`; raises as `list` does.
        """
        return every_page(
            lambda cursor: self.list(
                environment,
                repository=repository,
                status=status,
                trigger=trigger,
                job=job,
                since=since,
                sort=sort,
                order=order,
                limit=page_size,
                cursor=cursor,
            )
        )

    # jscpd:ignore-end

    def failed(
        self, *, environment: str | None = None, limit: int | None = None, cursor: str | None = None
    ) -> Page[FailedRun]:
        """List one page of the jobs whose newest finished run failed, newest end first.

        `iter_failed` walks every page.

        It spans every environment you may read, unless `environment` names one. The rule is
        Home's "Needs your attention": per job (or per repository, for runs of no
        job) the newest finished run of the last seven days, kept when it failed; a later
        cancelled run hides an earlier failure. Each entry names the first failed task and its
        failure; a run that failed without a failed task has neither, and its `error_message`
        says why.

        Parameters
        ----------
        environment
            Only this environment; then a missing right or environment is refused as by `list`.
        limit
            Most entries returned (1 to 1,000); `None` leaves it to the server (100).
        cursor
            A previous page's `next_cursor`. Send the same `environment` with every page.

        Returns
        -------
        Page of FailedRun
            The entries, newest end first, and the cursor of the next page (`None` on the last).

        Raises
        ------
        lakana.errors.PermissionDenied
            With `environment`, if you may not read it.
        lakana.errors.NotFound
            If `environment` does not exist; or, with a sentence saying so, if the server is
            older than this package and has no `GET /api/v1/runs/failed`.
        lakana.errors.ValidationError
            If `environment` is empty, `limit` is outside 1 to 1,000 or `cursor` is not one the
            server issued for this list.
        """
        with route_of_a_newer_server("GET /api/v1/runs/failed", _FAILED_INSTEAD):
            response = self._transport.request(
                ROUTES["runs.failed"],
                params=query_params(environment=environment, limit=limit, cursor=cursor),
            )
        return page_of(response, _failed_run_from_json)

    def iter_failed(
        self, *, environment: str | None = None, page_size: int = 100
    ) -> Iterator[FailedRun]:
        """Yield every job whose newest finished run failed, fetching pages as needed.

        Parameters
        ----------
        environment
            Only this environment.
        page_size
            Entries per request (1 to 1,000).

        Returns
        -------
        Iterator of FailedRun
            Each entry, once, the newest end first; raises as `failed` does.
        """
        return every_page(
            lambda cursor: self.failed(environment=environment, limit=page_size, cursor=cursor)
        )

    def get(self, environment: str, run_id: str) -> Run:
        """Show one run with its tasks.

        Parameters
        ----------
        environment
            Environment name.
        run_id
            The run.

        Returns
        -------
        Run
            The run.
        """
        response = self._transport.request(
            ROUTES["runs.get"], path_params={"env": environment, "run_id": run_id}
        )
        return _run_from_json(response.json())

    def cancel(self, environment: str, run_id: str) -> Run:
        """Request cancellation.

        Parameters
        ----------
        environment
            Environment name.
        run_id
            The run.

        Returns
        -------
        Run
            The run with `cancel_requested`.
        """
        response = self._transport.request(
            ROUTES["runs.cancel"], path_params={"env": environment, "run_id": run_id}
        )
        return _run_from_json(response.json())

    def resume(self, environment: str, run_id: str) -> Run:
        """Start a new run over a finished run's failed, upstream_failed and cancelled tasks.

        Parameters
        ----------
        environment
            Environment name.
        run_id
            The finished run.

        Returns
        -------
        Run
            The new run.
        """
        response = self._transport.request(
            ROUTES["runs.resume"], path_params={"env": environment, "run_id": run_id}
        )
        return _run_from_json(response.json())

    def task_history(
        self,
        environment: str,
        job: str,
        task: str,
        *,
        repository: str | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> Page[TaskHistoryEntry]:
        """List one page of the attempts of a task of a job across runs, newest first.

        `iter_task_history` walks every page.

        Each entry carries what the attempt used, so a task whose memory climbs from run to
        run shows up. A figure that was not measured is `None`.

        Parameters
        ----------
        environment
            Environment name.
        job
            The job's name.
        task
            The task's dotted table name.
        repository
            The repository; needed only when several repositories ran a job of this name.
        limit
            Most attempts returned (1 to 1,000); `None` leaves it to the server (100).
        cursor
            A previous page's `next_cursor`.

        Returns
        -------
        Page of TaskHistoryEntry
            The attempts, and the cursor for the next page (`None` on the last).

        Raises
        ------
        lakana.errors.NotFound
            If the job or task is unknown: no deployed project declares it and no run attempted it.
            A declared task that has not run yet gives an empty page.
        lakana.errors.Conflict
            If several repositories ran the job and none was named.
        lakana.errors.ValidationError
            If `limit` is outside 1 to 1,000 or `cursor` is not one the server issued.
        """
        response = self._transport.request(
            ROUTES["runs.task_history"],
            path_params={"env": environment, "job": job, "task": task},
            params=query_params(repository=repository, limit=limit, cursor=cursor),
        )
        return page_of(response, _task_history_entry_from_json)

    def iter_task_history(
        self,
        environment: str,
        job: str,
        task: str,
        *,
        repository: str | None = None,
        page_size: int = 100,
    ) -> Iterator[TaskHistoryEntry]:
        """Yield every attempt of a task of a job across runs, fetching pages as needed.

        Parameters
        ----------
        environment
            Environment name.
        job
            The job's name.
        task
            The task's dotted table name.
        repository
            The repository; needed only when several repositories ran a job of this name.
        page_size
            Attempts per request (1 to 1,000).

        Returns
        -------
        Iterator of TaskHistoryEntry
            Each attempt, once, newest first; raises as `task_history` does.
        """
        return every_page(
            lambda cursor: self.task_history(
                environment, job, task, repository=repository, limit=page_size, cursor=cursor
            )
        )

    def log(
        self, environment: str, run_id: str, asset: str, *, offset: int | None = None
    ) -> TaskLog:
        """Return a task's free-text log and attempts, all of it or from a byte offset.

        To follow a log, pass the previous answer's `next_offset` as `offset`: each byte then
        travels once. One answer carries at most 1 MiB; `more` says whether to ask again at once.

        Parameters
        ----------
        environment
            Environment name.
        run_id
            The run.
        asset
            The task's dotted table name.
        offset
            The byte to read from; `None` returns the whole log.

        Returns
        -------
        TaskLog
            Text, where it ends in the stored log (`next_offset`), whether more is stored,
            whether the task is finished and its log read to the end, and attempts.
        """
        response = self._transport.request(
            ROUTES["runs.log"],
            path_params={"env": environment, "run_id": run_id, "asset": asset},
            params=query_params(offset=offset),
        )
        data = response.json()
        return TaskLog(
            run_id=data["run_id"],
            asset=data["asset"],
            text=data["text"],
            next_offset=data["next_offset"],
            more=data["more"],
            complete=data["complete"],
            reset=data["reset"],
            attempts=[
                TaskAttempt(
                    attempt=a["attempt"],
                    worker=a["worker"],
                    started_at=datetime.fromisoformat(a["started_at"]),
                    finished_at=_when(a["finished_at"]),
                    outcome=a["outcome"],
                    rows_written=a["rows_written"],
                    error_message=a["error_message"],
                    failure=_failure_from_json(a.get("failure")),
                    peak_memory_bytes=a.get("peak_memory_bytes"),
                    cpu_seconds=a.get("cpu_seconds"),
                    bytes_read=a.get("bytes_read"),
                    engine_version=a.get("engine_version"),
                    lakana_version=a.get("lakana_version"),
                )
                for a in data["attempts"]
            ],
        )

    def wait(
        self,
        environment: str,
        run_id: str,
        *,
        timeout: float | None = None,
        poll_interval: float = 1.0,
        max_interval: float = 5.0,
        on_update: Callable[[Run], None] | None = None,
    ) -> Run:
        """Poll a run until it finishes and the drift its writes queued is judged.

        The scheduler finishes a run once its tasks have ended; the worker that ran a task
        profiles the table and model drift the task's writes queued right after it. So a run
        is waited for until it is finished and `Run.drift_due` is 0, and a drift read that
        follows sees the run's results. That is usually seconds after the run, at most one
        task's own profiling (10 profiles of up to 2 minutes each); `timeout` bounds the
        whole wait.

        Parameters
        ----------
        environment
            Environment name.
        run_id
            The run.
        timeout
            Seconds to keep polling, or `None` for no limit.
        poll_interval
            First interval, doubling up to `max_interval`.
        max_interval
            Largest interval.
        on_update
            Called with every polled state (progress display).

        Returns
        -------
        Run
            The run, once `succeeded` with no drift due.

        Raises
        ------
        lakana.errors.RunFailed
            If it ends `failed` or `cancelled` (once no drift is due).
        TimeoutError
            If `timeout` elapses first; the run, or the profiling of its drift, keeps going
            server-side.
        """
        deadline = None if timeout is None else time.monotonic() + timeout
        interval = poll_interval
        while True:
            run = self.get(environment, run_id)
            if on_update is not None:
                on_update(run)
            finished = run.status in _FINISHED
            if finished and not run.drift_due:
                if run.status == "succeeded":
                    return run
                raise RunFailed(f"Run {run_id} {run.status}", run)
            if deadline is not None and time.monotonic() >= deadline:
                if finished:
                    raise TimeoutError(
                        f"Run {run_id} {run.status}, but its drift was still being judged "
                        f"after {timeout}s ({run.drift_due} "
                        f"{'profile' if run.drift_due == 1 else 'profiles'} due)"
                    )
                raise TimeoutError(f"Run {run_id} still {run.status} after {timeout}s")
            time.sleep(interval)
            interval = min(interval * 2, max_interval)


class Scheduler:
    """The scheduler role's status (admin).

    Parameters
    ----------
    transport
        The HTTP transport.
    """

    def __init__(self, transport: HttpTransport) -> None:
        self._transport = transport

    def status(self) -> SchedulerStatus:
        """Report the holder and the queue lengths.

        Returns
        -------
        SchedulerStatus
            Holder, heartbeat and counts.
        """
        data = self._transport.request(ROUTES["scheduler.status"]).json()
        return SchedulerStatus(
            holder=data["holder"],
            heartbeat_at=_when(data["heartbeat_at"]),
            active_runs=data["active_runs"],
            pending=data["pending"],
            ready=data["ready"],
            running=data["running"],
        )


def _caches(data: object) -> WorkerCaches | None:
    """Read the cache sizes of a listed worker.

    Parameters
    ----------
    data
        The entry's `caches`: an object, `null`, or absent from a server of an earlier release.

    Returns
    -------
    WorkerCaches or None
        `None` unless it is an object.
    """
    if not isinstance(data, dict):
        return None
    return WorkerCaches(
        environments_bytes=data["environments_bytes"],
        packages_bytes=data["packages_bytes"],
        tasks_bytes=data["tasks_bytes"],
        complete=data["complete"],
        measured_at=datetime.fromisoformat(data["measured_at"]),
        packages_limit_bytes=data.get("packages_limit_bytes"),
    )


def _memory(data: object) -> WorkerMemory | None:
    """Read a worker's memory figures.

    Parameters
    ----------
    data
        The entry's `memory`: an object, `null`, or absent from a server of an earlier release.

    Returns
    -------
    WorkerMemory or None
        `None` unless it is an object.
    """
    if not isinstance(data, dict):
        return None
    return WorkerMemory(
        used_bytes=data["used_bytes"],
        limit_bytes=data["limit_bytes"],
        measured_at=datetime.fromisoformat(data["measured_at"]),
    )


def _worker_info(item: dict[str, Any]) -> WorkerInfo:
    """Read one worker as the server lists it (`WorkerOut`).

    Parameters
    ----------
    item
        The JSON object.

    Returns
    -------
    WorkerInfo
        The worker; `takes` is `all` when a server of an earlier release sends none.
    """
    return WorkerInfo(
        id=item["id"],
        host=item["host"],
        version=item["version"],
        started_at=datetime.fromisoformat(item["started_at"]),
        heartbeat_at=datetime.fromisoformat(item["heartbeat_at"]),
        status=item["status"],
        takes=item["takes"] if isinstance(item.get("takes"), str) else "all",
        query_run_id=item["query_run_id"],
        deploy_run_id=item["deploy_run_id"],
        task_run_id=item["task_run_id"],
        caches=_caches(item.get("caches")),
        memory=_memory(item.get("memory")),
        replaced=item.get("replaced") is True,
    )


class Workers:
    """The workers of this instance (admin).

    Parameters
    ----------
    transport
        The HTTP transport.
    """

    def __init__(self, transport: HttpTransport) -> None:
        self._transport = transport

    def list(self, *, limit: int | None = None, cursor: str | None = None) -> Page[WorkerInfo]:
        """List one page of the registered workers, by id.

        `iter` walks every page. A worker is `alive` while its heartbeat is younger than the
        server's lease and `lost` after that; a lost worker's row is kept for an hour. Each entry
        shows the run ids of what the worker is doing (a query, a deploy, a pipeline task), never
        SQL, and `takes` says which work it takes: `all`, `interactive` or `pipeline` (`all` when
        the server is of an earlier release and sends none). `caches` has the sizes of the worker's
        caches, `memory` the memory it last reported.

        Parameters
        ----------
        limit
            Most workers returned (1 to 1,000); `None` leaves it to the server (100).
        cursor
            A previous page's `next_cursor`.

        Returns
        -------
        Page of WorkerInfo
            The workers, and the cursor of the next page (`None` on the last).

        Raises
        ------
        lakana.errors.PermissionDenied
            Without `MANAGE_ENVIRONMENT` on the instance (as `scheduler.status`).
        """
        response = self._transport.request(
            ROUTES["workers.list"], params=query_params(limit=limit, cursor=cursor)
        )
        return page_of(response, _worker_info)

    def iter(self, *, page_size: int = 100) -> Iterator[WorkerInfo]:
        """Yield every registered worker, fetching pages as needed.

        Parameters
        ----------
        page_size
            Workers per request (1 to 1,000).

        Returns
        -------
        Iterator of WorkerInfo
            Each registered worker, once; raises as `list` does.
        """
        return every_page(lambda cursor: self.list(limit=page_size, cursor=cursor))
