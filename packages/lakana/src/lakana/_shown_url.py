"""How a server's address is written where a person or a log can read it."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

NOT_VALID = "an address that is not valid"
"""Shown in place of an address that cannot be read."""

NO_SCHEME = "an address without http:// or https://"
"""Shown in place of ``localhost:8000``, which reads the same as ``user:password``."""

HIDDEN = "an address that is not shown, because it has an @ after the host"
"""Shown in place of an address that may be fine, or may have a password with a ``/`` in it."""


def names_a_host(url: str) -> bool:
    """Tell whether an address can be read and has a host.

    Parameters
    ----------
    url
        The address a person gave or stored.

    Returns
    -------
    bool
        False without ``//`` and a host, with a port that is not a number, or with a bracket
        that is not closed.
    """
    try:
        parts = urlsplit(url)
        _ = parts.port  # raises for a port that is not a number
        return bool(parts.hostname)
    except ValueError:
        return False


def query_mark(url: str) -> str | None:
    """Return the character where a query or fragment starts in an address.

    Every request appends its path to the address, so behind a query it never reaches the API.

    Parameters
    ----------
    url
        The address a person gave or stored.

    Returns
    -------
    str or None
        ``?`` or ``#``, whichever comes first; `None` for an address without either.
    """
    return next((char for char in url if char in "?#"), None)


def holds_credentials(url: str) -> bool:
    """Tell whether an address has a user or a password in it.

    Parameters
    ----------
    url
        The address a person gave or stored.

    Returns
    -------
    bool
        True for ``http://user:password@host``, also when its scheme is missing or it cannot be
        read; False for an ``@`` in the path.
    """
    try:
        user, at, _ = (urlsplit(url).netloc or url).rpartition("@")
    except ValueError:
        return "@" in url
    return bool(at and user.strip(":"))


def without_credentials(url: str) -> str:
    """Write a server's address without the parts that may hold a credential.

    Only for showing: requests and the profile file keep the address as it was given, and the
    result does not say whether the address works (`names_a_host` does).

    Parameters
    ----------
    url
        The address a person gave or stored.

    Returns
    -------
    str
        Scheme, host, port and path, without path parameters (``;...``); `NOT_VALID`,
        `NO_SCHEME` or `HIDDEN` when a password could be anywhere in it.
    """
    try:
        parts = urlsplit(url)
        _ = parts.port
    except ValueError:
        return NOT_VALID
    if not parts.netloc and parts.scheme in ("http", "https"):
        return NOT_VALID
    if not parts.netloc and (parts.scheme or "@" in url or ":" in url):
        return NO_SCHEME  # such as ``user:password@host`` and ``localhost:8000``
    if "@" in f"{parts.path}{parts.query}{parts.fragment}":
        return HIDDEN
    host = parts.netloc.rpartition("@")[2].partition(";")[0]
    path = re.sub(r";[^/]*", "", parts.path)
    return parts._replace(netloc=host, path=path, query="", fragment="").geturl()
