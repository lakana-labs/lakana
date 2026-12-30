"""Which credential a request presents, read in one way for everybody who needs to know."""

from __future__ import annotations

import re

from fastapi import Request

from lakana_server.browser_session import read_session_cookie

_AUTH_HEADER_PATTERN = re.compile(r"^(?i:Bearer)\s+(\S+)$")
"""Matches the `Authorization` header's outer shape only.

Case-insensitive on the `Bearer` scheme via the inline `(?i:...)` group — a
bare `re.IGNORECASE` flag would also loosen the captured token itself,
which stays case-sensitive since it is not a registered scheme token.
Which credential kind the captured token actually is (PAT, task token or CI
token) is `parse_token`'s job, not this pattern's.
"""


def bearer_token(authorization: str | None) -> str | None:
    """Read the token of an `Authorization` header.

    Parameters
    ----------
    authorization
        The header's value, or `None` without one.

    Returns
    -------
    str or None
        The token; `None` without a header, or for one of another shape.
    """
    match = _AUTH_HEADER_PATTERN.match(authorization or "")
    return None if match is None else match.group(1)


def presented_credential(request: Request) -> str | None:
    """Read the one value of a request that `lakana_server.deps.get_principal` verifies.

    Parameters
    ----------
    request
        The request.

    Returns
    -------
    str or None
        The token of its (first) `Authorization` header, or with no such header its session
        cookie. `None` when it has neither or the header has another shape. Not verified.
    """
    authorization = request.headers.get("authorization")
    if authorization is None:
        return read_session_cookie(request)
    return bearer_token(authorization)
