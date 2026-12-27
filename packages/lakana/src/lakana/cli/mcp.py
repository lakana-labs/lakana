"""`lakana mcp serve`: offer the catalog, queries and runs to an AI agent as MCP tools."""

from __future__ import annotations

import logging
import sys
from typing import Annotated

import typer

from lakana.cli._state import CliError, state_of

mcp_app = typer.Typer(
    help="Let an AI agent work with Lakana through the Model Context Protocol (MCP).",
    no_args_is_help=True,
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
) -> None:
    """Serve Lakana's tools to an AI agent on this machine, over standard input and output.

    You do not run this yourself: name it in the settings of the agent's program as the command
    `lakana` with the arguments `mcp serve`, and the program starts it. The tools change no data:
    they describe environments, tables, columns, glossary terms, lineage and join paths, run
    queries that read, and show runs, checks, deploys, models and task logs. The agent sees what
    you may see, since it asks with your sign-in: the profile, --profile, or `LAKANA_URL` and
    `LAKANA_TOKEN`. What the tools answer usually goes to the provider of the agent's model.

    With --metadata-only the agent gets no rows and no logs: the tools that run queries, preview
    a table or read a task's log are not offered, and the errors of tasks and checks, which may
    quote a value, are left out. Names, descriptions, SQL and definitions still go to the model.

    It needs the package's extra named mcp. Notices and errors go to standard error. The command
    ends when the agent's program closes standard input.

    Parameters
    ----------
    ctx
        The Typer context.
    metadata_only
        `--metadata-only`.

    Raises
    ------
    CliError
        Without the mcp extra, or with a release of the library it cannot use (exit 3).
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
    state = state_of(ctx)
    client = state.client()
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
    if state.verbose:
        logging.getLogger("lakana.mcp").setLevel(logging.DEBUG)
    if state.is_interactive():
        typer.echo(
            "Waiting for an agent on standard input. An agent's program starts this command "
            "itself; press Ctrl-C to end it.",
            err=True,
        )
    serve_stdio(client, metadata_only=metadata_only)


def register(app: typer.Typer) -> None:
    """Add the `mcp` group to the root app.

    Parameters
    ----------
    app
        The root Typer app.
    """
    app.add_typer(mcp_app, name="mcp")
