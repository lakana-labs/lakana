"""`lakana principal *`: manage users and service accounts."""

from __future__ import annotations

from datetime import date
from enum import StrEnum
from typing import Annotated

import typer

from lakana.cli import _output
from lakana.cli._deprecation import renamed_values
from lakana.cli._override import OVERRIDE_MANAGED, OVERRIDE_REASON, override_reason
from lakana.cli._paging import CURSOR, LIMIT, ORDER, SEARCH, more_results, sort_option
from lakana.cli._state import confirm, state_of

principal_app = typer.Typer(help="Manage principals.", no_args_is_help=True)


class PrincipalType(StrEnum):
    """The values `--type` accepts."""

    USER = "USER"
    SERVICE_ACCOUNT = "SERVICE_ACCOUNT"


_OLD_TYPES = {"user": "USER", "service-account": "SERVICE_ACCOUNT"}
"""The spellings of `--type` before 0.26, deprecated until 1.0.0 (#970)."""


@principal_app.command("create", cls=renamed_values("--type", _OLD_TYPES, since=date(2026, 12, 23)))
def create(
    ctx: typer.Context,
    name: str,
    principal_type: Annotated[
        PrincipalType,
        typer.Option(
            "--type", help="USER for a person, SERVICE_ACCOUNT for a script or a pipeline."
        ),
    ],
    override_managed: OVERRIDE_MANAGED = False,
    reason: OVERRIDE_REASON = None,
) -> None:
    """Create principal NAME.

    Parameters
    ----------
    ctx
        The Typer context.
    name
        The principal name.
    principal_type
        User or service account.
    override_managed
        `--override-managed`: create a service account although an access file manages its scope.
    reason
        `--reason`: why you create a service account anyway.
    """
    why = override_reason(override_managed, reason)
    state = state_of(ctx)
    principal = state.client().principals.create(name, principal_type.value, override_reason=why)
    who = _output.shell_word(name)
    _output.done(
        state,
        f"Created {principal_type.value.lower().replace('_', ' ')} {_output.inline(name)}\n"
        "It can do nothing yet. Next:\n"
        f"  lakana grant create --principal {who} --role ANALYST --kind ENVIRONMENT --env ENV\n"
        f"  lakana token issue {who} NAME",
        principal,
    )


@principal_app.command("list")
def list_principals(
    ctx: typer.Context,
    search: SEARCH = None,
    limit: LIMIT = None,
    cursor: CURSOR = None,
    sort: Annotated[
        str | None,
        sort_option("created (the default, newest first), name or status (the active first)"),
    ] = None,
    order: ORDER = None,
) -> None:
    """List principals, newest first, or sorted by --sort and --order.

    `--search TEXT` lists those whose name contains TEXT, in any letter case. A long list
    prints a "More results" line with the command that shows the next page.

    Parameters
    ----------
    ctx
        The Typer context.
    search
        Only names that contain this text.
    limit
        Most principals returned (1 to 1,000); the server's default when omitted.
    cursor
        The cursor of the page to show.
    sort
        The field the principals are sorted by.
    order
        ``asc`` or ``desc``.
    """
    state = state_of(ctx)
    page = state.client().principals.list(
        search=search, limit=limit, cursor=cursor, sort=sort, order=order
    )
    # The link to the identity provider is a record of its own: `principal show` shows it.
    _output.emit_page(state, page, columns=("name", "type", "is_active", "held_admin"))
    more_results(
        state,
        ["lakana", "principal", "list"],
        {"--search": search, "--limit": limit, "--sort": sort, "--order": order},
        page.next_cursor,
    )


@principal_app.command("show")
def get(ctx: typer.Context, name: str) -> None:
    """Show principal NAME.

    Parameters
    ----------
    ctx
        The Typer context.
    name
        The principal name.
    """
    state = state_of(ctx)
    _output.emit(state, state.client().principals.get(name))


@principal_app.command("deactivate")
def deactivate(
    ctx: typer.Context,
    name: str,
    yes: Annotated[bool, typer.Option("--yes", help="Don't ask for confirmation.")] = False,
    override_managed: OVERRIDE_MANAGED = False,
    reason: OVERRIDE_REASON = None,
) -> None:
    """Deactivate principal NAME; its credentials stop working.

    Parameters
    ----------
    ctx
        The Typer context.
    name
        The principal name.
    yes
        Skip the confirmation prompt.
    override_managed
        `--override-managed`: deactivate a service account although an access file manages it.
    reason
        `--reason`: why you deactivate a service account anyway.
    """
    why = override_reason(override_managed, reason)
    state = state_of(ctx)
    confirm(state, f"Deactivate principal {name!r}? Its tokens stop working.", yes)
    state.client().principals.deactivate(name, override_reason=why)
    _output.done(state, f"Deactivated principal {_output.inline(name)}")


@principal_app.command("unlink-provider")
def unlink_provider(
    ctx: typer.Context,
    name: str,
    yes: Annotated[bool, typer.Option("--yes", help="Don't ask for confirmation.")] = False,
) -> None:
    """Unlink person NAME from the identity provider; they come back with a recovery link.

    Parameters
    ----------
    ctx
        The Typer context.
    name
        The principal name.
    yes
        Skip the confirmation prompt.
    """
    state = state_of(ctx)
    confirm(
        state,
        f"Unlink {name!r} from the identity provider? Their passkeys are deleted, their personal "
        "API tokens revoked, their sessions ended and their open sign-in links withdrawn; they "
        "come back with a new recovery link.",
        yes,
    )
    state.client().principals.unlink_provider(name)
    _output.done(state, f"Unlinked {_output.inline(name)} from the identity provider")
    _output.next_step(
        state, f"Send them a recovery link: lakana recovery create {_output.shell_word(name)}"
    )


def register(app: typer.Typer) -> None:
    """Add the `principal` group to the root app.

    Parameters
    ----------
    app
        The root app.
    """
    app.add_typer(principal_app, name="principal")
