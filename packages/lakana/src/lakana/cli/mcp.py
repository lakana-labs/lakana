"""`lakana mcp serve`: offer the catalog, queries and runs to an AI agent as MCP tools."""

from __future__ import annotations

import logging
import sys
from collections.abc import Collection
from enum import StrEnum
from typing import Annotated

import typer

from lakana.cli._state import CliError, state_of
from lakana.client import Client
from lakana.errors import LakanaError

mcp_app = typer.Typer(
    help="Let an AI agent work with Lakana through the Model Context Protocol (MCP).",
    no_args_is_help=True,
)


class Allow(StrEnum):
    """What ``--allow`` lets an agent do."""

    DRY_RUNS = "dry-runs"
    RUNS = "runs"
    DEPLOYS = "deploys"


def _check_protected(client: Client, names: Collection[str]) -> None:
    """Refuse a name of ``--allow-protected`` that is no environment, which may be misspelled.

    Parameters
    ----------
    client
        The client of the person.
    names
        The names.

    Raises
    ------
    CliError
        If Lakana lists no such environment (exit 2). When it cannot be asked now, that is only
        said: each call reads the protection anyway.
    """
    try:
        known = {environment.name for environment in client.environments.iter()}
    except LakanaError:
        typer.echo(
            "Warning: Lakana could not be asked whether the environments of --allow-protected "
            "exist.",
            err=True,
        )
        return
    unknown = sorted(set(names) - known)
    if unknown:
        raise CliError(
            f"--allow-protected: you see no environment named {', '.join(unknown)}. "
            "lakana env list shows their names.",
            2,
        )


@mcp_app.command("serve")
def serve(
    ctx: typer.Context,
    metadata_only: Annotated[
        bool,
        typer.Option(
            "--metadata-only",
            help="Offer no tool that shows rows of tables, runs queries or reads task logs.",
        ),
    ] = False,
    allow: Annotated[
        list[Allow] | None,
        typer.Option(
            "--allow",
            help="Let the agent try out deploys (dry-runs), start, cancel and resume runs (runs), "
            "or deploy and roll back (deploys, which includes dry-runs). Repeat it for several.",
        ),
    ] = None,
    allow_protected: Annotated[
        list[str] | None,
        typer.Option(
            "--allow-protected",
            metavar="ENVIRONMENT",
            help="Let what --allow offers work in this protected environment too. Repeat it for "
            "several.",
        ),
    ] = None,
) -> None:
    """Serve Lakana's tools to an AI agent on this machine, over standard input and output.

    You do not run this yourself: name it in the settings of the agent's program as the command
    `lakana` with the arguments `mcp serve`, and the program starts it. Without --allow the tools
    change no data: they describe environments, tables, columns, glossary terms, lineage and join
    paths, run queries that read, and show runs, checks, deploys, models and task logs. The agent
    sees what you may see, since it asks with your sign-in: the profile, --profile, or `LAKANA_URL`
    and `LAKANA_TOKEN`. What the tools answer usually goes to the provider of the agent's model.

    With --metadata-only the agent gets no rows and no logs: the tools that run queries, preview
    a table or read a task's log are not offered, and the errors of tasks and checks, which may
    quote a value, are left out. Names, descriptions, SQL and definitions still go to the model.

    With --allow the agent may also change things: --allow dry-runs lets it check what a deploy
    would do, --allow runs start, cancel and resume runs, --allow deploys deploy a commit and roll
    back. A protected environment stays closed to all of it unless --allow-protected names it.
    When the agent's program can ask you, you are asked before each change; otherwise the option
    is your consent. Give the agent a token of its own: the audit log then tells what it did from
    what you did.

    It needs the package's extra named mcp. Notices and errors go to standard error. The command
    ends when the agent's program closes standard input.

    Parameters
    ----------
    ctx
        The Typer context.
    metadata_only
        `--metadata-only`.
    allow
        `--allow`.
    allow_protected
        `--allow-protected`.

    Raises
    ------
    CliError
        Without the mcp extra, or with a release of the library it cannot use (exit 3); with
        `--allow-protected` alone, or for an environment that does not exist (exit 2).
    ImportError
        For a mistake in this package itself.
    """
    try:
        from lakana.mcp._server import serve_stdio
    except ImportError as exc:  # not installed, or another package brought an older release
        if (exc.name or "").partition(".")[0] == "lakana":
            raise
        raise CliError(
            "lakana mcp serve needs the mcp extra, which is missing or too old here: "
            "pip install 'lakana[mcp]'",
            3,
        ) from exc
    if allow_protected and not allow:
        raise CliError("--allow-protected needs --allow, which says what the agent may do.", 2)
    state = state_of(ctx)
    client = state.client()
    if allow_protected:
        _check_protected(client, allow_protected)
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
    if state.verbose:
        logging.getLogger("lakana.mcp").setLevel(logging.DEBUG)
    if state.is_interactive():
        typer.echo(
            "Waiting for an agent on standard input. An agent's program starts this command "
            "itself; press Ctrl-C to end it.",
            err=True,
        )
    serve_stdio(
        client,
        metadata_only=metadata_only,
        allow=[one.value for one in allow or ()],
        protected=allow_protected or (),
    )


def register(app: typer.Typer) -> None:
    """Add the `mcp` group to the root app.

    Parameters
    ----------
    app
        The root Typer app.
    """
    app.add_typer(mcp_app, name="mcp")
