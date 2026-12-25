"""Job resources: `Client.jobs`."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime
from typing import Any

from lakana._http import HttpTransport, every_page, page_of, query_params
from lakana._models import Delivery, Job, JobNotify, JobStart, Page, Trigger, WaitingStart
from lakana._routes import ROUTES
from lakana.resources.queries import _waiting_for_from_json
from lakana.resources.runs import _notification_from_json, _run_from_json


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


def _trigger_from_json(data: dict[str, Any]) -> Trigger:
    """Build a `Trigger` from a `TriggerOut` body.

    Parameters
    ----------
    data
        The decoded trigger.

    Returns
    -------
    Trigger
        The trigger.
    """
    return Trigger(
        kind=data["kind"],
        cron=data.get("cron"),
        timezone=data.get("timezone"),
        paused=data.get("paused"),
        next_run_at=_when(data.get("next_run_at")),
    )


def _notify_from_json(data: dict[str, Any] | None) -> JobNotify | None:
    """Build a `JobNotify` from a `NotifyOut` body.

    Parameters
    ----------
    data
        The decoded notification, or `None`.

    Returns
    -------
    JobNotify or None
        The notification; `None` for none. The secret is `None` when the key is absent.
    """
    if data is None:
        return None
    return JobNotify(format=data["format"], events=tuple(data["events"]), secret=data.get("secret"))


def _job_from_json(data: dict[str, Any]) -> Job:
    """Build a `Job` from a `JobOut` body.

    Parameters
    ----------
    data
        The decoded body.

    Returns
    -------
    Job
        The job.
    """
    return Job(
        name=data["name"],
        environment=data["environment"],
        repository=data["repository"],
        select=tuple(data["select"]),
        upstream=data["upstream"],
        downstream=data["downstream"],
        state=data["state"],
        next_run_local=data["next_run_local"],
        waiting_for=_waiting_for_from_json(data.get("waiting_for")),
        waits_for_run_id=data["waits_for_run_id"],
        last_run_id=data["last_run_id"],
        last_run_status=data["last_run_status"],
        last_run_trigger=data["last_run_trigger"],
        last_run_at=_when(data["last_run_at"]),
        triggers=tuple(_trigger_from_json(item) for item in data.get("triggers", [])),
        actions=tuple(data.get("actions", [])),
        commit_sha=data.get("commit_sha"),
        source_url=data.get("source_url"),
        notify=_notify_from_json(data.get("notify")),
        waiting_since=_when(data.get("waiting_since")),
        waiting_trigger=data.get("waiting_trigger"),
        paused_by=data.get("paused_by"),
        paused_at=_when(data.get("paused_at")),
    )


def _waiting_start_from_json(data: dict[str, Any]) -> WaitingStart:
    """Build a `WaitingStart` from a `WaitingStartOut` body.

    Parameters
    ----------
    data
        The decoded body.

    Returns
    -------
    WaitingStart
        The waiting start.
    """
    return WaitingStart(
        job=data["job"],
        waits_for_run_id=data["waits_for_run_id"],
        trigger=data["trigger"],
        requested_at=datetime.fromisoformat(data["requested_at"]),
        requested_by=data["requested_by"],
        scheduled_for=_when(data["scheduled_for"]),
        missed=data["missed"],
        merged=data["merged"],
        message=data["message"],
    )


class Jobs:
    """List the jobs of a project, start one, pause and resume its schedule.

    Parameters
    ----------
    transport
        The HTTP transport.
    """

    def __init__(self, transport: HttpTransport) -> None:
        self._transport = transport

    def list(
        self,
        environment: str,
        *,
        repository: str | None = None,
        sort: str | None = None,
        order: str | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> Page[Job]:
        """List one page of the jobs of the deployed repositories (needs `READ_ENVIRONMENT`).

        `iter` walks every page.

        Parameters
        ----------
        environment
            The environment.
        repository
            Only this repository's jobs.
        sort
            What the jobs are sorted by: ``name``, ``status`` (the last run's), ``last_run``,
            ``next_run``, ``repository`` or ``environment``; a job without a value comes last.
            Without it (and `order`), by repository, then name.
        order
            ``asc`` or ``desc``; by default ``desc`` for ``last_run``, ``asc`` for the others.
        limit
            Most jobs returned (1 to 1,000); `None` leaves it to the server (100).
        cursor
            A previous page's `next_cursor`. Send the same filter and sort with every page.

        Returns
        -------
        Page of Job
            The jobs, by repository, then name, unless sorted otherwise, and the cursor of the next
            page (`None` on the last).
        """
        response = self._transport.request(
            ROUTES["jobs.list"],
            path_params={"env": environment},
            params=query_params(
                repository=repository, sort=sort, order=order, limit=limit, cursor=cursor
            ),
        )
        return page_of(response, _job_from_json)

    def iter(
        self,
        environment: str,
        *,
        repository: str | None = None,
        sort: str | None = None,
        order: str | None = None,
        page_size: int = 100,
    ) -> Iterator[Job]:
        """Yield every job of the deployed repositories, fetching pages as needed.

        Parameters
        ----------
        environment
            The environment.
        repository
            Only this repository's jobs.
        sort
            What the jobs are sorted by; `list` names the choices.
        order
            ``asc`` or ``desc``, with the default of `list`.
        page_size
            Jobs per request (1 to 1,000).

        Returns
        -------
        Iterator of Job
            Each job, once, by repository, then name, unless sorted otherwise; raises as `list`
            does.
        """
        return every_page(
            lambda cursor: self.list(
                environment,
                repository=repository,
                sort=sort,
                order=order,
                limit=page_size,
                cursor=cursor,
            )
        )

    def get(self, environment: str, job: str, *, repository: str | None = None) -> Job:
        """Show one job with its triggers (needs `READ_ENVIRONMENT`).

        Parameters
        ----------
        environment
            Environment name.
        job
            The job's name.
        repository
            Repository name; needed only when several repositories declare a job of this name.

        Returns
        -------
        Job
            The job, as `list` returns it.

        Raises
        ------
        lakana.errors.NotFound
            If the job does not exist; the message lists the jobs that do.
        lakana.errors.Conflict
            If several repositories declare it and none was named.
        """
        response = self._transport.request(
            ROUTES["jobs.get"],
            path_params={"env": environment, "job": job},
            params={"repository": repository} if repository is not None else None,
        )
        return _job_from_json(response.json())

    def start(self, environment: str, repository: str, job: str) -> JobStart:
        """Start a job, or let the start wait for the active run of its project (needs `RUN`).

        A paused job can be started. The run principal follows the rules of `Runs.start`.

        Parameters
        ----------
        environment
            Environment name.
        repository
            Repository name.
        job
            The job's name.

        Returns
        -------
        JobStart
            The queued run (`run`), or the waiting start (`waiting`) with the run it waits for.

        Raises
        ------
        lakana.errors.NotFound
            If the job does not exist; the message lists the jobs that do.
        lakana.errors.Conflict
            If no run principal is bound in a protected environment.
        """
        response = self._transport.request(
            ROUTES["jobs.start"],
            path_params={"env": environment, "job": job},
            json={"repository": repository},
        )
        body = response.json()
        return JobStart(
            run=_run_from_json(body["run"]) if body.get("run") is not None else None,
            waiting=(
                _waiting_start_from_json(body["waiting"])
                if body.get("waiting") is not None
                else None
            ),
        )

    def pause(self, environment: str, repository: str, job: str) -> Job:
        """Pause a job's schedule (needs `DEPLOY` on the environment).

        A waiting start is kept and still happens; a start by hand still works.

        Parameters
        ----------
        environment
            Environment name.
        repository
            Repository name.
        job
            The job's name.

        Returns
        -------
        Job
            The job.

        Raises
        ------
        lakana.errors.Conflict
            If the job has no schedule, so there is nothing to pause.
        """
        response = self._transport.request(
            ROUTES["jobs.pause"],
            path_params={"env": environment, "job": job},
            json={"repository": repository},
        )
        return _job_from_json(response.json())

    def resume(self, environment: str, repository: str, job: str) -> Job:
        """Resume a job's schedule from now (needs `DEPLOY` on the environment).

        The times missed while it was paused do not fire.

        Parameters
        ----------
        environment
            Environment name.
        repository
            Repository name.
        job
            The job's name.

        Returns
        -------
        Job
            The job.
        """
        response = self._transport.request(
            ROUTES["jobs.resume"],
            path_params={"env": environment, "job": job},
            json={"repository": repository},
        )
        return _job_from_json(response.json())

    def notify_test(self, environment: str, repository: str, job: str) -> str:
        """Queue a test message to a job's webhook (needs `DEPLOY` on the environment).

        A worker sends it like any notification, with clearly fake run data. Read the result
        with `delivery`.

        Parameters
        ----------
        environment
            Environment name.
        repository
            Repository name.
        job
            The job's name.

        Returns
        -------
        str
            The delivery's id.

        Raises
        ------
        lakana.errors.NotFound
            If the job does not exist; the message lists the jobs that do.
        lakana.errors.Conflict
            If the job has no ``notify:`` in the environment.
        """
        response = self._transport.request(
            ROUTES["jobs.notify_test"],
            path_params={"env": environment, "job": job},
            json={"repository": repository},
        )
        return response.json()["delivery_id"]

    def delivery(self, environment: str, delivery_id: str) -> Delivery:
        """Read one notification delivery (needs `DEPLOY`, `RUN` or `READ_ENVIRONMENT`).

        Parameters
        ----------
        environment
            Environment name.
        delivery_id
            The delivery, as `notify_test` returned it.

        Returns
        -------
        Delivery
            Its state, attempts and short result.

        Raises
        ------
        lakana.errors.NotFound
            If the delivery does not exist in the environment.
        """
        response = self._transport.request(
            ROUTES["jobs.delivery"],
            path_params={"env": environment, "delivery_id": delivery_id},
        )
        data = response.json()
        return Delivery(
            **vars(_notification_from_json(data)),
            job=data["job"],
            repository=data["repository"],
            next_attempt_at=_when(data["next_attempt_at"]),
        )
