"""Deploy resources: `Client.deploys`, `.deployments`, `.project_versions`, `.orphans`."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from datetime import datetime
from typing import Any

from lakana._http import HttpTransport, every_page, json_page, page_of, query_params, request_list
from lakana._models import (
    AbTestChange,
    Deploy,
    DeployAccepted,
    DeployCredential,
    DeployJobStart,
    Deployment,
    Orphan,
    OrphanPage,
    Page,
    PointerMove,
    ProjectVersion,
    StoredCredential,
)
from lakana._routes import ROUTES
from lakana.errors import DeployFailed, JobStartsNotRecorded
from lakana.resources.queries import _waiting_for_from_json
from lakana.resources.tables import _actions_from_json

_LIST_ALL_INSTEAD = "list one environment with `lakana deploys list --env ENV`"
"""What to do instead of `Deploys.list()` of every environment against a server without it."""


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


def _job_start_from_json(item: dict[str, Any]) -> DeployJobStart:
    """Build a `DeployJobStart` from a `DeployJobStartOut` body.

    Parameters
    ----------
    item
        The decoded entry.

    Returns
    -------
    DeployJobStart
        The entry.
    """
    return DeployJobStart(
        job=item["job"],
        outcome=item["outcome"],
        run_id=item.get("run_id"),
        waits_for_run_id=item.get("waits_for_run_id"),
        reason=item.get("reason"),
        message=item.get("message"),
    )


def _deploy_from_json(data: dict[str, Any]) -> Deploy:
    """Build a `Deploy` from a `DeployOut` body.

    Parameters
    ----------
    data
        The decoded body.

    Returns
    -------
    Deploy
        The run.
    """
    return Deploy(
        id=data["id"],
        environment=data["environment"],
        repository=data["repository"],
        kind=data["kind"],
        status=data["status"],
        requested_ref=data["requested_ref"],
        resolved_sha=data["resolved_sha"],
        rollback_to_project_version_id=data["rollback_to_project_version_id"],
        error_message=data["error_message"],
        diff=data["diff"],
        project_version_id=data["project_version_id"],
        principal_id=data["principal_id"],
        created_at=datetime.fromisoformat(data["created_at"]),
        started_at=_when(data["started_at"]),
        finished_at=_when(data["finished_at"]),
        hidden_adopted=data.get("hidden_adopted", 0),
        checks=data.get("checks"),
        warnings=tuple(data.get("warnings", ())),
        waiting_for=_waiting_for_from_json(data.get("waiting_for")),
        job_starts=tuple(_job_start_from_json(item) for item in data.get("job_starts", ())),
        actions=tuple(data.get("actions", [])),
        submitted_by=data.get("submitted_by"),
        jobs=None if data.get("jobs") is None else tuple(data["jobs"]),
        commit_subject=data.get("commit_subject"),
        credentials=tuple(
            DeployCredential(
                path=item["path"], line=item["line"], rule=item["rule"], excused=item.get("excused")
            )
            for item in data.get("credentials", ())
        ),
        pointer_moves=tuple(
            PointerMove(
                model=item["model"],
                pointer=item["pointer"],
                from_version=item.get("from"),
                to_version=item.get("to"),
                change=item["change"],
            )
            for item in data.get("pointer_moves", ())
        ),
        ab_test_changes=tuple(
            AbTestChange(
                model=item["model"],
                test=item["test"],
                change=item["change"],
                before=item.get("before"),
                after=item.get("after"),
                moved_share=item["moved_share"],
            )
            for item in data.get("ab_test_changes", ())
        ),
    )


def _deployment_from_json(item: dict[str, Any]) -> Deployment:
    """Build a `Deployment` from a `DeploymentOut` body.

    Parameters
    ----------
    item
        The decoded body.

    Returns
    -------
    Deployment
        The deployment.
    """
    return Deployment(
        repository=item["repository"],
        project_version_id=item["project_version_id"],
        commit_sha=item["commit_sha"],
        updated_at=datetime.fromisoformat(item["updated_at"]),
        run_as=item.get("run_as"),
    )


class Deploys:
    """Queue and follow deploys, dry runs and rollbacks.

    Parameters
    ----------
    transport
        The HTTP transport.
    """

    def __init__(self, transport: HttpTransport) -> None:
        self._transport = transport

    def create(
        self,
        environment: str,
        repository: str,
        *,
        kind: str = "deploy",
        ref: str | None = None,
        to_sha: str | None = None,
        to_previous: bool = False,
    ) -> DeployAccepted:
        """Queue a deploy (needs `DEPLOY` on the environment).

        Parameters
        ----------
        environment
            Target environment.
        repository
            Registered repository name.
        kind
            ``deploy``, ``dry_run`` or ``rollback``.
        ref
            Deploy/dry run: ref or full SHA.
        to_sha
            Rollback: an already-deployed full SHA.
        to_previous
            Rollback: the project version current before the present one.

        Returns
        -------
        DeployAccepted
            The queued run's id.

        Raises
        ------
        lakana.errors.PermissionDenied
            Without `DEPLOY`.
        lakana.errors.ValidationError
            For a malformed request.
        """
        response = self._transport.request(
            ROUTES["deploys.create"],
            path_params={"env": environment},
            json={
                "repository": repository,
                "kind": kind,
                "ref": ref,
                "to_sha": to_sha,
                "to_previous": to_previous,
            },
        )
        data = response.json()
        return DeployAccepted(id=data["id"], status=data["status"])

    def get(self, environment: str, deploy_id: str) -> Deploy:
        """Show one deploy run.

        Parameters
        ----------
        environment
            Environment name.
        deploy_id
            The run's id.

        Returns
        -------
        Deploy
            The run.
        """
        response = self._transport.request(
            ROUTES["deploys.get"], path_params={"env": environment, "deploy_id": deploy_id}
        )
        return _deploy_from_json(response.json())

    def list(
        self,
        environment: str | None = None,
        *,
        repository: str | None = None,
        sort: str | None = None,
        order: str | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> Page[Deploy]:
        """List one page of the deploy history of an environment, or of every environment.

        `iter` walks every page. Without `environment`, the list spans the environments where
        you hold `READ_ENVIRONMENT`; one where you do not is left out, so that list is never
        refused for a missing right. Each deploy names its `environment`; `jobs` is `None`
        (`get` has it).

        Parameters
        ----------
        environment
            The environment; `None` for every environment you may read.
        repository
            Only this repository's deploys.
        sort
            What the deploys are sorted by: ``created`` (the default), ``status``, ``kind``,
            ``repository`` or ``who`` (whoever asked for it); the deploys of one value come
            newest first. Send the same sort with every page.
        order
            ``asc`` or ``desc``; by default ``desc`` for ``created``, ``asc`` for the others.
        limit
            Most deploys returned (1 to 1,000); `None` leaves it to the server (100).
        cursor
            A previous page's `next_cursor`. Send the same `environment`, `repository` and sort
            with every page.

        Returns
        -------
        Page of Deploy
            The deploys, newest first, and the cursor of the next page (`None` on the last).

        Raises
        ------
        lakana.errors.PermissionDenied
            With `environment`, if you may not read it.
        lakana.errors.NotFound
            If `environment` or `repository` does not exist; or, without `environment` and with
            a sentence saying so, if the server is older than this package and has no
            `GET /api/v1/deploys`.
        lakana.errors.ValidationError
            If `environment` is empty, `limit` is outside 1 to 1,000 or `cursor` is not one the
            server issued for this list.
        """
        response = request_list(
            self._transport,
            one=ROUTES["deploys.list"],
            every=ROUTES["deploys.list_all"],
            environment=environment,
            params=query_params(
                repository=repository, sort=sort, order=order, limit=limit, cursor=cursor
            ),
            instead=_LIST_ALL_INSTEAD,
        )
        return page_of(response, _deploy_from_json)

    def iter(
        self,
        environment: str | None = None,
        *,
        repository: str | None = None,
        sort: str | None = None,
        order: str | None = None,
        page_size: int = 100,
    ) -> Iterator[Deploy]:
        """Yield every deploy of an environment, or of every environment, page by page.

        Parameters
        ----------
        environment
            The environment; `None` for every environment you may read.
        repository
            Only this repository's deploys.
        sort
            The sort, as `list` takes it.
        order
            ``asc`` or ``desc``, as `list` takes it.
        page_size
            Deploys per request (1 to 1,000).

        Returns
        -------
        Iterator of Deploy
            Each deploy, once, in the order of `list`; raises as `list` does.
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

    def wait(
        self,
        environment: str,
        deploy_id: str,
        *,
        timeout: float | None = None,
        poll_interval: float = 0.25,
        max_interval: float = 2.0,
        on_update: Callable[[Deploy], None] | None = None,
    ) -> Deploy:
        """Poll a run until it succeeds or fails, and until the jobs it starts are started.

        A deploy that starts jobs (`on_deploy: true`) is returned only once each start is
        recorded (no `job_starts` entry is ``pending``), so the result says what became of
        every job.

        Parameters
        ----------
        environment
            Environment name.
        deploy_id
            The run's id.
        timeout
            Seconds to keep polling, or `None` for no limit.
        poll_interval
            First interval, doubling up to `max_interval`.
        max_interval
            Largest interval.
        on_update
            Called with every polled `Deploy`, including the last one, before `wait` returns or
            raises (so a progress display can show why a deploy is `queued`:
            `deploy.waiting_for`). It is called on every poll, not only when something
            changed. An exception it raises ends the wait and propagates. `None` (the default)
            calls nothing.

        Returns
        -------
        Deploy
            The run, once `succeeded` and its job starts are recorded.

        Raises
        ------
        lakana.errors.DeployFailed
            If it ends `failed`.
        lakana.errors.JobStartsNotRecorded
            If `timeout` elapses after the deploy succeeded, while a job start is still
            ``pending``; a `TimeoutError` that carries the deploy.
        TimeoutError
            If `timeout` elapses before the deploy ends.
        """
        deadline = None if timeout is None else time.monotonic() + timeout
        interval = poll_interval
        while True:
            deploy = self.get(environment, deploy_id)
            if on_update is not None:
                on_update(deploy)
            starting = any(start.outcome == "pending" for start in deploy.job_starts)
            if deploy.status == "succeeded" and not starting:
                return deploy
            if deploy.status == "failed":
                raise DeployFailed(deploy.error_message or "deploy failed", deploy)
            if deadline is not None and time.monotonic() >= deadline:
                if deploy.status == "succeeded":
                    raise JobStartsNotRecorded(
                        f"Deploy {deploy_id} succeeded, but its job starts are not recorded yet "
                        f"after {timeout}s",
                        deploy,
                    )
                raise TimeoutError(f"Deploy {deploy_id} still {deploy.status} after {timeout}s")
            time.sleep(interval)
            interval = min(interval * 2, max_interval)


class Deployments:
    """Current project versions per repository.

    Parameters
    ----------
    transport
        The HTTP transport.
    """

    def __init__(self, transport: HttpTransport) -> None:
        self._transport = transport

    def list(
        self, environment: str, *, limit: int | None = None, cursor: str | None = None
    ) -> Page[Deployment]:
        """List one page of the current project version per repository, by repository.

        `iter` walks every page.

        Parameters
        ----------
        environment
            The environment.
        limit
            Most deployments returned (1 to 1,000); `None` leaves it to the server (100).
        cursor
            A previous page's `next_cursor`.

        Returns
        -------
        Page of Deployment
            The deployments, and the cursor of the next page (`None` on the last).
        """
        response = self._transport.request(
            ROUTES["deployments.list"],
            path_params={"env": environment},
            params=query_params(limit=limit, cursor=cursor),
        )
        return page_of(response, _deployment_from_json)

    def iter(self, environment: str, *, page_size: int = 100) -> Iterator[Deployment]:
        """Yield every deployment of an environment, fetching pages as needed.

        Parameters
        ----------
        environment
            The environment.
        page_size
            Deployments per request (1 to 1,000).

        Returns
        -------
        Iterator of Deployment
            Each deployment of an environment, once; raises as `list` does.
        """
        return every_page(lambda cursor: self.list(environment, limit=page_size, cursor=cursor))

    def set_run_as(self, environment: str, repository: str, principal: str) -> Deployment:
        """Bind the service account runs write as (needs `MANAGE_ENVIRONMENT`).

        Parameters
        ----------
        environment
            Environment name.
        repository
            Repository name.
        principal
            An active service account's name.

        Returns
        -------
        Deployment
            The deployment with its binding.

        Raises
        ------
        lakana.errors.PermissionDenied
            Without `MANAGE_ENVIRONMENT`, or if the account is an administrator and you are not
            (`code` is ``admin_binding_needs_admin``).
        """
        response = self._transport.request(
            ROUTES["deployments.set_run_as"],
            path_params={"env": environment, "repo": repository},
            json={"principal": principal},
        )
        return _deployment_from_json(response.json())

    def clear_run_as(self, environment: str, repository: str) -> None:
        """Remove the run principal binding (needs `MANAGE_ENVIRONMENT`).

        Parameters
        ----------
        environment
            Environment name.
        repository
            Repository name.
        """
        self._transport.request(
            ROUTES["deployments.clear_run_as"],
            path_params={"env": environment, "repo": repository},
        )

    def undeploy(
        self,
        environment: str,
        repository: str,
        *,
        expected_project_version_id: str | None = None,
    ) -> None:
        """Remove a repository's deployment; data stays (needs `DEPLOY`).

        Parameters
        ----------
        environment
            Environment name.
        repository
            Repository name.
        expected_project_version_id
            The project version you saw as current (`Deployment.project_version_id`); the
            undeploy is then refused if the deployment points at another one. `None` undeploys
            whatever is current.

        Raises
        ------
        lakana.errors.Conflict
            While a run, or a deploy or rollback, of the repository is queued or running there,
            or when the deployment is not at `expected_project_version_id`.
        """
        self._transport.request(
            ROUTES["deployments.undeploy"],
            path_params={"env": environment, "repo": repository},
            params=(
                None
                if expected_project_version_id is None
                else {"expected_project_version_id": expected_project_version_id}
            ),
        )


class ProjectVersions:
    """Immutable project versions and their manifests.

    Parameters
    ----------
    transport
        The HTTP transport.
    """

    def __init__(self, transport: HttpTransport) -> None:
        self._transport = transport

    def get(self, environment: str, project_version_id: str) -> ProjectVersion:
        """Show a project version.

        Parameters
        ----------
        environment
            Environment name.
        project_version_id
            The project version.

        Returns
        -------
        project version
            With its caller-filtered manifest.
        """
        response = self._transport.request(
            ROUTES["project_versions.get"],
            path_params={"env": environment, "project_version_id": project_version_id},
        )
        return _project_version_from_json(response.json())


def _project_version_from_json(data: dict[str, Any]) -> ProjectVersion:
    """Build a `ProjectVersion` from a `ProjectVersionOut` body.

    `deployed_by_name`, which an older server leaves out, reads as `None`.

    Parameters
    ----------
    data
        The decoded body.

    Returns
    -------
    ProjectVersion
        The project version.
    """
    return ProjectVersion(
        id=data["id"],
        environment=data["environment"],
        repository=data["repository"],
        commit_sha=data["commit_sha"],
        code_uri=data["code_uri"],
        code_sha256=data["code_sha256"],
        deployed_by=data["deployed_by"],
        created_at=datetime.fromisoformat(data["created_at"]),
        manifest=data["manifest"],
        deployed_by_name=data.get("deployed_by_name"),
    )


def _stored_credential_from_json(data: dict[str, Any]) -> StoredCredential:
    """Build a `StoredCredential` from one entry of the list.

    Parameters
    ----------
    data
        The entry.

    Returns
    -------
    StoredCredential
        The line of a stored project version.
    """
    return StoredCredential(
        id=data["id"],
        repository=data["repository"],
        path=data["path"],
        line=data["line"],
        rule=data["rule"],
        commit=data["commit"],
        project_version_id=data["project_version_id"],
        versions=data["versions"],
        found_at=datetime.fromisoformat(data["found_at"]),
    )


class StoredCredentials:
    """The lines of stored project versions that look like a credential, until marked rotated.

    Parameters
    ----------
    transport
        The HTTP transport.
    """

    def __init__(self, transport: HttpTransport) -> None:
        self._transport = transport

    def list(
        self, environment: str, *, limit: int | None = None, cursor: str | None = None
    ) -> Page[StoredCredential]:
        """List one page of the stored credentials no one has marked rotated, newest first.

        `iter` walks every page.

        Parameters
        ----------
        environment
            The environment.
        limit
            Most credentials returned (1 to 1,000); `None` leaves it to the server (100).
        cursor
            A previous page's `next_cursor`.

        Returns
        -------
        Page of StoredCredential
            The credentials, and the cursor of the next page (`None` on the last).

        Raises
        ------
        lakana.errors.PermissionDenied
            If you may not read the environment.
        lakana.errors.NotFound
            If the environment does not exist.
        """
        response = self._transport.request(
            ROUTES["stored_credentials.list"],
            path_params={"env": environment},
            params=query_params(limit=limit, cursor=cursor),
        )
        return page_of(response, _stored_credential_from_json)

    def iter(self, environment: str, *, page_size: int = 100) -> Iterator[StoredCredential]:
        """Yield every stored credential no one has marked rotated, fetching pages as needed.

        Parameters
        ----------
        environment
            The environment.
        page_size
            Credentials per request (1 to 1,000).

        Returns
        -------
        Iterator of StoredCredential
            Each stored credential no one has marked rotated, once; raises as `list` does.
        """
        return every_page(lambda cursor: self.list(environment, limit=page_size, cursor=cursor))

    def mark_rotated(self, environment: str, credential_id: str) -> int:
        """Say that a stored credential was rotated, so it is no longer listed.

        Rotate the credential where it was issued first: this changes nothing in storage. The
        mark is recorded in the audit log, and a later scan that finds the line in another
        stored version lists it again.

        Parameters
        ----------
        environment
            Environment name.
        credential_id
            The `StoredCredential.id`.

        Returns
        -------
        int
            How many stored versions' rows were marked; 0 when someone marked them before.

        Raises
        ------
        lakana.errors.PermissionDenied
            If you may not manage the environment.
        lakana.errors.NotFound
            If the environment or the stored credential does not exist there.
        """
        response = self._transport.request(
            ROUTES["stored_credentials.mark_rotated"],
            path_params={"env": environment, "credential_id": credential_id},
        )
        return int(response.json()["marked"])


class OrphanTables:
    """Tables earlier project versions produced that current ones do not.

    Parameters
    ----------
    transport
        The HTTP transport.
    """

    def __init__(self, transport: HttpTransport) -> None:
        self._transport = transport

    def list(
        self, environment: str, *, limit: int | None = None, cursor: str | None = None
    ) -> OrphanPage:
        """List one page of the orphans visible to you, by repository, then table.

        `iter` walks every page. An orphan that was dropped and can still be restored is listed with
        ``exists=False``.

        Parameters
        ----------
        environment
            The environment.
        limit
            Most orphans returned (1 to 1,000); `None` leaves it to the server (100).
        cursor
            A previous page's `next_cursor`.

        Returns
        -------
        Page of Orphan
            The orphans, and the cursor of the next page (`None` on the last).
        """
        response = self._transport.request(
            ROUTES["orphans.list"],
            path_params={"env": environment},
            params=query_params(limit=limit, cursor=cursor),
        )
        page = json_page(response, "the orphans")
        return OrphanPage(
            items=[
                Orphan(
                    repository=o["repository"],
                    table=o["table"],
                    kind=o.get("kind"),
                    exists=o.get("exists", True),
                    actions=_actions_from_json(o.get("actions")),
                )
                for o in page.items
            ],
            next_cursor=page.next_cursor,
            hidden=page.body["hidden"],
        )

    def iter(self, environment: str, *, page_size: int = 100) -> Iterator[Orphan]:
        """Yield every orphan visible to you, fetching pages as needed.

        Parameters
        ----------
        environment
            The environment.
        page_size
            Orphans per request (1 to 1,000).

        Returns
        -------
        Iterator of Orphan
            Each orphan visible to you, once; raises as `list` does.
        """
        return every_page(lambda cursor: self.list(environment, limit=page_size, cursor=cursor))
