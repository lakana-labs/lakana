"""`lakana mcp serve`: offer the catalog, queries and runs to AI agents as MCP tools."""

from __future__ import annotations

import ipaddress
import logging
import os
import socket
import sys
from collections.abc import Callable, Collection
from enum import StrEnum
from typing import Annotated
from urllib.parse import urlsplit

import typer

from lakana._http import server_connection
from lakana._shown_url import holds_credentials, names_a_host
from lakana.cli._state import CliError, CliState, is_loopback_url, state_of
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


_HOST = "127.0.0.1"
_PORT = 8766
_PATH = "/mcp"


def _instance(state: CliState) -> str:
    """Find the address of the one Lakana that the agents' tokens go to.

    The file with the profiles is not opened, since it holds tokens: this process has none.

    Parameters
    ----------
    state
        The CLI state with `--url` and `--profile`.

    Returns
    -------
    str
        The address.

    Raises
    ------
    CliError
        If a profile was named, no address, or one with a user and a password (exit 2).
    ConfigError
        If it is no address.
    """
    if state.profile:
        raise CliError(
            "--http uses no profile: each agent sends a token of its own. Name the instance with "
            "--url or LAKANA_URL.",
            2,
        )
    url = state.url or os.environ.get("LAKANA_URL")
    if not url:
        raise CliError(
            "--http needs the address of your Lakana, to which the agents' tokens go: pass --url "
            "before 'mcp', or set LAKANA_URL. It uses no profile, since each agent sends a token "
            "of its own.",
            2,
        )
    if holds_credentials(url):
        raise CliError(
            "--http holds no credential, so the address of your Lakana must be without a user and "
            "a password.",
            2,
        )
    server_connection(url)
    if not names_a_host(url) or urlsplit(url).scheme.lower() not in {"http", "https"}:
        raise CliError("The address of your Lakana must begin with https:// or http://.", 2)
    return url


def _site(value: str, option: str, *, path: bool) -> tuple[str, str]:
    """Read the address of a site.

    Parameters
    ----------
    value
        The address.
    option
        The option it was given with.
    path
        Whether it may have a path.

    Returns
    -------
    tuple of str
        Its scheme, and its host with the port if it names one.

    Raises
    ------
    CliError
        If it is no such address (exit 2).
    """
    parts = urlsplit(value) if names_a_host(value) else None
    if (
        parts is None
        or parts.scheme.lower() not in {"http", "https"}
        or parts.username is not None
        or parts.query
        or parts.fragment
        or "*" in value
        or not (path or parts.path in {"", "/"})
    ):
        raise CliError(f"{option} takes an address such as https://mcp.example.com.", 2)
    return parts.scheme.lower(), parts.netloc.lower()


def _address(host: str, port: int) -> str:
    """Look up the address to listen on.

    Parameters
    ----------
    host
        The address, or a name of one.
    port
        The port.

    Returns
    -------
    str
        The address.

    Raises
    ------
    CliError
        If there is none (exit 1).
    """
    try:
        return str(socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)[0][4][0])
    except OSError as exc:
        raise CliError(_cannot_listen(host, port, exc), 1) from exc


def _listen(address: str, port: int) -> socket.socket:
    """Listen on an address.

    Parameters
    ----------
    address
        The address.
    port
        The port; 0 for a free one.

    Returns
    -------
    socket.socket
        The listening socket.

    Raises
    ------
    CliError
        If that is not possible, for example because another program listens there (exit 1).
    """
    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    try:
        return socket.create_server((address, port), family=family)
    except OSError as exc:
        raise CliError(_cannot_listen(address, port, exc), 1) from exc


def _cannot_listen(host: str, port: int, exc: OSError) -> str:
    """Say why the server cannot listen.

    Parameters
    ----------
    host
        The address, or a name of one.
    port
        The port.
    exc
        What the system says.

    Returns
    -------
    str
        The message.
    """
    return (
        f"Could not listen on {host}, port {port}: {exc.strerror}. Choose another with --host "
        "and --port."
    )


def _other_uvicorn(lacking: str) -> str:
    """Say that the installed uvicorn does not fit.

    Parameters
    ----------
    lacking
        What it does not have.

    Returns
    -------
    str
        The message.
    """
    return (
        "--http does not work with the uvicorn that is installed here: "
        f"without {lacking} it could not cut off clients that are too slow. Install one that "
        "fits: pip install 'uvicorn==0.58.0'"
    )


def _shared(
    serve_http: Callable[..., None],
    state: CliState,
    host: str,
    port: int,
    public_url: str | None,
    origins: Collection[str],
    allow: Collection[Allow],
    protected: Collection[str],
    *,
    metadata_only: bool,
    unattended: bool,
) -> None:
    """Serve several agents over HTTP, after saying who may reach the server and how.

    Parameters
    ----------
    serve_http
        `lakana.mcp._http.serve_http`.
    state
        The CLI state.
    host, port, public_url, origins, allow, protected, metadata_only, unattended
        The options of the command.

    Raises
    ------
    CliError
        For an option that does not fit the others, or when it cannot listen.
    """
    url = _instance(state)
    scheme, public = _site(public_url, "--public-url", path=True) if public_url else ("", "")
    named = ["://".join(_site(origin, "--allow-origin", path=False)) for origin in origins]
    address = _address(host, port)
    local = ipaddress.ip_address(address.partition("%")[0]).is_loopback
    if not (local or public):
        raise CliError(
            f"--host {host} lets other machines reach the server, and it has no TLS of its "
            "own. Put a reverse proxy with TLS in front of it and name the address that the "
            "agents use: --public-url https://mcp.example.com",
            2,
        )
    listening = _listen(address, port)
    with listening:
        port = listening.getsockname()[1]
        shown = f"[{address}]" if ":" in address else address
        reached = public_url.rstrip("/") if public_url else f"http://{shown}:{port}"
        reached = reached if reached.endswith(_PATH) else reached + _PATH
        typer.echo(f"Serving AI agents at {reached}. Press Ctrl-C to end.", err=True)
        if scheme == "http":
            typer.echo(
                "Warning: --public-url begins with http://, so the agents' tokens travel in clear "
                "text, and anyone on the way can read and use them. Use https:// with a reverse "
                "proxy unless nobody else can reach this network.",
                err=True,
            )
        elif not local:
            typer.echo(
                f"Warning: the server listens on {shown}:{port} without TLS. What reaches it there "
                "travels in clear text, tokens too: let only the reverse proxy reach this port.",
                err=True,
            )
        if urlsplit(url).scheme.lower() == "http" and not is_loopback_url(url):
            typer.echo(
                "Warning: the address of your Lakana begins with http:// and is on another "
                "machine, so every agent's token travels there in clear text, and anyone on the "
                "way can read and use it. Use https:// unless nobody else can reach this network. "
                "A proxy that the environment names is not used for this address.",
                err=True,
            )
        if os.environ.get("LAKANA_TOKEN"):
            typer.echo(
                "Note: LAKANA_TOKEN is set and not used: each agent sends a token of its own.",
                err=True,
            )
        serve_http(
            url,
            listening,
            hosts=[public, public.removesuffix(":443" if scheme == "https" else ":80")]
            if public
            else [],
            origins=named,
            metadata_only=metadata_only,
            allow=[one.value for one in allow],
            protected=protected,
            unattended=unattended,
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
            help="Let what --allow offers work in this protected environment too. A person must "
            "still agree to each change there. Repeat it for several.",
        ),
    ] = None,
    unattended: Annotated[
        bool,
        typer.Option(
            "--unattended",
            help="Ask nobody before what --allow offers, for an agent that runs without a person. "
            "It does not hold in a protected environment: a person must agree there.",
        ),
    ] = False,
    http: Annotated[
        bool,
        typer.Option(
            "--http",
            help="Serve several agents over HTTP, each with the token that it sends itself.",
        ),
    ] = False,
    host: Annotated[
        str | None,
        typer.Option("--host", help=f"With --http: the address to listen on (default {_HOST})."),
    ] = None,
    port: Annotated[
        int | None,
        typer.Option(
            "--port",
            min=0,
            max=65535,
            help=f"With --http: the port to listen on (default {_PORT}; 0 takes a free one).",
        ),
    ] = None,
    public_url: Annotated[
        str | None,
        typer.Option(
            "--public-url",
            help="With --http: the address that the agents use, such as https://mcp.example.com, "
            "when it is not that of this machine.",
        ),
    ] = None,
    allow_origin: Annotated[
        list[str] | None,
        typer.Option(
            "--allow-origin",
            metavar="ORIGIN",
            help="With --http: accept requests that carry this Origin header, such as "
            "https://agents.example.com. Repeat it for several.",
        ),
    ] = None,
) -> None:
    """Serve Lakana's tools to an AI agent on this machine, or with --http to several.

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
    is your consent. Not so in a protected environment: a change there always needs a person's yes,
    even in one that --allow-protected names, and is refused when the program cannot ask. Give the
    agent a token of its own: the audit log then tells what it did from what you did.

    With --unattended nobody is asked outside protected environments: there --allow is the consent
    to every change. It is for an agent that runs without a person, on a schedule for example, whose
    program closes every question.

    With --http the command serves several people's agents at /mcp until you end it. It has no
    sign-in of its own and uses neither your profile nor `LAKANA_TOKEN`: each request brings a token
    of Lakana, is answered with the rights behind that token, and is refused without one. The tokens
    go only to the instance of --url or `LAKANA_URL`. The options above hold for everybody who uses
    the process, so start one for each purpose. It listens on this machine only, without TLS; for
    other machines put a reverse proxy with TLS in front of it and name its address with
    --public-url.

    It needs the package's extra named mcp. Notices and errors go to standard error. Without
    --http the command ends when the agent's program closes standard input.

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
    unattended
        `--unattended`.
    http
        `--http`.
    host
        `--host`.
    port
        `--port`.
    public_url
        `--public-url`.
    allow_origin
        `--allow-origin`.

    Raises
    ------
    CliError
        Without the mcp extra, or with a release of the library it cannot use (exit 3); with
        `--allow-protected` or `--unattended` alone, for an environment that does not exist, with
        an option of `--http` alone, or for an address that cannot be used (exit 2).
    ImportError
        For a mistake in this package itself.
    """
    try:
        from lakana.mcp._server import serve_stdio

        if http:
            from lakana.mcp._http import lacking_in_uvicorn, serve_http

            if lacking := lacking_in_uvicorn():
                raise CliError(_other_uvicorn(", ".join(lacking)), 3)
    except ImportError as exc:  # not installed, or another package brought an older release
        if (exc.name or "").startswith("uvicorn."):  # it is there, but built in another way
            raise CliError(_other_uvicorn(str(exc.name)), 3) from exc
        if (exc.name or "").partition(".")[0] == "lakana":
            raise
        raise CliError(
            "lakana mcp serve needs the mcp extra, which is missing or too old here: "
            "pip install 'lakana[mcp]'",
            3,
        ) from exc
    if allow_protected and not allow:
        raise CliError("--allow-protected needs --allow, which says what the agent may do.", 2)
    if unattended and not allow:
        raise CliError(
            "--unattended needs --allow, which says what the agent may do. Without it nothing is "
            "changed, and nobody is asked anyway.",
            2,
        )
    state = state_of(ctx)
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
    if state.verbose:
        logging.getLogger("lakana.mcp").setLevel(logging.DEBUG)
    if unattended:
        typer.echo(
            "Note: --unattended is set: no person confirms what --allow offers. Only a change in a "
            "protected environment needs a person's yes, as always.",
            err=True,
        )
    if http:
        _shared(
            serve_http,
            state,
            _HOST if host is None else host,
            _PORT if port is None else port,
            public_url,
            allow_origin or (),
            allow or (),
            allow_protected or (),
            metadata_only=metadata_only,
            unattended=unattended,
        )
        return
    if any(option is not None for option in (host, port, public_url, allow_origin)):
        raise CliError("--host, --port, --public-url and --allow-origin need --http.", 2)
    client = state.client()
    if allow_protected:
        _check_protected(client, allow_protected)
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
        unattended=unattended,
    )


def register(app: typer.Typer) -> None:
    """Add the `mcp` group to the root app.

    Parameters
    ----------
    app
        The root Typer app.
    """
    app.add_typer(mcp_app, name="mcp")
