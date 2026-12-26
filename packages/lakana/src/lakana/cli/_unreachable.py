"""The message for a server the CLI could not reach: which one, why, and what to do next.

The SDK says only "Could not reach <url>: ConnectError". A person with two instances (one on
their own machine under the profile `local`, a stopped Compose bundle under `team`) learns
from that neither which profile was used nor how to choose the other, so the CLI names the
profile, the operating system's reason, and the commands that choose another profile.
"""

from __future__ import annotations

import contextlib
import os
import socket
from typing import Any

from lakana._shown_url import NO_SCHEME, without_credentials
from lakana.cli import _output, _profiles
from lakana.cli._state import CliState
from lakana.errors import ConfigError, LakanaConnectionError, LakanaError, NotFound

_CHECK = "Check the URL and that the server is running."


def _reason(exc: LakanaConnectionError) -> str:
    """Say in words why the connection failed, from the chain of causes.

    Parameters
    ----------
    exc
        The SDK's error; its cause is httpx's error, whose cause is the operating system's.

    Returns
    -------
    str
        "connection refused" or "host name not found", else the name of httpx's error.
    """
    cause: BaseException | None = exc.__cause__
    while cause is not None:
        if isinstance(cause, ConnectionRefusedError):
            return "connection refused"
        if isinstance(cause, socket.gaierror):
            return "host name not found"
        cause = cause.__cause__ or cause.__context__
    return type(exc.__cause__ or exc).__name__


def _address(exc: LakanaError) -> str | None:
    """Return the address a failed request went to, as the SDK noted it on the error.

    Parameters
    ----------
    exc
        The SDK's error, or one with better words that replaced it.

    Returns
    -------
    str or None
        The address to show; `None` when no request to the server failed.
    """
    error: BaseException | None = exc
    while error is not None:
        if isinstance(error, LakanaError) and error._server_address is not None:
            return error._server_address
        error = error.__cause__ or error.__context__
    return None


def _source(state: CliState, address: str) -> str | None:
    """Say what gave the address, if that was not a profile.

    Parameters
    ----------
    state
        The CLI state.
    address
        The address the client asked.

    Returns
    -------
    str or None
        ``--url`` or ``LAKANA_URL``; `None` for any other source.
    """
    if state.login_source is not None:
        return state.login_source or None
    given = ((state.url, "--url"), (os.environ.get("LAKANA_URL"), "LAKANA_URL"))
    return next((name for url, name in given if url and _is(url, address)), None)


def _is(url: str, address: str) -> bool:
    """Tell whether a URL is the address of an error.

    Parameters
    ----------
    url
        A URL as it was given or stored.
    address
        The address as it is shown.

    Returns
    -------
    bool
        True when the URL is shown so.
    """
    return without_credentials(url) == address


def _profile_at(state: CliState, address: str) -> tuple[str | None, list[str]]:
    """Return the profile in effect if it gave the address.

    Parameters
    ----------
    state
        The CLI state.
    address
        The address the client asked.

    Returns
    -------
    tuple
        The profile's name, `None` when the address is not from it; and the other profiles.
    """
    data: dict[str, Any] = {}
    if state.login_source is None:
        with contextlib.suppress(ConfigError, OSError):
            data = _profiles.load(state.profile_path())
    profiles: dict[str, Any] = data.get("profiles", {})
    name = _profiles.active_profile_name(data, state.profile)
    if name is None or not _is(profiles.get(name, {}).get("url", ""), address):
        return None, []
    return name, sorted(other for other in profiles if other != name)


def no_route_message(state: CliState, exc: LakanaError) -> str:
    """Write the message for a 404 that says the server does not have the path at all.

    Parameters
    ----------
    state
        The CLI state, for `--url`, `--profile` and the profile file.
    exc
        The SDK's error.

    Returns
    -------
    str
        Both causes: first the address, with where it came from, then the older server.
    """
    address = _address(exc)
    wrong = ""
    if address is not None:
        source = _source(state, address)
        name, _ = _profile_at(state, address) if source is None else (None, [])
        where = f" in the profile {name!r}" if name else f" in {source}" if source else ""
        wrong = f"The address{where} may be wrong: {_output.inline(address, 1000)}. "
    older = (
        str(exc)
        if isinstance(exc.__context__, NotFound)
        else "The server does not have what this command asks for; it is older than this "
        "command line. Upgrade the server, or install the `lakana` of the server's minor version."
    )
    return f"{wrong}If the address is right: {older}" if wrong else older


def unreachable_message(state: CliState, exc: LakanaConnectionError) -> str:
    """Write the message for a server that could not be reached, with the next step in it.

    The next step is part of the message, not a hint line, so `--output json` carries it too.

    Parameters
    ----------
    state
        The CLI state, for `--url`, `--profile` and the profile file.
    exc
        The SDK's error.

    Returns
    -------
    str
        The server named by where its URL came from (`--url`, `LAKANA_URL`, or the profile
        in effect, with the other profiles to choose instead), the reason, and the next step.
    """
    address = exc._server_address
    if address is None:
        # Not the plain error of a request: another service, or an upload that says itself what
        # became of it and what to do.
        return str(exc)
    source = _source(state, address)
    reason = _reason(exc)
    shown = _output.inline(address, 1000)
    name, others = _profile_at(state, address) if source is None else (None, [])
    if name is None:
        origin = f" (from {source})" if source else ""
        return f"Could not reach {shown}{origin} ({reason}). {_CHECK}"
    found = f"Could not reach profile {name!r} at {shown} ({reason})."
    if address == NO_SCHEME:
        return (
            f"{found} Give the whole address: lakana login --profile {_output.shell_word(name)} "
            "--url http://HOST:PORT, or https:// for a server with TLS."
        )
    if not others:
        return (
            f"{found} Start that instance, or add a profile for another one with "
            "lakana login --profile NAME --url URL."
        )
    other = _output.shell_word(others[0])
    return (
        f"{found} Start that instance, or use another profile: lakana --profile {other} "
        f"COMMAND, or make it the default with lakana profile use {other} "
        "(all profiles: lakana profile list)."
    )
