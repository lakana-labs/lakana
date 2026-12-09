"""The version check: a signed-in client newer than the server is refused in words.

The SDK and the CLI send their own version in `CLIENT_VERSION_HEADER` with every request. A
client whose ``major.minor`` is newer than the server's may call routes or send fields this
server does not have, so it is refused with a 400 that names both versions and both ways out.
An older client, or one that differs only in the patch version, always passes: a CLI fix
release never forces a server upgrade.

The refusal names the server's version, which only a signed-in caller may learn (as from
`GET /api/v1/info`). So the check runs in `get_principal`, after the credential is verified: a
caller without a valid one gets the 401 first, and a route that takes no credential (`/healthz`,
the CI token exchange, the sign-in links) never checks the client.

Never checked, so nothing that worked before is refused:

- a request without the header (the web interface, curl, another engine);
- a development, local or unparsable version, on either side (``1.5.0.dev3+g1a2b3c4``,
  ``0+unknown``): such a version says nothing reliable about the routes it knows;
- ``GET /api/v1/info``, which a client reads to learn the server's version;
- the Iceberg REST routes, whose clients are other engines.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from fastapi import Request
from starlette.routing import BaseRoute, Match

from lakana_core.errors import LakanaError

CLIENT_VERSION_HEADER = "X-Lakana-Client-Version"
"""The request header in which the SDK and the CLI name their own version."""

CLIENT_TOO_NEW = (
    "This lakana {client} needs a server running {needed} or later, and this server runs "
    "{server}. Upgrade the server, or install lakana {server_minor} "
    "(`uv tool install 'lakana=={server_minor}.*'`)."
)
"""The refusal of a client whose ``major.minor`` is newer than the server's."""

_RELEASE = re.compile(
    r"\A([0-9]{1,9})\.([0-9]{1,9})\.[0-9]{1,9}(?:(?:a|b|rc)[0-9]{1,9})?(?:\.post[0-9]{1,9})?\Z",
    re.ASCII,
)
"""A release or pre-release version; a development or local version does not match."""


class ClientNewerThanServer(LakanaError):
    """A client's ``major.minor`` is newer than the server's (HTTP 400).

    Server-only, like `PayloadTooLargeError`: raised by `refuse_newer_client` once the caller
    is authenticated.
    """

    code = "client_newer_than_server"


def _minor(version: str) -> tuple[int, int] | None:
    """Read the ``(major, minor)`` of a release.

    Parameters
    ----------
    version
        A version as a package's metadata or the header gives it.

    Returns
    -------
    tuple of int, or None
        The two numbers; `None` for a development, local or unparsable version.
    """
    match = _RELEASE.match(version)
    if match is None:
        return None
    return int(match.group(1)), int(match.group(2))


def client_too_new(client: str, server: str) -> bool:
    """Decide whether a client is newer than the server, by ``major.minor``.

    Parameters
    ----------
    client
        The client's version, from `CLIENT_VERSION_HEADER`.
    server
        The server's own version.

    Returns
    -------
    bool
        `True` when both are releases and the client's ``major.minor`` is greater; `False`
        otherwise, a development or unparsable version on either side included.
    """
    theirs, ours = _minor(client), _minor(server)
    return theirs is not None and ours is not None and theirs > ours


class ClientVersionCheck:
    """Decide whether a request's client is newer than the server.

    Kept on `app.state.client_version` by `create_app`; `refuse_newer_client` asks it.

    Parameters
    ----------
    server_version
        The server's own version.
    exempt
        The routes never checked: `GET /api/v1/info` and the Iceberg REST routes. Matched as
        the router matches them, so a `root_path` is handled the same.
    """

    def __init__(self, server_version: str, exempt: Iterable[BaseRoute]) -> None:
        self.server_version = server_version
        self._exempt = list(exempt)

    def refusal(self, request: Request) -> str | None:
        """Write the refusal for a request, if it is refused.

        Parameters
        ----------
        request
            The request.

        Returns
        -------
        str or None
            The message, or `None` for a request that passes.
        """
        client = request.headers.get(CLIENT_VERSION_HEADER)
        if client is None or not client_too_new(client, self.server_version):
            return None
        if any(route.matches(request.scope)[0] != Match.NONE for route in self._exempt):
            return None
        major, minor = _minor(client) or (0, 0)
        server_major, server_minor = _minor(self.server_version) or (0, 0)
        return CLIENT_TOO_NEW.format(
            client=client,
            needed=f"{major}.{minor}",
            server=self.server_version,
            server_minor=f"{server_major}.{server_minor}",
        )


def refuse_newer_client(request: Request) -> None:
    """Refuse an authenticated request whose client is newer than the server.

    Call only after the caller's credential is verified: the refusal names the server's
    version.

    Parameters
    ----------
    request
        The request.

    Raises
    ------
    ClientNewerThanServer
        When the client's ``major.minor`` is newer than the server's (400).
    """
    check = getattr(request.app.state, "client_version", None)
    message = check.refusal(request) if isinstance(check, ClientVersionCheck) else None
    if message is not None:
        raise ClientNewerThanServer(message)
