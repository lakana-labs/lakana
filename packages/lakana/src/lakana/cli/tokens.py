"""`lakana token *` (personal access tokens) and `lakana task-token *`."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Annotated

import typer

from lakana._http import WHOLE_LIST_PAGE
from lakana.cli import _output
from lakana.cli._paging import CURSOR, LIMIT, more_results
from lakana.cli._state import CliError, confirm, resolve_environment, state_of

token_app = typer.Typer(help="Manage personal access tokens.", no_args_is_help=True)
task_token_app = typer.Typer(help="List, mint and revoke task tokens.", no_args_is_help=True)

_DROPPABLE = ("revoked_at", "created_at", "last_used_at", "expires_at")
"""The columns of a token list left out first, when the terminal is too narrow for all of them."""

_TASK_DROPPABLE = ("asset_scope", "issued_at", "job", "asset")
"""The columns of a task-token list left out first, when the terminal is too narrow."""

_YES = Annotated[bool, typer.Option("--yes", help="Don't ask for confirmation.")]

_EXPIRES_IN = re.compile(r"([1-9][0-9]{0,17})d?")
"""An expiry in days: a whole number of at most 18 digits, optionally followed by ``d``. Any
such number past the instance's maximum reaches the server, which refuses it naming the limit."""

NEVER = "never"
"""The `--expires-in` value of a token that never expires."""


def _expires_in(value: str | None) -> str | None:
    """Check `--expires-in` before any request.

    Parameters
    ----------
    value
        The option's value.

    Returns
    -------
    str or None
        The value, unchanged.

    Raises
    ------
    typer.BadParameter
        For anything but a number of days (``30d`` or ``30``) or ``never``.
    """
    if value is None or value == NEVER or _EXPIRES_IN.fullmatch(value):
        return value
    raise typer.BadParameter(
        f"{value[:40]!r} is no expiry: give a number of days, such as 30d (at most 18 digits), "
        "or 'never'."
    )


def expiry_text(expires_at: datetime | None) -> str:
    """Say when a token stops working, as the CLI writes it.

    Parameters
    ----------
    expires_at
        Its expiry; `None` for none.

    Returns
    -------
    str
        ``expires on 2027-02-27 09:00 UTC``, or ``never expires``.
    """
    if expires_at is None:
        return "never expires"
    return f"expires on {expires_at.astimezone(UTC):%Y-%m-%d %H:%M} UTC"


@token_app.command("issue")
def issue(
    ctx: typer.Context,
    principal: str,
    name: str,
    expires_in: Annotated[
        str | None,
        typer.Option(
            "--expires-in",
            metavar="DAYS",
            callback=_expires_in,
            help=(
                "How long the token works, in days (such as 30d); 'never' for no expiry, if an "
                "administrator allows it. Default: 90 days, or the instance's shorter maximum."
            ),
        ),
    ] = None,
) -> None:
    """Issue a personal access token named NAME for PRINCIPAL; the token is shown once.

    The token expires after 90 days unless --expires-in says otherwise. The maximum is 90 days
    for people and for service accounts unless an administrator raised it (up to 365 days, in
    the web interface under Settings, Sign-in); a token that never expires needs an
    administrator to allow it there.

    Parameters
    ----------
    ctx
        The Typer context.
    principal
        The principal the token authenticates as.
    name
        A label for the token.
    expires_in
        `--expires-in`: the number of days, or ``never``.
    """
    state = state_of(ctx)
    tokens = state.client().tokens
    if expires_in == NEVER:
        issued = tokens.issue(principal, name, no_expiry=True)
    elif expires_in is not None:
        issued = tokens.issue(principal, name, expires_in_days=int(expires_in.removesuffix("d")))
    else:
        issued = tokens.issue(principal, name)
    if state.output == "json":
        _output.print_json(issued)
    else:
        _output.done(
            state,
            f"Issued token {issued.key_id} ({_output.inline(name)}) "
            f"for {_output.inline(principal)}; it {expiry_text(issued.expires_at)}",
        )
    _output.print_secret(state, "Token", issued.token)
    _output.next_step(
        state,
        f"Give this token to {_output.inline(principal)} over a trusted channel; "
        "they run `lakana login`.",
    )


@token_app.command("list")
def list_tokens(
    ctx: typer.Context,
    principal: Annotated[
        str | None, typer.Argument(help="Whose tokens to list; yours when left out.")
    ] = None,
    all_owners: Annotated[
        bool,
        typer.Option(
            "--every-owner",
            help="List every owner's live tokens, with an owner column (admin only).",
        ),
    ] = False,
    limit: LIMIT = None,
    cursor: CURSOR = None,
) -> None:
    """List your tokens, or PRINCIPAL's (never their secrets).

    Each row says when the token expires, and exceeds_policy is True for a working token that
    lives longer than the instance's token policy would let a new one (no expiry, or more days
    than the maximum): replace it with a new token and revoke the old one. Without a name, your
    own. `--every-owner` lists the live tokens of every owner, newest first, with
    an owner column; it needs the ADMIN role and prints a "More results" line with the command
    that shows the next page.

    Parameters
    ----------
    ctx
        The Typer context.
    principal
        The principal; yourself when left out.
    all_owners
        `--every-owner`: every owner's live tokens.
    limit
        Most tokens returned (1 to 1,000) with `--every-owner`; the server's default when omitted.
    cursor
        The cursor of the page to show with `--every-owner`.

    Raises
    ------
    CliError
        With exit code 2, if `--every-owner` is given with a name, or `--limit` or `--cursor`
        without `--every-owner`.
    """
    if all_owners and principal is not None:
        raise CliError("--every-owner lists every owner's tokens; leave out PRINCIPAL.")
    if not all_owners and (limit is not None or cursor is not None):
        raise CliError("--limit and --cursor page the --every-owner list.")
    state = state_of(ctx)
    client = state.client()
    if all_owners:
        page = client.tokens.list(limit=limit, cursor=cursor)
        _output.emit_page(state, page, droppable=_DROPPABLE)
        more_results(
            state,
            ["lakana", "token", "list", "--every-owner"],
            {"--limit": limit},
            page.next_cursor,
        )
        return
    who = principal if principal is not None else client.whoami().name
    _output.emit_list(
        state,
        list(client.tokens.iter(principal=who, page_size=WHOLE_LIST_PAGE)),
        droppable=_DROPPABLE,
    )


@token_app.command("revoke")
def revoke(ctx: typer.Context, principal: str, key_id: str, yes: _YES = False) -> None:
    """Revoke PRINCIPAL's token KEY_ID.

    Parameters
    ----------
    ctx
        The Typer context.
    principal
        The principal.
    key_id
        The token's key id.
    yes
        Skip the confirmation prompt.
    """
    state = state_of(ctx)
    confirm(state, f"Revoke token {key_id} of {principal!r}?", yes)
    state.client().tokens.revoke(principal, key_id)
    _output.done(state, f"Revoked token {key_id}")


@task_token_app.command("list")
def list_task_tokens(
    ctx: typer.Context,
    env: Annotated[
        str | None,
        typer.Option(
            "--env",
            help="Only this environment's tokens. Without it, every environment: the profile's "
            "default environment is not applied.",
        ),
    ] = None,
    limit: LIMIT = None,
    cursor: CURSOR = None,
) -> None:
    """List the live task tokens, newest first (admin only).

    Lists the tokens neither revoked nor expired, with the principal each signs in as, its
    environment, its dates and, for a token a worker minted for a task, the run, job and asset.
    Never a token's value. Without `--env`, every environment: a list across environments is the
    useful default for an administrator, so the profile's default environment is not applied. It
    prints a "More results" line with the command that shows the next page.

    Parameters
    ----------
    ctx
        The Typer context.
    env
        Only this environment's tokens.
    limit
        Most tokens returned (1 to 1,000); the server's default when omitted.
    cursor
        The cursor of the page to show.
    """
    state = state_of(ctx)
    page = state.client().task_tokens.list(environment=env, limit=limit, cursor=cursor)
    _output.emit_page(state, page, droppable=_TASK_DROPPABLE)
    more_results(
        state,
        ["lakana", "task-token", "list"],
        {"--env": env, "--limit": limit},
        page.next_cursor,
    )


@task_token_app.command("mint")
def mint(
    ctx: typer.Context,
    principal: str,
    scope: Annotated[
        list[str], typer.Option("--scope", help="Asset pattern, e.g. bronze.* (repeatable).")
    ],
    ttl: Annotated[int, typer.Option("--ttl", min=1, help="Lifetime in seconds.")],
    env: Annotated[
        str | None, typer.Option("--env", help="Environment (default: the profile's).")
    ] = None,
) -> None:
    """Mint a task token for PRINCIPAL; the token is shown once.

    PRINCIPAL is your own name, unless you are an instance admin.

    Parameters
    ----------
    ctx
        The Typer context.
    principal
        The principal the token authenticates as. Your own name, unless you
        are an instance admin.
    scope
        The asset patterns it may touch.
    ttl
        Its lifetime in seconds.
    env
        The one environment it may touch.
    """
    state = state_of(ctx)
    environment = resolve_environment(state, env)
    minted = state.client().task_tokens.mint(
        environment, principal=principal, asset_scope=scope, ttl_seconds=ttl
    )
    if state.output == "json":
        _output.print_json(minted)
    else:
        _output.done(
            state,
            f"Minted task token {minted.key_id} for {_output.inline(principal)} "
            f"in {_output.inline(environment)}",
        )
    _output.print_secret(state, "Token", minted.token)


@task_token_app.command("revoke")
def revoke_task_token(ctx: typer.Context, key_id: str, yes: _YES = False) -> None:
    """Revoke task token KEY_ID.

    Parameters
    ----------
    ctx
        The Typer context.
    key_id
        The task token's key id.
    yes
        Skip the confirmation prompt.
    """
    state = state_of(ctx)
    confirm(state, f"Revoke task token {key_id}?", yes)
    state.client().task_tokens.revoke(key_id)
    _output.done(state, f"Revoked task token {key_id}")


def register(app: typer.Typer) -> None:
    """Add the `token` and `task-token` groups to the root app.

    Parameters
    ----------
    app
        The root app.
    """
    app.add_typer(token_app, name="token")
    app.add_typer(task_token_app, name="task-token")
