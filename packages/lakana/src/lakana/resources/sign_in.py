"""The sign-in resources: links, invites, recovery links, sessions, passkeys and settings.

`Client.sign_in` issues the setup link (the server operator's bootstrap token only) and a local
sign-in link (your own token, on a server started with `lakana server start --local`), and
carries what `lakana login` asks before it has a token: whether the server signs people in
through an identity provider, and the exchanges of a sign-in confirmed in a browser. Those send
no credential, so a client built with an empty token can call them.
`Client.invites` and `Client.recovery_links` issue, list and withdraw the links an administrator
sends to people. `Client.sessions` and `Client.passkeys` list and end a person's browser
sessions and passkeys. `Client.sign_in_settings` reads and changes how long sessions last, in
minutes. Every route answers 409 while the web interface is off (`LAKANA_UI__ENABLED`).

The WebAuthn ceremonies (signing in with a passkey, adding one, a step-up touch) and using a
link happen in a browser only, so the SDK has no methods for them.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime
from typing import Any

from lakana._http import HttpTransport, every_page, page_of, query_params
from lakana._models import (
    BrowserSession,
    DeviceSignIn,
    DeviceSignInPoll,
    Invite,
    IssuedLink,
    IssuedToken,
    OidcInfo,
    OpenInvite,
    OpenRecoveryLink,
    Page,
    Passkey,
    RecoveryLink,
    SignInBounds,
    SignInProvider,
    SignInSettings,
)
from lakana._routes import ROUTES
from lakana.errors import InvalidResponse, RateLimited


def _when(value: str) -> datetime:
    """Parse a timestamp of the platform API.

    Parameters
    ----------
    value
        An ISO 8601 timestamp.

    Returns
    -------
    datetime
        The parsed value.
    """
    return datetime.fromisoformat(value)


POLL_RETRY_CAP_SECONDS = 60.0
"""The longest `Retry-After` a device poll honours."""

_ODD_INFO = (
    "The server at this address did not answer like a Lakana server: its sign-in information is "
    "not a JSON object with a true or false 'enabled'. Check the URL; a proxy or a portal may be "
    "in the way."
)


def _issued_link(data: dict[str, Any]) -> IssuedLink:
    """Build an `IssuedLink` from an `IssuedLinkOut` body.

    Parameters
    ----------
    data
        The decoded body.

    Returns
    -------
    IssuedLink
        The link.
    """
    return IssuedLink(url=data["url"], expires_at=_when(data["expires_at"]))


class SignIn:
    """Sign-in links a program asks for: `Client.sign_in`.

    Parameters
    ----------
    transport
        The HTTP transport to send requests through.
    """

    def __init__(self, transport: HttpTransport) -> None:
        self._transport = transport

    def setup_link(self) -> IssuedLink:
        """Issue the setup link that signs the first administrator in to the web interface.

        Only the server operator's bootstrap token may ask, and only while the first
        administrator has no passkey. The link works once, for 10 minutes; earlier open setup
        links are withdrawn.

        Returns
        -------
        IssuedLink
            The link, shown only here.

        Raises
        ------
        lakana.errors.PermissionDenied
            If the token is not the operator's bootstrap token.
        lakana.errors.Conflict
            If the first administrator has a passkey already (use a recovery link), or the
            interface is off.
        """
        return _issued_link(self._transport.request(ROUTES["sign_in.setup_link"]).json())

    def local_link(self) -> IssuedLink:
        """Issue a sign-in link for yourself, with your own personal access token.

        Only on a server with local sign-in on (`lakana server start --local` sets it). The
        link works once, for 60 seconds, and signs in without a passkey touch.

        Returns
        -------
        IssuedLink
            The link, shown only here.

        Raises
        ------
        lakana.errors.NotFound
            If local sign-in is off on the server.
        lakana.errors.PermissionDenied
            If the credential is not a person's own personal access token.
        """
        return _issued_link(self._transport.request(ROUTES["sign_in.local_link"]).json())

    def oidc_info(self) -> OidcInfo:
        """Say whether the server signs people in through an identity provider.

        Sends no credential.

        Returns
        -------
        OidcInfo
            Whether it is on, and the provider's name.

        Raises
        ------
        lakana.errors.NotFound
            From a server older than sign-in through a provider.
        lakana.errors.Conflict
            If the server's web interface is off.
        lakana.errors.InvalidResponse
            If the answer is not a JSON object with a boolean `enabled` (a proxy's or a portal's
            page, say).
        """
        response = self._transport.request(ROUTES["sign_in.oidc_info"], authenticated=False)
        try:
            data = response.json()
        except ValueError:
            data = None
        if not isinstance(data, dict) or not isinstance(data.get("enabled"), bool):
            raise InvalidResponse(_ODD_INFO)
        shown = data.get("display_name")
        return OidcInfo(
            enabled=data["enabled"], display_name=shown if isinstance(shown, str) else None
        )

    def exchange_code(self, code: str, code_verifier: str) -> IssuedToken:
        """Exchange the one-time code of a sign-in confirmed in a browser for a new token.

        Sends no credential: the code and the PKCE verifier it was confirmed for are the proof.
        The code works once, for 2 minutes; a wrong verifier uses it up too.

        Parameters
        ----------
        code
            The code the browser brought back to the command line.
        code_verifier
            The PKCE verifier whose S256 challenge the browser confirmed.

        Returns
        -------
        IssuedToken
            The confirming person's new token, named ``lakana login on <host>``, for 90 days.

        Raises
        ------
        lakana.errors.LakanaError
            With status 400 for an unknown, used, expired or wrong code or verifier; the
            message says to sign in again.
        """
        data = self._transport.request(
            ROUTES["sign_in.exchange_code"],
            json={"code": code, "code_verifier": code_verifier},
            authenticated=False,
        ).json()
        return IssuedToken(key_id=data["key_id"], name=data["name"], token=data["token"])

    def start_device(self, host: str) -> DeviceSignIn:
        """Start a sign-in of the command line to confirm in a browser elsewhere.

        Sends no credential. Show `DeviceSignIn.user_code` and `DeviceSignIn.verification_url`
        to the person, then call `poll_device` every `DeviceSignIn.interval` seconds.

        Parameters
        ----------
        host
            This computer's name, for the confirmation and the token's name.

        Returns
        -------
        DeviceSignIn
            The codes, the page and the interval.
        """
        data = self._transport.request(
            ROUTES["sign_in.start_device"], json={"host": host}, authenticated=False
        ).json()
        return DeviceSignIn(
            device_code=data["device_code"],
            user_code=data["user_code"],
            verification_url=data["verification_url"],
            expires_in=data["expires_in"],
            interval=data["interval"],
        )

    def poll_device(self, device_code: str) -> DeviceSignInPoll:
        """Ask whether a device sign-in was confirmed; an approved one answers its token once.

        Sends no credential.

        Parameters
        ----------
        device_code
            `DeviceSignIn.device_code`.

        Returns
        -------
        DeviceSignInPoll
            The state, with the token once approved; ``slow_down`` for any 429: asked too soon,
            or past the server's rate.

        Raises
        ------
        lakana.errors.LakanaError
            `lakana.errors.BadRequest` for a device code the server does not know.
        lakana.errors.RateLimited
            If the server is too busy to answer (status 503); a 429 is ``slow_down`` instead.
        """
        try:
            data = self._transport.request(
                ROUTES["sign_in.poll_device"],
                json={"device_code": device_code},
                authenticated=False,
            ).json()
        except RateLimited as exc:
            if exc.status != 429:
                raise
            wait = exc.retry_after
            return DeviceSignInPoll(
                state="slow_down",
                retry_after=None if wait is None else min(wait, POLL_RETRY_CAP_SECONDS),
            )
        token = data["token"]
        return DeviceSignInPoll(
            state=data["state"],
            token=None
            if token is None
            else IssuedToken(key_id=token["key_id"], name=token["name"], token=token["token"]),
        )


def _open_invite_from_json(data: dict[str, Any]) -> OpenInvite:
    """Build an `OpenInvite` from one entry of the list.

    Parameters
    ----------
    data
        The entry.

    Returns
    -------
    OpenInvite
        The entry.
    """
    return OpenInvite(
        id=data["id"],
        name=data["name"],
        display_name=data["display_name"],
        created_at=_when(data["created_at"]),
        expires_at=_when(data["expires_at"]),
    )


class Invites:
    """Invites of new people: `Client.invites`. Needs the ADMIN role.

    Parameters
    ----------
    transport
        The HTTP transport to send requests through.
    """

    def __init__(self, transport: HttpTransport) -> None:
        self._transport = transport

    def create(self, name: str, *, display_name: str | None = None) -> Invite:
        """Invite a new person by a link that creates their account when used.

        Parameters
        ----------
        name
            The new person's principal name; refused when any principal or open invite has it
            in any letter case.
        display_name
            The person's name as the interface shows it; optional.

        Returns
        -------
        Invite
            The invite and its link, shown only here: it works once, for 7 days, and creates
            an account with no rights. Confirm who signed up before granting roles.

        Raises
        ------
        lakana.errors.Conflict
            If the name is taken in any letter case.
        """
        body: dict[str, str] = {"name": name}
        if display_name is not None:
            body["display_name"] = display_name
        data = self._transport.request(ROUTES["invites.create"], json=body).json()
        return Invite(
            id=data["id"],
            name=data["name"],
            display_name=data["display_name"],
            url=data["url"],
            expires_at=_when(data["expires_at"]),
        )

    def list(self, *, limit: int | None = None, cursor: str | None = None) -> Page[OpenInvite]:
        """List one page of the open invites, oldest first, without their links.

        `iter` walks every page. An open invite is neither used, withdrawn nor expired.

        Parameters
        ----------
        limit
            Most invites returned (1 to 1,000); `None` leaves it to the server (100).
        cursor
            A previous page's `next_cursor`.

        Returns
        -------
        Page of OpenInvite
            The invites, and the cursor of the next page (`None` on the last).
        """
        response = self._transport.request(
            ROUTES["invites.list"], params=query_params(limit=limit, cursor=cursor)
        )
        return page_of(response, _open_invite_from_json)

    def iter(self, *, page_size: int = 100) -> Iterator[OpenInvite]:
        """Yield every open invite, fetching pages as needed.

        Parameters
        ----------
        page_size
            Invites per request (1 to 1,000).

        Returns
        -------
        Iterator of OpenInvite
            Each open invite, once; raises as `list` does.
        """
        return every_page(lambda cursor: self.list(limit=page_size, cursor=cursor))

    def withdraw(self, invite_id: str) -> None:
        """Withdraw an open invite: its link stops working and its name is free again.

        Parameters
        ----------
        invite_id
            The invite's id, from `create` or `list`.

        Raises
        ------
        lakana.errors.NotFound
            If no invite has this id.
        lakana.errors.Conflict
            If it was used or withdrawn already.
        """
        self._transport.request(ROUTES["invites.withdraw"], path_params={"invite_id": invite_id})


def _open_link_from_json(data: dict[str, Any]) -> OpenRecoveryLink:
    """Build an `OpenRecoveryLink` from one entry of the list.

    Parameters
    ----------
    data
        The entry.

    Returns
    -------
    OpenRecoveryLink
        The entry.
    """
    return OpenRecoveryLink(
        id=data["id"],
        name=data["name"],
        created_at=_when(data["created_at"]),
        expires_at=_when(data["expires_at"]),
    )


class RecoveryLinks:
    """Recovery links for people who lost their passkeys: `Client.recovery_links`.

    Parameters
    ----------
    transport
        The HTTP transport to send requests through.
    """

    def __init__(self, transport: HttpTransport) -> None:
        self._transport = transport

    def create(self, principal: str) -> RecoveryLink:
        """Issue a recovery link for a person who lost their passkeys.

        Using it removes their passkeys, ends their sessions and tells them and every
        administrator. Needs the ADMIN role. Recovering anyone who holds or has ever held the
        ADMIN role, directly or through a group, needs the server operator's bootstrap token
        (the profile `lakana bundle init` or `lakana server start --local` saved). A new link
        withdraws the person's previous open one.

        Parameters
        ----------
        principal
            The person's principal name.

        Returns
        -------
        RecoveryLink
            The link, shown only here: it works once, for 1 hour.

        Raises
        ------
        lakana.errors.PermissionDenied
            For an administrator, unless the token is the operator's bootstrap token.
        lakana.errors.Conflict
            For yourself, a service account or a deactivated account.
        """
        data = self._transport.request(
            ROUTES["recovery_links.create"], path_params={"name": principal}
        ).json()
        return RecoveryLink(
            id=data["id"],
            name=data["name"],
            url=data["url"],
            expires_at=_when(data["expires_at"]),
        )

    def list(
        self, *, limit: int | None = None, cursor: str | None = None
    ) -> Page[OpenRecoveryLink]:
        """List one page of the open recovery links, oldest first, without the links themselves.

        `iter` walks every page. An open link is neither used, withdrawn nor expired.

        Parameters
        ----------
        limit
            Most links returned (1 to 1,000); `None` leaves it to the server (100).
        cursor
            A previous page's `next_cursor`.

        Returns
        -------
        Page of OpenRecoveryLink
            The links, and the cursor of the next page (`None` on the last).
        """
        response = self._transport.request(
            ROUTES["recovery_links.list"], params=query_params(limit=limit, cursor=cursor)
        )
        return page_of(response, _open_link_from_json)

    def iter(self, *, page_size: int = 100) -> Iterator[OpenRecoveryLink]:
        """Yield every open recovery link, fetching pages as needed.

        Parameters
        ----------
        page_size
            Links per request (1 to 1,000).

        Returns
        -------
        Iterator of OpenRecoveryLink
            Each open recovery link, once; raises as `list` does.
        """
        return every_page(lambda cursor: self.list(limit=page_size, cursor=cursor))

    def withdraw(self, link_id: str) -> None:
        """Withdraw an open recovery link; it stops working at once.

        Parameters
        ----------
        link_id
            The link's id, from `create` or `list`.

        Raises
        ------
        lakana.errors.NotFound
            If no recovery link has this id.
        lakana.errors.Conflict
            If it was used or withdrawn already.
        """
        self._transport.request(ROUTES["recovery_links.withdraw"], path_params={"link_id": link_id})


def _session_from_json(data: dict[str, Any]) -> BrowserSession:
    """Build a `BrowserSession` from one entry of the list.

    Parameters
    ----------
    data
        The entry.

    Returns
    -------
    BrowserSession
        The entry.
    """
    return BrowserSession(
        id=data["id"],
        via=data["via"],
        created_at=_when(data["created_at"]),
        last_seen_at=_when(data["last_seen_at"]),
        absolute_expires_at=_when(data["absolute_expires_at"]),
        user_agent=data["user_agent"],
        browser=data.get("browser", data["user_agent"]),
        peer=data["peer"],
        current=data["current"],
    )


class Sessions:
    """A person's browser sessions: `Client.sessions`.

    Parameters
    ----------
    transport
        The HTTP transport to send requests through.
    """

    def __init__(self, transport: HttpTransport) -> None:
        self._transport = transport

    def list(
        self, principal: str, *, limit: int | None = None, cursor: str | None = None
    ) -> Page[BrowserSession]:
        """List one page of a person's open browser sessions, oldest first.

        `iter` walks every page. Your own, or anyone's with the ADMIN role.

        Parameters
        ----------
        principal
            The person's principal name.
        limit
            Most sessions returned (1 to 1,000); `None` leaves it to the server (100).
        cursor
            A previous page's `next_cursor`.

        Returns
        -------
        Page of BrowserSession
            The sessions, and the cursor of the next page (`None` on the last).

        Raises
        ------
        lakana.errors.PermissionDenied
            For another person's sessions without the ADMIN role.
        """
        response = self._transport.request(
            ROUTES["sessions.list"],
            path_params={"name": principal},
            params=query_params(limit=limit, cursor=cursor),
        )
        return page_of(response, _session_from_json)

    def iter(self, principal: str, *, page_size: int = 100) -> Iterator[BrowserSession]:
        """Yield every open browser session of a person, fetching pages as needed.

        Parameters
        ----------
        principal
            The person's principal name.
        page_size
            Sessions per request (1 to 1,000).

        Returns
        -------
        Iterator of BrowserSession
            Each open browser session of a person, once; raises as `list` does.
        """
        return every_page(lambda cursor: self.list(principal, limit=page_size, cursor=cursor))

    def end_all(self, principal: str) -> None:
        """End every browser session of a person; each is recorded in the audit log.

        Your own (sign out everywhere), or anyone's with the ADMIN role.

        Parameters
        ----------
        principal
            The person's principal name.

        Raises
        ------
        lakana.errors.PermissionDenied
            For another person's sessions without the ADMIN role.
        """
        self._transport.request(ROUTES["sessions.end_all"], path_params={"name": principal})


def _passkey_from_json(data: dict[str, Any]) -> Passkey:
    """Build a `Passkey` from one entry of the list.

    Parameters
    ----------
    data
        The entry.

    Returns
    -------
    Passkey
        The entry.
    """
    return Passkey(
        id=data["id"],
        name=data["name"],
        created_at=_when(data["created_at"]),
        last_used_at=None if data["last_used_at"] is None else _when(data["last_used_at"]),
        backup_eligible=data["backup_eligible"],
        disabled_reason=data["disabled_reason"],
        usable_here=data["usable_here"],
    )


class Passkeys:
    """A person's passkeys: `Client.passkeys`. Adding one happens in the web interface.

    Parameters
    ----------
    transport
        The HTTP transport of the client.
    """

    def __init__(self, transport: HttpTransport) -> None:
        self._transport = transport

    def list(
        self, principal: str, *, limit: int | None = None, cursor: str | None = None
    ) -> Page[Passkey]:
        """List one page of a person's passkeys, oldest first, disabled ones included.

        Yours, or anyone's with the ADMIN role. `iter` walks every page.

        Parameters
        ----------
        principal
            The name of the principal whose passkeys they are.
        limit
            Most passkeys returned (1 to 1,000); `None` leaves it to the server (100).
        cursor
            A previous page's `next_cursor`.

        Returns
        -------
        Page of Passkey
            The passkeys, and the cursor of the next page (`None` on the last).

        Raises
        ------
        lakana.errors.PermissionDenied
            For another person's passkeys without the ADMIN role.
        """
        response = self._transport.request(
            ROUTES["passkeys.list"],
            path_params={"name": principal},
            params=query_params(limit=limit, cursor=cursor),
        )
        return page_of(response, _passkey_from_json)

    def iter(self, principal: str, *, page_size: int = 100) -> Iterator[Passkey]:
        """Yield every passkey of a person, fetching pages as needed.

        Parameters
        ----------
        principal
            The person's principal name.
        page_size
            Passkeys per request (1 to 1,000).

        Returns
        -------
        Iterator of Passkey
            Each passkey of a person, once; raises as `list` does.
        """
        return every_page(lambda cursor: self.list(principal, limit=page_size, cursor=cursor))

    def remove(self, principal: str, passkey_id: str) -> None:
        """Remove a passkey.

        Your own, or anyone's with the ADMIN role; removing another person's also ends their
        browser sessions. Your own last working passkey cannot be removed.

        Parameters
        ----------
        principal
            The person's principal name.
        passkey_id
            The passkey's id, from `list`.

        Raises
        ------
        lakana.errors.Conflict
            If it is your own last working passkey (add another first).
        """
        self._transport.request(
            ROUTES["passkeys.remove"], path_params={"name": principal, "passkey_id": passkey_id}
        )


def _settings(data: dict[str, Any]) -> SignInSettings:
    """Build `SignInSettings` from a `SignInSettingsOut` body.

    Parameters
    ----------
    data
        The decoded body.

    Returns
    -------
    SignInSettings
        The settings.
    """
    bounds = data["bounds"]
    provider = data.get("provider")
    return SignInSettings(
        idle_timeout_minutes=data["idle_timeout_minutes"],
        absolute_lifetime_minutes=data["absolute_lifetime_minutes"],
        bounds=SignInBounds(
            idle_timeout_minutes_min=bounds["idle_timeout_minutes_min"],
            idle_timeout_minutes_max=bounds["idle_timeout_minutes_max"],
            absolute_lifetime_minutes_min=bounds["absolute_lifetime_minutes_min"],
            absolute_lifetime_minutes_max=bounds["absolute_lifetime_minutes_max"],
            token_provider_window_days_min=bounds.get("token_provider_window_days_min", 1),
            token_provider_window_days_max=bounds.get("token_provider_window_days_max", 365),
            token_max_days_min=bounds.get("token_max_days_min", 1),
            token_max_days_max=bounds.get("token_max_days_max", 365),
        ),
        token_provider_window_days=data.get("token_provider_window_days", 30),
        default_token_days=data.get("default_token_days", 90),
        person_token_max_days=data.get("person_token_max_days", 90),
        service_account_token_max_days=data.get("service_account_token_max_days", 90),
        allow_no_expiry=bool(data.get("allow_no_expiry")),
        provider=None
        if provider is None
        else SignInProvider(
            display_name=provider["display_name"],
            issuer=provider["issuer"],
            linked_people=provider["linked_people"],
            unlinked_admins=provider["unlinked_admins"],
        ),
    )


class SignInSettingsResource:
    """How long browser sessions last: `Client.sign_in_settings`.

    Parameters
    ----------
    transport
        The HTTP transport to send requests through.
    """

    def __init__(self, transport: HttpTransport) -> None:
        self._transport = transport

    def get(self) -> SignInSettings:
        """Read the session lengths, in minutes, with the bounds they may be set between.

        Returns
        -------
        SignInSettings
            The lengths in force for new sessions.
        """
        return _settings(self._transport.request(ROUTES["sign_in_settings.get"]).json())

    def update(
        self,
        *,
        idle_timeout_minutes: int | None = None,
        absolute_lifetime_minutes: int | None = None,
        token_provider_window_days: int | None = None,
        person_token_max_days: int | None = None,
        service_account_token_max_days: int | None = None,
        allow_no_expiry: bool | None = None,
    ) -> SignInSettings:
        """Change how long new browser sessions last, the token window or the token policy.

        Open sessions keep their lengths; a new token window applies to the next request with a
        token; a new token policy to tokens issued afterwards (issued ones keep their expiry).
        Needs the ADMIN role. Recorded in the audit log.

        Parameters
        ----------
        idle_timeout_minutes
            The idle timeout, 15 to 1440 minutes (24 hours); `None` keeps it.
        absolute_lifetime_minutes
            The absolute lifetime, 60 to 43200 minutes (30 days), not shorter than the idle
            timeout; `None` keeps it.
        token_provider_window_days
            How long a person linked to the identity provider may use their personal tokens
            after their last sign-in there, 1 to 365 days; `None` keeps it.
        person_token_max_days
            The longest a new token of a person may work, 1 to 365 days; `None` keeps it.
        service_account_token_max_days
            The longest a new token of a service account may work, 1 to 365 days; `None`
            keeps it.
        allow_no_expiry
            Whether a new token may be issued that never expires, when asked for; `None` keeps
            it. A longer maximum, or `True` here, widens the policy: the server accepts that only
            from the web interface after a passkey touch, so with a token it raises
            `lakana.errors.PermissionDenied`.

        Returns
        -------
        SignInSettings
            The lengths now in force for new sessions.

        Raises
        ------
        lakana.errors.ValidationError
            If a value is outside its bounds; the message names the bound.
        """
        body: dict[str, int | bool] = {}
        if idle_timeout_minutes is not None:
            body["idle_timeout_minutes"] = idle_timeout_minutes
        if absolute_lifetime_minutes is not None:
            body["absolute_lifetime_minutes"] = absolute_lifetime_minutes
        if token_provider_window_days is not None:
            body["token_provider_window_days"] = token_provider_window_days
        if person_token_max_days is not None:
            body["person_token_max_days"] = person_token_max_days
        if service_account_token_max_days is not None:
            body["service_account_token_max_days"] = service_account_token_max_days
        if allow_no_expiry is not None:
            body["allow_no_expiry"] = allow_no_expiry
        return _settings(
            self._transport.request(ROUTES["sign_in_settings.update"], json=body).json()
        )
