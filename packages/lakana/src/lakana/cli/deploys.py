"""`lakana deploy`, `lakana rollback`, and the deploy read commands."""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Annotated, Any

import typer

from lakana._http import WHOLE_LIST_PAGE
from lakana._models import (
    AbTestChange,
    Deploy,
    DeployJobStart,
    Deployment,
    PointerMove,
    ProjectVersion,
)
from lakana.cli import _output
from lakana.cli._paging import CURSOR, LIMIT, ORDER, more_results, sort_option
from lakana.cli._project import find_project_root, is_dirty, project_repo
from lakana.cli._state import CliError, CliState, confirm, resolve_environment, state_of
from lakana.cli._waiting import WaitLine, clock
from lakana.client import Client
from lakana.errors import JobStartsNotRecorded, LakanaError, NotFound

_ENV = Annotated[str | None, typer.Option("--env", help="Environment (default: the profile's).")]
_REPO = Annotated[
    str | None, typer.Argument(help="Repository name (default: lakana.yaml's repo:).")
]
_YES = Annotated[bool, typer.Option("--yes", help="Don't ask for confirmation.")]
_TIMEOUT = Annotated[float | None, typer.Option("--timeout", help="Seconds to wait.")]
_GROUP_ENV = "lakana.deployments.env"
_MOVED_HINT = "'lakana deploy init' is now 'lakana bundle init'"

deploys_app = typer.Typer(help="Deploy history.", no_args_is_help=True)
deployments_app = typer.Typer(
    help="Current deployments and the identity each one runs as.", invoke_without_command=True
)
project_version_app = typer.Typer(help="Immutable project versions.", no_args_is_help=True)
stored_credential_app = typer.Typer(
    help="Lines of stored project versions that look like a credential.", no_args_is_help=True
)


_JOB_CHANGES = {"jobs_added": "added", "jobs_removed": "removed", "jobs_changed": "changed"}
"""The diff categories about jobs, which are not tables, and the word each is printed with."""

_NOT_TABLES = frozenset({*_JOB_CHANGES, "hints"})
"""The diff keys that do not list changed tables: the job categories and the deploy's hints."""


@dataclass(frozen=True)
class DiffRow:
    """One changed table in a deploy diff.

    Parameters
    ----------
    change
        The category.
    table
        The table.
    """

    change: str
    table: str


@dataclass(frozen=True)
class AssetRow:
    """One asset of a project version.

    Parameters
    ----------
    table
        Dotted table name.
    materialize
        Materialization.
    owner
        Owner.
    sql
        ``shown``, ``shown, N values hidden``, ``hidden (N references)``,
        ``hidden (restricted)`` or ``not recorded``.
    """

    table: str
    materialize: str
    owner: str | None
    sql: str


def resolve_repository(repo: str | None) -> str:
    """Resolve the repository argument.

    Parameters
    ----------
    repo
        The positional argument.

    Returns
    -------
    str
        It, or `lakana.yaml`'s `repo:`.

    Raises
    ------
    CliError
        If neither names one (exit 2).
    """
    name = repo or project_repo(Path.cwd())
    if name is None:
        raise CliError("Name a repository, or run from a project whose lakana.yaml sets repo:")
    return name


def _warn_if_dirty(state: CliState, repository: str) -> None:
    """Warn when a local repository's work tree here has uncommitted changes.

    Parameters
    ----------
    state
        The CLI state.
    repository
        The repository being deployed.
    """
    root = find_project_root(Path.cwd())
    if root is None or not is_dirty(root):
        return
    try:
        kind = state.client().repositories.get(repository).kind
    except LakanaError:
        return
    if kind == "local":
        typer.echo(
            f"warning: {root} has uncommitted changes; only the committed state is deployed.",
            err=True,
        )


def _report(state: CliState, deploy: Deploy, verb: str) -> None:
    """Print a finished run: SHA, diff and pointer moves, then hints and warnings; or the JSON.

    Parameters
    ----------
    state
        The CLI state.
    deploy
        The finished run.
    verb
        ``Deployed``, ``Dry run of`` or ``Rolled back``.
    """
    if state.output == "json":
        _output.print_json(deploy)
        return
    typer.echo(f"{verb} {deploy.repository} in {deploy.environment} at {deploy.resolved_sha}")
    diff = deploy.diff or {}
    rows = [
        DiffRow(change=change, table=table)
        for change, tables in diff.items()
        if change not in _NOT_TABLES
        for table in tables
    ]
    jobs = [
        f"  {word} {_output.inline(name)}"
        for change, word in _JOB_CHANGES.items()
        for name in diff.get(change, ())
    ]
    listed = bool(rows or jobs or deploy.pointer_moves or deploy.ab_test_changes)
    if rows:
        _output.emit(state, rows)
    if deploy.hidden_adopted:
        hidden = f"{deploy.hidden_adopted} adopted table(s) hidden"
        typer.echo(
            f"({hidden}: you can't read them)"
            if listed
            else f"No visible changes; {hidden} (you can't read them)."
        )
    elif not listed:
        typer.echo("No changes to list. Most settings in lakana.yaml apply without being listed.")
    if jobs:
        typer.echo("Jobs:")
        for line in jobs:
            typer.echo(line)
    if deploy.checks:
        typer.echo("Checks:")
        for table, checks in deploy.checks.items():
            names = ", ".join(
                _output.inline(check["check"])
                + (" (generated)" if "generated" in check else "")
                + (f" ({check['on_failure']})" if check["on_failure"] in {"keep", "warn"} else "")
                for check in checks
            )
            typer.echo(f"  {_output.inline(table)}: {names}")
        defaulted = [
            check for checks in deploy.checks.values() for check in checks if "from" in check
        ]
        if defaulted:
            value = _output.inline(defaulted[0]["on_failure"])
            takes = "check takes" if len(defaulted) == 1 else "checks take"
            typer.echo(f"{len(defaulted)} {takes} `on_failure: {value}` from lakana.yaml.")
    if deploy.pointer_moves:
        typer.echo("Model pointers:")
        for move in deploy.pointer_moves:
            typer.echo(
                f"  {_output.inline(move.model)} {_output.inline(move.pointer)}: {_moved(move)}"
            )
    if deploy.ab_test_changes:
        typer.echo("A/B tests:")
        for change in deploy.ab_test_changes:
            typer.echo(f"  {_output.inline(_ab_change(change), 500)}")
    accepted = [start for start in deploy.job_starts if start.outcome in _ACCEPTED]
    if accepted:
        typer.echo("Jobs started after the deploy:")
        for start in accepted:
            typer.echo(f"  {_output.inline(start.job)}: {_started(start)}")
    for hint in diff.get("hints", ()):
        typer.echo(f"hint: {_output.inline(hint, 500)}", err=True)
    for warning in deploy.warnings:
        typer.echo(f"warning: {_output.inline(warning, 500)}", err=True)
    for start in deploy.job_starts:
        if start.outcome == _PENDING:
            typer.echo(
                f"warning: the start of job `{_output.inline(start.job)}` is not recorded yet. "
                f"See what came of it with 'lakana deploys show {_output.inline(deploy.id)} --env "
                f"{_output.shell_word(deploy.environment)}'.",
                err=True,
            )
        elif start.outcome not in _ACCEPTED:
            text = start.message or f"job `{start.job}` was not started ({start.outcome})"
            typer.echo(f"warning: {_output.inline(text, 500)}", err=True)


_ACCEPTED = frozenset({"started", "waiting"})
"""The outcomes of a job start that need nothing from the person who deployed."""

_PENDING = "pending"
"""A start the worker has not recorded yet: `lakana deploy --timeout` can stop before it does."""


def _moved(move: PointerMove) -> str:
    """Say where a model pointer went.

    Parameters
    ----------
    move
        The move.

    Returns
    -------
    str
        ``set to 3``, ``3 → 5``, ``3, now set by this repository`` or ``removed (was 3)``.
    """
    if move.from_version is not None and move.from_version == move.to_version:
        return f"{move.to_version}, now set by this repository"
    if move.from_version is None:
        return f"set to {move.to_version}"
    if move.to_version is None:
        return f"removed (was {move.from_version})"
    return f"{move.from_version} → {move.to_version}"


def _share(basis_points: int) -> str:
    """Write a share as `lakana.yaml` does.

    Parameters
    ----------
    basis_points
        The share; 1000 is 10 %.

    Returns
    -------
    str
        ``10%``, ``0.5%``, ``19.5%``: no trailing zeros.
    """
    whole, rest = divmod(basis_points, 100)
    return f"{whole}%" if not rest else f"{whole}.{rest:02d}".rstrip("0") + "%"


def _ab_change(change: AbTestChange) -> str:
    """Say what a deploy did to an A/B test, and how many entities change arm.

    Parameters
    ----------
    change
        The change.

    Returns
    -------
    str
        One sentence, such as ``A/B test `retention_jan` of `gold.churn`: challenger 10% → 20%;
        about 10% of entities move from the act pointer to challenger.``
    """
    named = f"A/B test `{change.test}` of `{change.model}`"
    moved = f"about {_share(change.moved_share)} of entities"
    before, after = change.before or {}, change.after or {}
    arms = sorted({*before, *after})
    needs = _AB_CHANGES.get(change.change)
    if len(arms) != 1 or needs is None or not needs(before, after):
        return f"{named}: {change.change}; {moved} change arm."
    (arm,) = arms
    if change.change == "started":
        return (
            f"{named} starts: {arm} {_share(after[arm])}; {moved} move from the act pointer "
            f"to {arm}."
        )
    if change.change == "resumed":
        return (
            f"{named} resumes: {arm} {_share(after[arm])}; {moved} move from the act pointer "
            f"to {arm}, the same ones as before."
        )
    if change.change == "ended":
        return (
            f"{named} ends: {arm} {_share(before[arm])}; {moved} move from {arm} back to the "
            "act pointer."
        )
    shares = f"{arm} {_share(before[arm])} → {_share(after[arm])}"
    if after[arm] > before[arm]:
        return f"{named}: {shares}; {moved} move from the act pointer to {arm}."
    return f"{named}: {shares}; {moved} move from {arm} to the act pointer."


_AB_CHANGES: dict[str, Callable[[Mapping[str, int], Mapping[str, int]], bool]] = {
    "started": lambda before, after: not before and bool(after),
    "resumed": lambda before, after: not before and bool(after),
    "ended": lambda before, after: bool(before) and not after,
    "share_changed": lambda before, after: bool(before) and bool(after),
}
"""The A/B test changes this release words, each with the arms it needs before and after; any
other change, or one whose arms do not fit, is printed as it came."""


def _started(start: DeployJobStart) -> str:
    """Say what came of a job start the deploy made.

    Parameters
    ----------
    start
        A ``started`` or ``waiting`` start.

    Returns
    -------
    str
        ``run ID``, or ``waits for run ID; it starts then``.
    """
    if start.outcome == "started":
        return f"run {start.run_id}"
    return f"waits for run {start.waits_for_run_id}; it starts then"


def _wait(
    state: CliState, client: Client, environment: str, deploy_id: str, timeout: float | None
) -> Deploy:
    """Wait for a run, turning a timeout into a message with the id to poll.

    While the run is queued, a line on standard error says why (see `WaitLine`).

    Parameters
    ----------
    state
        The CLI state (for the output mode).
    client
        The SDK client.
    environment
        Environment name.
    deploy_id
        The run's id.
    timeout
        Seconds to wait, or `None`.

    Returns
    -------
    Deploy
        The succeeded run; a start the worker had not recorded by the timeout is ``pending``
        in it, and `_report` says how to look it up.

    Raises
    ------
    typer.Exit
        With code 14 if `timeout` elapses before the run ends; the run keeps going server-side.
    """
    try:
        return client.deploys.wait(
            environment, deploy_id, timeout=timeout, on_update=WaitLine(state, monotonic=clock)
        )
    except JobStartsNotRecorded as exc:
        return exc.deploy
    except TimeoutError as exc:
        typer.echo(
            f"error: {exc}. The deploy is still in progress; check it with "
            f"'lakana deploys show {deploy_id} --env {_output.shell_word(environment)}'.",
            err=True,
        )
        raise typer.Exit(14) from exc


def register(app: typer.Typer) -> None:
    """Add `deploy`, `rollback`, `deploys`, `deployments`, `undeploy`, `project-version`, `orphans`.

    And `stored-credential`.

    Parameters
    ----------
    app
        The root app.
    """
    app.command("deploy")(deploy)
    app.command("rollback")(rollback)
    app.add_typer(deploys_app, name="deploys")
    app.add_typer(deployments_app, name="deployment")
    app.command("undeploy")(undeploy)
    app.add_typer(project_version_app, name="project-version")
    app.command("orphans")(orphans)
    app.add_typer(stored_credential_app, name="stored-credential")


@stored_credential_app.command("list")
def list_stored_credentials(ctx: typer.Context, env: _ENV = None) -> None:
    """List the lines of stored project versions that look like a credential.

    Lakana found them when it scanned the versions deployed before it checked files for
    credentials, and shows each value as `••••`. Rotate each credential where it was issued,
    then mark it with `lakana stored-credential mark-rotated ID`.

    Parameters
    ----------
    ctx
        The Typer context.
    env
        Environment.
    """
    state = state_of(ctx)
    rows = list(
        state.client().stored_credentials.iter(
            resolve_environment(state, env), page_size=WHOLE_LIST_PAGE
        )
    )
    _output.emit_list(
        state,
        rows,
        columns=["id", "repository", "path", "line", "rule", "commit", "versions", "found_at"],
        droppable=["found_at", "versions", "commit"],
    )


@stored_credential_app.command("mark-rotated")
def mark_stored_credential_rotated(
    ctx: typer.Context, credential_id: str, env: _ENV = None
) -> None:
    """Say that the credential of stored credential ID was rotated, so it is no longer listed.

    Rotate it where it was issued first: this changes nothing in storage. The mark is recorded
    in the audit log. Needs the right to manage the environment.

    Parameters
    ----------
    ctx
        The Typer context.
    credential_id
        The id `lakana stored-credential list` printed.
    env
        Environment.
    """
    state = state_of(ctx)
    environment = resolve_environment(state, env)
    marked = state.client().stored_credentials.mark_rotated(environment, credential_id)
    if state.output == "json":
        _output.emit(state, {"marked": marked})
        return
    typer.echo(
        f"Marked rotated in {marked} stored version(s)."
        if marked
        else "It was already marked rotated."
    )


def deploy(
    ctx: typer.Context,
    repo: _REPO = None,
    env: _ENV = None,
    ref: Annotated[str | None, typer.Option("--ref", help="Branch, tag or full SHA.")] = None,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Validate and diff only.")] = False,
    no_wait: Annotated[
        bool, typer.Option("--no-wait", help="Print the deploy id and exit.")
    ] = False,
    timeout: _TIMEOUT = None,
) -> None:
    """Deploy REPO to an environment; exit 13 if the deploy fails.

    In a CI job, LAKANA_OIDC=github or LAKANA_OIDC=gitlab (or LAKANA_OIDC_TOKEN) exchanges the
    job's OIDC ID token for a one-deploy CI token instead of reading a stored token.

    Parameters
    ----------
    ctx
        The Typer context.
    repo
        Repository name.
    env
        Environment.
    ref
        Ref to deploy.
    dry_run
        Validate and diff only.
    no_wait
        Return immediately.
    timeout
        Seconds to wait.

    Raises
    ------
    CliError
        Re-raised with a hint naming `lakana bundle init` when REPO is `init`
        and the environment cannot be resolved or no such repository exists.
    NotFound
        Re-raised unchanged for any other repository.
    """
    state = state_of(ctx)
    repository = resolve_repository(repo)
    try:
        environment = resolve_environment(state, env)
        state.use_ci_oidc(environment, repository)
        _warn_if_dirty(state, repository)
        client = state.client()
        accepted = client.deploys.create(
            environment, repository, kind="dry_run" if dry_run else "deploy", ref=ref
        )
    except (CliError, NotFound) as exc:
        if repository != "init":
            raise
        # `lakana deploy init` used to generate the Compose bundle.
        if isinstance(exc, NotFound):
            raise CliError(str(exc), 6, hint=_MOVED_HINT, kind="NotFound", code=exc.code) from exc
        hint = "; ".join(part for part in (exc.hint, _MOVED_HINT) if part)
        raise CliError(str(exc), exc.exit_code, hint=hint, kind=exc.kind, code=exc.code) from exc
    if not no_wait:
        typer.echo(
            f"Queued {'dry run' if dry_run else 'deploy'} {_output.inline(accepted.id)}", err=True
        )
    if no_wait:
        if state.output == "json":
            _output.print_json(accepted)
        else:
            typer.echo(accepted.id)
        return
    finished = _wait(state, client, environment, accepted.id, timeout)
    _report(state, finished, "Dry run of" if dry_run else "Deployed")
    if state.output == "json":
        return
    outcomes = {start.outcome for start in finished.job_starts}
    if outcomes & _ACCEPTED:
        typer.echo(
            "Hint: follow a run with 'lakana runs show RUN_ID --env "
            f"{_output.shell_word(environment)}'.",
            err=True,
        )
    elif not dry_run and _PENDING not in outcomes:
        # A repository named on the command line must be named again: the short form only
        # works from inside the project. A start not recorded yet may still happen, and a run
        # by hand next to it would run the job twice.
        target = f"{_output.shell_word(repo)} " if repo else ""
        typer.echo(
            f"Hint: run 'lakana run {target}--env {_output.shell_word(environment)}' to run what "
            "you just deployed.",
            err=True,
        )


def rollback(
    ctx: typer.Context,
    repo: _REPO = None,
    env: _ENV = None,
    to: Annotated[str | None, typer.Option("--to", help="A full SHA deployed here before.")] = None,
    to_previous: Annotated[
        bool, typer.Option("--to-previous", help="The project version current before this one.")
    ] = False,
    timeout: _TIMEOUT = None,
) -> None:
    """Move REPO's deployment back without fetching from git.

    Parameters
    ----------
    ctx
        The Typer context.
    repo
        Repository name.
    env
        Environment.
    to
        Target SHA.
    to_previous
        Return to the previous project version.
    timeout
        Seconds to wait.

    Raises
    ------
    CliError
        Unless exactly one of `--to` / `--to-previous` is given (exit 2).
    """
    state = state_of(ctx)
    if (to is None) == (not to_previous):
        raise CliError("Pass exactly one of --to SHA or --to-previous")
    repository = resolve_repository(repo)
    environment = resolve_environment(state, env)
    client = state.client()
    accepted = client.deploys.create(
        environment, repository, kind="rollback", to_sha=to, to_previous=to_previous
    )
    typer.echo(f"Queued rollback {_output.inline(accepted.id)}", err=True)
    _report(state, _wait(state, client, environment, accepted.id, timeout), "Rolled back")


@deploys_app.command("list")
def list_deploys(
    ctx: typer.Context,
    env: _ENV = None,
    all_environments: Annotated[
        bool,
        typer.Option(
            "--all-environments",
            help="The deploys of every environment you may read, with an environment column.",
        ),
    ] = False,
    repo: Annotated[str | None, typer.Option("--repo", help="Only this repository.")] = None,
    limit: Annotated[
        int | None,
        typer.Option("--limit", min=1, max=1000, help="Most deploys to list (default 100)."),
    ] = None,
    cursor: Annotated[
        str | None,
        typer.Option("--cursor", help="Continue after the page that printed this cursor."),
    ] = None,
    sort: Annotated[
        str | None,
        sort_option(
            "created (the default, newest first), status, kind, repository or who; deploys of "
            "one value come newest first"
        ),
    ] = None,
    order: ORDER = None,
) -> None:
    """List deploy history, newest first, or sorted by --sort and --order.

    --all-environments lists the deploys of every environment you may read at once. A long
    list prints a "More results" line with the command that shows the next page.

    Parameters
    ----------
    ctx
        The Typer context.
    env
        Environment.
    all_environments
        List every environment you may read instead of one; not with `--env`.
    repo
        Repository filter.
    limit
        Most deploys returned (1 to 1,000); the server's default when omitted.
    cursor
        The cursor of the page to show.
    sort
        The field the deploys are sorted by.
    order
        ``asc`` or ``desc``.

    Raises
    ------
    CliError
        If `--all-environments` is given with `--env` (exit 2).
    """
    state = state_of(ctx)
    if all_environments and env is not None:
        raise CliError("Choose one: --env ENV or --all-environments.")
    deploys = state.client().deploys
    environment = None if all_environments else resolve_environment(state, env)
    page = deploys.list(
        environment, repository=repo, limit=limit, cursor=cursor, sort=sort, order=order
    )
    columns = [
        "id",
        "repository",
        "kind",
        "status",
        "submitted_by",
        "resolved_sha",
        "commit_subject",
        "created_at",
    ]
    _output.emit_page(
        state,
        page,
        columns=[columns[0], "environment", *columns[1:]] if all_environments else columns,
        droppable=["commit_subject", "kind", "resolved_sha", "repository", "created_at"],
        flexible=["commit_subject"],
    )
    more_results(
        state,
        ["lakana", "deploys", "list"],
        {
            "--env": environment,
            "--all-environments": all_environments,
            "--repo": repo,
            "--limit": limit,
            "--sort": sort,
            "--order": order,
        },
        page.next_cursor,
    )


@deploys_app.command("show")
def show_deploy(ctx: typer.Context, deploy_id: str, env: _ENV = None) -> None:
    """Show deploy DEPLOY_ID.

    `credentials` lists each line of its project files that looked like a credential, as
    `path:line rule`, with `(excused: inline)` or `(excused: allow)` after one a comment or
    `secrets_scan: allow:` excused.

    Parameters
    ----------
    ctx
        The Typer context.
    deploy_id
        The run's id.
    env
        Environment.
    """
    state = state_of(ctx)
    _output.emit(
        state,
        state.client().deploys.get(resolve_environment(state, env), deploy_id),
        columns=[f.name for f in fields(Deploy)],
        derived={
            "jobs": lambda deploy: "" if deploy.jobs is None else ", ".join(deploy.jobs),
            "credentials": _credential_lines,
        },
    )


def _credential_lines(deploy: Deploy) -> str:
    """Say which lines of a deploy looked like a credential, and which were excused.

    Parameters
    ----------
    deploy
        The deploy.

    Returns
    -------
    str
        ``path:line rule`` per line, ``(excused: inline)`` or ``(excused: allow)`` after an
        excused one, joined by ``; ``; empty for none.
    """
    return "; ".join(
        f"{found.path}:{found.line} {found.rule}"
        + ("" if found.excused is None else f" (excused: {found.excused})")
        for found in deploy.credentials
    )


def _list_deployments(ctx: typer.Context, env: str | None) -> None:
    """Print the current project version and the identity it runs as, per repository.

    Parameters
    ----------
    ctx
        The Typer context.
    env
        Environment.
    """
    state = state_of(ctx)
    env = env or ctx.meta.get(_GROUP_ENV)
    rows = list(
        state.client().deployments.iter(resolve_environment(state, env), page_size=WHOLE_LIST_PAGE)
    )
    _output.emit_list(
        state,
        rows,
        columns=["repository", "commit_sha", "run_as", "project_version_id", "updated_at"],
        droppable=["project_version_id", "run_as", "updated_at", "commit_sha"],
    )


@deployments_app.callback()
def deployments(ctx: typer.Context, env: _ENV = None) -> None:
    """Show the current project version per repository (also `deployment list`).

    Parameters
    ----------
    ctx
        The Typer context.
    env
        Environment.
    """
    ctx.meta[_GROUP_ENV] = env
    if ctx.invoked_subcommand is None:
        _list_deployments(ctx, env)


@deployments_app.command("list")
def list_deployments(ctx: typer.Context, env: _ENV = None) -> None:
    """Show the current project version per repository.

    Parameters
    ----------
    ctx
        The Typer context.
    env
        Environment.
    """
    _list_deployments(ctx, env)


@deployments_app.command("set-run-as")
def set_run_as(
    ctx: typer.Context,
    repo: _REPO = None,
    env: _ENV = None,
    principal: Annotated[
        str | None, typer.Option("--principal", help="An active service account.")
    ] = None,
    clear: Annotated[
        bool, typer.Option("--clear", help="Stop using a fixed identity for the runs.")
    ] = False,
) -> None:
    """Bind (or with --clear remove) the service account REPO's runs write as.

    Parameters
    ----------
    ctx
        The Typer context.
    repo
        Repository name.
    env
        Environment.
    principal
        The service account.
    clear
        Stop using a fixed identity instead.

    Raises
    ------
    CliError
        Unless exactly one of `--principal` / `--clear` is given (exit 2).
    """
    state = state_of(ctx)
    if (principal is None) == (not clear):
        raise CliError("Pass exactly one of --principal NAME or --clear")
    repository = resolve_repository(repo)
    environment = resolve_environment(state, env or ctx.meta.get(_GROUP_ENV))
    client = state.client()
    if principal is not None:
        view = client.deployments.set_run_as(environment, repository, principal)
    else:
        client.deployments.clear_run_as(environment, repository)
        # The binding is gone; not being able to show what is left must not fail the command.
        view = None
        with contextlib.suppress(LakanaError):
            view = _deployment(client, environment, repository)
        if view is None:
            message = f"{_output.inline(repository)} has no service account of its own any more."
            _output.done(state, message, None)
            return
    _output.emit(state, view)


def undeploy(ctx: typer.Context, repo: _REPO = None, env: _ENV = None, yes: _YES = False) -> None:
    """Remove REPO's deployment and the identity its runs use; tables and history stay.

    Parameters
    ----------
    ctx
        The Typer context.
    repo
        Repository name.
    env
        Environment.
    yes
        Skip the confirmation prompt.
    """
    state = state_of(ctx)
    repository = resolve_repository(repo)
    environment = resolve_environment(state, env)
    seen, manifest = _current_manifest(state, environment, repository)
    # The server removes the pointers and ends the A/B tests of models you may not read as
    # well: those are counted, not named.
    pointers = _named(
        "its model pointers",
        "model pointers",
        ("the pointers", "the pointers"),
        _pointer_lines(manifest),
        _hidden(manifest, "hidden_pointer_models"),
    )
    tests = _named(
        "its A/B tests",
        "A/B tests",
        # A model has at most one open test.
        ("the A/B test", "the A/B tests"),
        _ab_test_lines(manifest),
        _hidden(manifest, "hidden_ab_test_models"),
    )
    question = f"Undeploy {repository} from {environment}?"
    if pointers is not None:
        question += (
            f" This removes {pointers[0]}; a scoring asset that reads one of them by name fails "
            "until a deploy sets it again."
        )
    if tests is not None:
        question += (
            f" It ends {tests[0]}; their history stays, and a deploy that names a test again "
            "resumes it with the same groups."
        )
    confirm(state, question, yes)
    # The version the question was asked about: a deploy or rollback landing meanwhile is
    # refused (409) rather than undeployed under a stale list of pointers and tests.
    state.client().deployments.undeploy(environment, repository, expected_project_version_id=seen)
    _output.done(
        state, f"Undeployed {_output.inline(repository)} from {_output.inline(environment)}"
    )
    if state.output != "json":
        if pointers is not None:
            typer.echo(f"Removed {pointers[1]}", err=True)
        if tests is not None:
            typer.echo(f"Ended {tests[1]}", err=True)


def _named(
    its: str, listed: str, theirs: tuple[str, str], lines: list[str], hidden: int
) -> tuple[str, str] | None:
    """Word what an undeploy takes away, for its question and its report.

    Parameters
    ----------
    its
        What the question calls the named ones (``its model pointers``).
    listed
        What the report calls them (``model pointers``).
    theirs
        What both call those of models you may not read, of one model and of several
        (``the A/B test``, ``the A/B tests``).
    lines
        One line per named one, in order.
    hidden
        How many models you may not read have some.

    Returns
    -------
    tuple of str or None
        The question's words and the report's, or `None` when there is nothing to say.
    """
    unread = (
        f"{theirs[0]} of 1 model you may not read"
        if hidden == 1
        else f"{theirs[1]} of {hidden} models you may not read"
        if hidden
        else ""
    )
    if not lines:
        return (unread, unread) if unread else None
    asked, removed = f"{its} ({', '.join(lines)})", f"{listed}: {', '.join(lines)}"
    if unread:
        return f"{asked} and {unread}", f"{removed}, and {unread}"
    return asked, removed


def _deployment(client: Client, environment: str, repository: str) -> Deployment | None:
    """Find a repository's deployment among the environment's.

    Parameters
    ----------
    client
        The API client.
    environment
        Environment name.
    repository
        Repository name.

    Returns
    -------
    Deployment or None
        The deployment, or `None` when the repository is not deployed.
    """
    listed = client.deployments.iter(environment, page_size=WHOLE_LIST_PAGE)
    return next((found for found in listed if found.repository == repository), None)


def _current_manifest(
    state: CliState, environment: str, repository: str
) -> tuple[str | None, dict[str, Any]]:
    """Read the manifest of the project version an undeploy takes away.

    The undeploy answers 204 without a body, so what it removes is read before it, from the
    manifest the current project version recorded, as far as you may read it. Anything that
    cannot be read names nothing.

    Parameters
    ----------
    state
        The CLI state.
    environment
        Environment name.
    repository
        Repository name.

    Returns
    -------
    tuple
        The current project version's id (`None` when it could not be read), and its manifest
        (empty when it could not be read).
    """
    client = state.client()
    try:
        current = _deployment(client, environment, repository)
    except LakanaError:
        return None, {}
    if current is None:
        return None, {}
    seen = current.project_version_id
    try:
        return seen, client.project_versions.get(environment, seen).manifest
    except LakanaError:
        return seen, {}


def _hidden(manifest: dict[str, Any], key: str) -> int:
    """Read how many models you may not read the server left out of a list.

    Parameters
    ----------
    manifest
        The current project version's manifest.
    key
        ``hidden_pointer_models`` or ``hidden_ab_test_models``.

    Returns
    -------
    int
        The count; 0 for anything that is not a positive int.
    """
    count = manifest.get(key)
    return count if type(count) is int and count > 0 else 0


def _models_entry(manifest: dict[str, Any], key: str) -> dict[Any, Any]:
    """Read `models.pointers` or `models.ab_tests` of a manifest.

    Parameters
    ----------
    manifest
        The current project version's manifest.
    key
        ``pointers`` or ``ab_tests``.

    Returns
    -------
    dict
        The entry; empty when it is missing or no mapping.
    """
    models = manifest.get("models")
    entry = models.get(key) if isinstance(models, dict) else None
    return entry if isinstance(entry, dict) else {}


def _pointer_lines(manifest: dict[str, Any]) -> list[str]:
    """Name the model pointers an undeploy removes, as far as you may read their models.

    Parameters
    ----------
    manifest
        The current project version's manifest.

    Returns
    -------
    list of str
        ``gold.churn_model champion (3)`` per pointer, sorted.
    """
    return sorted(
        f"{_output.inline(str(model))} {_output.inline(str(name))} ({version})"
        for model, named in _models_entry(manifest, "pointers").items()
        if isinstance(named, dict)
        for name, version in named.items()
    )


def _ab_test_lines(manifest: dict[str, Any]) -> list[str]:
    """Name the A/B tests an undeploy ends, as far as you may read their models.

    Parameters
    ----------
    manifest
        The current project version's manifest.

    Returns
    -------
    list of str
        ``gold.churn_model retention_jan (challenger 10%)`` per test, sorted.
    """
    lines = []
    for model, test in _models_entry(manifest, "ab_tests").items():
        name = test.get("name") if isinstance(test, dict) else None
        if not isinstance(name, str):
            continue
        split = test.get("split")
        arms = (
            ", ".join(
                f"{_output.inline(str(p))} {_output.inline(str(share))}"
                for p, share in split.items()
            )
            if isinstance(split, dict)
            else ""
        )
        line = f"{_output.inline(str(model))} {_output.inline(name)}"
        lines.append(f"{line} ({arms})" if arms else line)
    return sorted(lines)


def dag_lines(manifest: dict) -> list[str]:
    """Render a manifest's DAG as tree lines, roots first.

    Parameters
    ----------
    manifest
        A project version manifest.

    Returns
    -------
    list of str
        Indented lines; a node reached twice prints ``(see above)`` the second time.
    """
    tables = [asset["table"] for asset in manifest.get("assets", [])]
    downstream: dict[str, list[str]] = {table: [] for table in tables}
    has_upstream: set[str] = set()
    for upstream, target in manifest.get("edges", []):
        downstream.setdefault(upstream, []).append(target)
        has_upstream.add(target)
    lines: list[str] = []
    seen: set[str] = set()

    def walk(table: str, depth: int) -> None:
        """Append `table` and its downstream assets.

        Parameters
        ----------
        table
            The node.
        depth
            Indentation level.
        """
        prefix = "   " * (depth - 1) + "└─ " if depth else ""
        if table in seen:
            lines.append(f"{prefix}{table} (see above)")
            return
        seen.add(table)
        lines.append(f"{prefix}{table}")
        for child in sorted(downstream.get(table, [])):
            walk(child, depth + 1)

    for root in sorted(t for t in tables if t not in has_upstream):
        walk(root, 0)
    return lines


_MAX_INDEX_LINES = 20
"""The most package indexes `project-version show` lists; `--output json` has every one."""


def _sql_state(asset: dict[str, Any]) -> str:
    """Say whether a project version shows an asset's SQL, and if not, why.

    Parameters
    ----------
    asset
        The asset's manifest entry, as the server filtered it for the caller.

    Returns
    -------
    str
        ``hidden (N references)`` for tables the caller may not read, ``hidden (restricted)``
        for the content rule, ``not recorded`` when Lakana kept no record of the file, ``not
        checked yet`` for a version the credential scan has not reached, ``not checked in
        time`` for one whose scan ran out of time before it,
        ``shown, N values hidden`` when values that look like a credential are shown as
        ``••••``, else ``shown``.
    """
    if asset.get("hidden_references"):
        return f"hidden ({asset['hidden_references']} references)"
    reason = asset.get("content_reason")
    if reason == "not_recorded":
        return "not recorded"
    if reason == "not_scanned":
        return "not checked yet"
    if reason == "scan_incomplete":
        return "not checked in time"
    if reason is not None:
        return "hidden (restricted)"
    hidden = asset.get("hidden_credentials")
    if isinstance(hidden, int) and hidden > 0:
        return f"shown, {hidden} {'value' if hidden == 1 else 'values'} hidden"
    return "shown"


@project_version_app.command("show")
def show_project_version(ctx: typer.Context, project_version_id: str, env: _ENV = None) -> None:
    """Show project version ID: its assets, the package indexes its lock uses and the DAG as a tree.

    Parameters
    ----------
    ctx
        The Typer context.
    project_version_id
        The project version.
    env
        Environment.
    """
    state = state_of(ctx)
    version: ProjectVersion = state.client().project_versions.get(
        resolve_environment(state, env), project_version_id
    )
    if state.output == "json":
        _output.print_json(version)
        return
    typer.echo(f"{version.repository} @ {version.commit_sha} in {version.environment}")
    typer.echo(f"code: {version.code_uri} (sha256 {version.code_sha256})")
    indexes = version.manifest.get("package_indexes")
    if isinstance(indexes, list) and indexes and all(isinstance(name, str) for name in indexes):
        typer.echo("package indexes:")
        for name in indexes[:_MAX_INDEX_LINES]:
            # One per line, escaped: a name may hold a comma, an escape sequence or a line break.
            typer.echo(f"  - {_output.inline(name)}")
        if len(indexes) > _MAX_INDEX_LINES:
            typer.echo(f"  and {len(indexes) - _MAX_INDEX_LINES} more: use --output json")
    rows = [
        AssetRow(
            table=asset["table"],
            materialize=asset.get("materialize", ""),
            owner=(asset.get("metadata") or {}).get("owner"),
            sql=_sql_state(asset),
        )
        for asset in version.manifest.get("assets", [])
    ]
    _output.emit(state, rows)
    messages = [
        asset.get(key)
        for asset in version.manifest.get("assets", [])
        for key in ("content_message", "credential_message")
    ]
    for message in dict.fromkeys(m for m in messages if isinstance(m, str)):
        typer.echo(_output.inline(message))
    for line in dag_lines(version.manifest):
        typer.echo(line)
    hidden = version.manifest.get("hidden_external_inputs", 0)
    if hidden:
        typer.echo(f"{hidden} external input(s) hidden")
    hidden_edges = version.manifest.get("hidden_edges", 0)
    if hidden_edges:
        typer.echo(f"{hidden_edges} edge(s) hidden")


@dataclass(frozen=True)
class _OrphanRow:
    """One line of `lakana orphans`.

    Parameters
    ----------
    repository
        The repository that used to produce it.
    table
        Dotted table name.
    kind
        What it is.
    state
        ``exists``, or ``dropped, restorable`` for a dropped table that can still be restored.
    """

    repository: str
    table: str
    kind: str
    state: str


def orphans(
    ctx: typer.Context, env: _ENV = None, limit: LIMIT = None, cursor: CURSOR = None
) -> None:
    """List tables earlier project versions produced that no current one does.

    One page at a time; the last line names the command for the next page when there is one.
    A dropped table that can still be restored is listed as ``dropped, restorable``.

    Parameters
    ----------
    ctx
        The Typer context.
    env
        Environment.
    limit
        `--limit`.
    cursor
        `--cursor`.
    """
    state = state_of(ctx)
    report = state.client().orphans.list(
        resolve_environment(state, env), limit=limit, cursor=cursor
    )
    if state.output == "json":
        _output.print_json(report)
    else:
        _output.emit(
            state,
            [
                _OrphanRow(
                    o.repository,
                    o.table,
                    o.kind or "",
                    "exists" if o.exists else "dropped, restorable",
                )
                for o in report.items
            ],
        )
        if report.hidden:
            typer.echo(f"{report.hidden} hidden")
    more_results(
        state,
        ["lakana", "orphans"],
        {"--env": env, "--limit": limit},
        report.next_cursor,
    )
