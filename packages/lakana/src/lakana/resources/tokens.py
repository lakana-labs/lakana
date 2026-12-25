"""The `tokens` resource (PATs): `Client.tokens`."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime
from typing import Any

from lakana._http import HttpTransport, every_page, page_of, query_params
from lakana._models import IssuedToken, Page, Token
from lakana._routes import ROUTES


def _token_from_json(data: dict[str, Any]) -> Token:
    """Build a `Token` from the platform API's JSON response body.

    Parameters
    ----------
    data
        The decoded `TokenOut` JSON body.

    Returns
    -------
    Token
        The parsed token, never carrying a secret.
    """

    def moment(key: str) -> datetime | None:
        """Read a time from the body; a missing or null key is `None`.

        Parameters
        ----------
        key
            The body's key.

        Returns
        -------
        datetime or None
            The time, if the server sent one.
        """
        value = data.get(key)
        return None if value is None else datetime.fromisoformat(value)

    return Token(
        key_id=data["key_id"],
        name=data["name"],
        last_used_at=moment("last_used_at"),
        owner=data.get("owner"),
        created_at=moment("created_at"),
        expires_at=moment("expires_at"),
        revoked_at=moment("revoked_at"),
        exceeds_policy=bool(data.get("exceeds_policy")),
    )


class Tokens:
    """The `tokens` (PAT) resource of the platform API, nested under a principal.

    Parameters
    ----------
    transport
        The HTTP transport to send requests through.
    """

    def __init__(self, transport: HttpTransport) -> None:
        self._transport = transport

    def issue(
        self,
        principal: str,
        name: str,
        *,
        expires_in_days: int | None = None,
        no_expiry: bool = False,
    ) -> IssuedToken:
        """Issue a PAT for a principal.

        Parameters
        ----------
        principal
            The principal the PAT authenticates as.
        name
            A human label for this PAT (e.g. `"laptop"`, `"CI"`); no control or format
            character, no line separator and no space at either end.
        expires_in_days
            How many days the token works; `None` for the instance's default (90 days, or a
            shorter maximum). Past the maximum for people or service accounts (90 days unless
            an administrator raised it, up to 365) the server refuses it.
        no_expiry
            Ask for a token that never expires: refused unless an administrator allows tokens
            without expiry on the instance. Not together with `expires_in_days`.

        Returns
        -------
        IssuedToken
            The full token value — shown here exactly once.

        Raises
        ------
        lakana.errors.NotFound
            If no principal of this name exists.
        lakana.errors.PermissionDenied
            If the call is refused: anyone may list or revoke their own tokens, and a
            non-administrator creates their own only in the web interface after the passkey
            touch (`issue` with a token raises this); administrators manage anyone's.
        lakana.errors.ValidationError
            If the expiry breaks the instance's token policy; the message names the limit.
        """
        request: dict[str, object] = {"name": name}
        if expires_in_days is not None:
            request["expires_in_days"] = expires_in_days
        if no_expiry:
            request["no_expiry"] = True
        response = self._transport.request(
            ROUTES["tokens.issue"], path_params={"name": principal}, json=request
        )
        body = response.json()
        ends = body.get("expires_at")
        return IssuedToken(
            key_id=body["key_id"],
            name=body["name"],
            token=body["token"],
            expires_at=None if ends is None else datetime.fromisoformat(ends),
        )

    def list(
        self,
        *,
        principal: str | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> Page[Token]:
        """List one page of a principal's PATs, or of every owner's. Never includes a secret.

        `iter` walks every page. With `principal`, the list has every PAT of that principal,
        revoked and expired ones too. Without it, it has the live PATs of every owner, newest
        first, and needs the ADMIN role.

        Parameters
        ----------
        principal
            Whose PATs; `None` for the live ones of every owner. A variable that is not set
            is `None` too: read it with `os.environ[...]`, not `os.environ.get(...)`.
        limit
            Most tokens returned (1 to 1,000); `None` leaves it to the server (100).
        cursor
            A previous page's `next_cursor`. Send the same `principal` with every page.

        Returns
        -------
        Page of Token
            The tokens, and the cursor of the next page (`None` on the last).

        Raises
        ------
        lakana.errors.NotFound
            If no principal has the name.
        lakana.errors.PermissionDenied
            If the call is refused: anyone may list their own tokens, but only an administrator
            lists those of another principal, or of everyone.
        lakana.errors.ValidationError
            If `principal` is empty or `cursor` is not one the server issued for this list.
        """
        params = query_params(limit=limit, cursor=cursor)
        if principal is None:
            response = self._transport.request(ROUTES["tokens.list_all"], params=params)
        else:
            response = self._transport.request(
                ROUTES["tokens.list"], path_params={"name": principal}, params=params
            )
        return page_of(response, _token_from_json)

    def iter(self, *, principal: str | None = None, page_size: int = 100) -> Iterator[Token]:
        """Yield every PAT of a principal, or every owner's live ones, fetching pages as needed.

        Parameters
        ----------
        principal
            Whose PATs; `None` for the live ones of every owner, which needs the ADMIN role.
            A variable that is not set is `None` too: read it with `os.environ[...]`, not
            `os.environ.get(...)`.
        page_size
            Tokens per request (1 to 1,000).

        Returns
        -------
        Iterator of Token
            Each token, once; raises as `list` does.
        """
        return every_page(
            lambda cursor: self.list(principal=principal, limit=page_size, cursor=cursor)
        )

    def revoke(self, principal: str, key_id: str) -> None:
        """Revoke a PAT.

        Parameters
        ----------
        principal
            The principal the PAT belongs to.
        key_id
            The PAT's key_id.

        Raises
        ------
        lakana.errors.NotFound
            If no principal or PAT of these identifiers exists.
        lakana.errors.PermissionDenied
            If the call is refused: anyone may list or revoke their own tokens, and a
            non-administrator creates their own only in the web interface after the passkey
            touch (`issue` with a token raises this); administrators manage anyone's.
        """
        self._transport.request(
            ROUTES["tokens.revoke"], path_params={"name": principal, "key_id": key_id}
        )
