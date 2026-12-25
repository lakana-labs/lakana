"""Unit tests for the SDK's sign-in resources.

Covers `client.sign_in` (setup and local links), `client.invites`, `client.recovery_links`,
`client.sessions`, `client.passkeys` and `client.sign_in_settings`: the request each method
sends and the model it parses.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from typing import cast

import httpx
import pytest

from lakana._config import ResolvedConfig
from lakana._http import HttpTransport
from lakana._models import (
    BrowserSession,
    DeviceSignIn,
    DeviceSignInPoll,
    IssuedLink,
    IssuedToken,
    OidcInfo,
    OpenInvite,
    OpenRecoveryLink,
    Passkey,
    SignInBounds,
    SignInProvider,
    SignInSettings,
)
from lakana.client import Client
from lakana.errors import InvalidResponse, LakanaError
from lakana.resources.sign_in import (
    Invites,
    Passkeys,
    RecoveryLinks,
    Sessions,
    SignIn,
    SignInSettingsResource,
)

_CONFIG = ResolvedConfig(url="http://api.example", token="lakana_pat_abc_supersecret")
_ID = "0b6f7e9e-3c39-4d55-9d3a-2a7c1d5e4f10"
_WHEN = "2026-11-08T10:00:00Z"
_AT = datetime(2026, 11, 8, 10, 0, tzinfo=UTC)
_LINK = "http://localhost:8765/sign-in/abc#s=topsecret"


def _transport(handler: Callable[[httpx.Request], httpx.Response]) -> HttpTransport:
    """Build an `HttpTransport` over `httpx.MockTransport(handler)`.

    Parameters
    ----------
    handler
        The mock transport's request handler.

    Returns
    -------
    HttpTransport
        The transport.
    """
    client = httpx.Client(transport=httpx.MockTransport(handler), base_url=_CONFIG.url)
    return HttpTransport(_CONFIG, http_client=client)


def _recording(
    seen: list[httpx.Request], status: int, body: object = None
) -> Callable[[httpx.Request], httpx.Response]:
    """Build a handler that records each request and answers with one response.

    Parameters
    ----------
    seen
        Where the requests are appended.
    status
        The response status.
    body
        The JSON body, or None for none.

    Returns
    -------
    Callable
        The handler.
    """

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if body is None:
            return httpx.Response(status)
        return httpx.Response(
            status, json={"items": body, "next_cursor": None} if isinstance(body, list) else body
        )

    return handler


def _sent(request: httpx.Request) -> object:
    """Decode a request's JSON body.

    Parameters
    ----------
    request
        The request.

    Returns
    -------
    object
        The body, or None when it has none.
    """
    raw = request.read()
    return json.loads(raw) if raw else None


@pytest.mark.parametrize(
    ("method_name", "path"),
    [("setup_link", "/api/v1/sign-in/setup-link"), ("local_link", "/api/v1/sign-in/local-link")],
)
def test_sign_in_links_post_without_a_body_and_hide_the_url_in_repr(
    method_name: str, path: str
) -> None:
    """Both links are a bare POST; the link never appears in the model's repr."""
    seen: list[httpx.Request] = []
    sign_in = SignIn(_transport(_recording(seen, 200, {"url": _LINK, "expires_at": _WHEN})))

    issued = getattr(sign_in, method_name)()

    assert (seen[0].method, seen[0].url.path, _sent(seen[0])) == ("POST", path, None)
    assert issued == IssuedLink(url=_LINK, expires_at=_AT)
    assert "topsecret" not in repr(issued)


def test_invites_create_sends_the_name_and_display_name_and_parses_the_link() -> None:
    """`invites.create` POSTs `{name, display_name}`; the link is kept out of repr."""
    seen: list[httpx.Request] = []
    answer = {
        "id": _ID,
        "name": "alice",
        "display_name": "Alice A.",
        "url": _LINK,
        "expires_at": _WHEN,
    }
    invite = Invites(_transport(_recording(seen, 201, answer))).create(
        "alice", display_name="Alice A."
    )

    assert (seen[0].method, seen[0].url.path) == ("POST", "/api/v1/invites")
    assert _sent(seen[0]) == {"name": "alice", "display_name": "Alice A."}
    assert (invite.id, invite.name, invite.display_name, invite.url) == (
        _ID,
        "alice",
        "Alice A.",
        _LINK,
    )
    assert invite.expires_at == _AT
    assert "topsecret" not in repr(invite)


def test_invites_create_without_a_display_name_sends_only_the_name() -> None:
    """No `display_name` key when none is given."""
    seen: list[httpx.Request] = []
    answer = {"id": _ID, "name": "bob", "display_name": None, "url": _LINK, "expires_at": _WHEN}
    Invites(_transport(_recording(seen, 201, answer))).create("bob")
    assert _sent(seen[0]) == {"name": "bob"}


def test_invites_list_and_withdraw() -> None:
    """`list` GETs the open invites; `withdraw` DELETEs one by id."""
    seen: list[httpx.Request] = []
    row = {
        "id": _ID,
        "name": "alice",
        "display_name": None,
        "created_at": _WHEN,
        "expires_at": _WHEN,
    }
    invites = Invites(_transport(_recording(seen, 200, [row])))
    assert invites.list().items == [
        OpenInvite(id=_ID, name="alice", display_name=None, created_at=_AT, expires_at=_AT)
    ]
    Invites(_transport(_recording(seen, 204))).withdraw(_ID)
    assert [(r.method, r.url.path) for r in seen] == [
        ("GET", "/api/v1/invites"),
        ("DELETE", f"/api/v1/invites/{_ID}"),
    ]


def test_recovery_links_create_list_and_withdraw() -> None:
    """Issue for a principal, list without links, withdraw by id."""
    seen: list[httpx.Request] = []
    issued = RecoveryLinks(
        _transport(
            _recording(seen, 201, {"id": _ID, "name": "bob", "url": _LINK, "expires_at": _WHEN})
        )
    ).create("bob")
    listed = RecoveryLinks(
        _transport(
            _recording(
                seen,
                200,
                [{"id": _ID, "name": "bob", "created_at": _WHEN, "expires_at": _WHEN}],
            )
        )
    ).list()
    RecoveryLinks(_transport(_recording(seen, 204))).withdraw(_ID)

    assert [(r.method, r.url.path) for r in seen] == [
        ("POST", "/api/v1/principals/bob/recovery-link"),
        ("GET", "/api/v1/recovery-links"),
        ("DELETE", f"/api/v1/recovery-links/{_ID}"),
    ]
    assert (issued.id, issued.name, issued.url, issued.expires_at) == (_ID, "bob", _LINK, _AT)
    assert "topsecret" not in repr(issued)
    assert listed.items == [OpenRecoveryLink(id=_ID, name="bob", created_at=_AT, expires_at=_AT)]


def test_sessions_list_and_end_all() -> None:
    """A person's sessions are listed and ended under the principal."""
    seen: list[httpx.Request] = []
    row = {
        "id": _ID,
        "via": "passkey",
        "created_at": _WHEN,
        "last_seen_at": _WHEN,
        "absolute_expires_at": _WHEN,
        "user_agent": "Mozilla/5.0 (X11; Linux x86_64; rv:158.0) Firefox/158.0",
        "browser": "Firefox 158 on Linux",
        "peer": "127.0.0.1",
        "current": False,
    }
    listed = Sessions(_transport(_recording(seen, 200, [row]))).list("bob")
    Sessions(_transport(_recording(seen, 204))).end_all("bob")

    assert [(r.method, r.url.path) for r in seen] == [
        ("GET", "/api/v1/principals/bob/sessions"),
        ("DELETE", "/api/v1/principals/bob/sessions"),
    ]
    assert listed.items == [
        BrowserSession(
            id=_ID,
            via="passkey",
            created_at=_AT,
            last_seen_at=_AT,
            absolute_expires_at=_AT,
            user_agent="Mozilla/5.0 (X11; Linux x86_64; rv:158.0) Firefox/158.0",
            browser="Firefox 158 on Linux",
            peer="127.0.0.1",
            current=False,
        )
    ]


def test_sessions_from_a_server_without_browser_names_show_the_user_agent() -> None:
    """A server before `browser` existed: the raw user agent stands in for it."""
    seen: list[httpx.Request] = []
    row = {
        "id": _ID,
        "via": "passkey",
        "created_at": _WHEN,
        "last_seen_at": _WHEN,
        "absolute_expires_at": _WHEN,
        "user_agent": "curl/8.5.0",
        "peer": "127.0.0.1",
        "current": False,
    }
    (listed,) = Sessions(_transport(_recording(seen, 200, [row]))).list("bob")

    assert listed.browser == "curl/8.5.0"


def test_passkeys_list_and_remove() -> None:
    """A person's passkeys are listed and removed one by one."""
    seen: list[httpx.Request] = []
    row = {
        "id": _ID,
        "name": "Laptop",
        "created_at": _WHEN,
        "last_used_at": None,
        "backup_eligible": True,
        "disabled_reason": None,
        "usable_here": True,
    }
    listed = Passkeys(_transport(_recording(seen, 200, [row]))).list("bob")
    Passkeys(_transport(_recording(seen, 204))).remove("bob", _ID)

    assert [(r.method, r.url.path) for r in seen] == [
        ("GET", "/api/v1/principals/bob/passkeys"),
        ("DELETE", f"/api/v1/principals/bob/passkeys/{_ID}"),
    ]
    assert listed.items == [
        Passkey(
            id=_ID,
            name="Laptop",
            created_at=_AT,
            last_used_at=None,
            backup_eligible=True,
            disabled_reason=None,
            usable_here=True,
        )
    ]


_SETTINGS = {
    "idle_timeout_minutes": 720,
    "absolute_lifetime_minutes": 10080,
    "bounds": {
        "idle_timeout_minutes_min": 15,
        "idle_timeout_minutes_max": 1440,
        "absolute_lifetime_minutes_min": 60,
        "absolute_lifetime_minutes_max": 43200,
    },
}
_PARSED = SignInSettings(
    idle_timeout_minutes=720,
    absolute_lifetime_minutes=10080,
    bounds=SignInBounds(
        idle_timeout_minutes_min=15,
        idle_timeout_minutes_max=1440,
        absolute_lifetime_minutes_min=60,
        absolute_lifetime_minutes_max=43200,
    ),
)


def test_sign_in_settings_get_and_update_in_minutes() -> None:
    """`get` reads the lengths; `update` PATCHes only the fields given, in minutes."""
    seen: list[httpx.Request] = []
    resource = SignInSettingsResource(_transport(_recording(seen, 200, _SETTINGS)))

    assert resource.get() == _PARSED
    assert resource.update(idle_timeout_minutes=60) == _PARSED
    resource.update(absolute_lifetime_minutes=120)

    assert [(r.method, r.url.path) for r in seen] == [
        ("GET", "/api/v1/settings/sign-in"),
        ("PATCH", "/api/v1/settings/sign-in"),
        ("PATCH", "/api/v1/settings/sign-in"),
    ]
    assert _sent(seen[1]) == {"idle_timeout_minutes": 60}
    assert _sent(seen[2]) == {"absolute_lifetime_minutes": 120}


def test_the_client_exposes_every_sign_in_resource() -> None:
    """The six resources hang off `Client` under the names the docs use."""
    with Client(url="http://x", token="lakana_pat_k_s") as client:
        assert isinstance(client.sign_in, SignIn)
        assert isinstance(client.invites, Invites)
        assert isinstance(client.recovery_links, RecoveryLinks)
        assert isinstance(client.sessions, Sessions)
        assert isinstance(client.passkeys, Passkeys)
        assert isinstance(client.sign_in_settings, SignInSettingsResource)


def test_sign_in_settings_carry_the_token_window_and_the_provider() -> None:
    """`update` sends the token window; the answer parses it and an administrator's provider."""
    seen: list[httpx.Request] = []
    answer = {
        **_SETTINGS,
        "bounds": {
            **cast(dict[str, int], _SETTINGS["bounds"]),
            "token_provider_window_days_min": 1,
            "token_provider_window_days_max": 365,
        },
        "token_provider_window_days": 7,
        "provider": {
            "display_name": "Keycloak",
            "issuer": "https://idp.example.com",
            "linked_people": 3,
            "unlinked_admins": 1,
        },
    }
    resource = SignInSettingsResource(_transport(_recording(seen, 200, answer)))

    settings = resource.update(token_provider_window_days=7)

    assert _sent(seen[0]) == {"token_provider_window_days": 7}
    assert settings.token_provider_window_days == 7
    assert settings.bounds.token_provider_window_days_max == 365
    assert settings.provider == SignInProvider(
        display_name="Keycloak",
        issuer="https://idp.example.com",
        linked_people=3,
        unlinked_admins=1,
    )
    # An older server answers neither: the defaults stand in.
    assert _PARSED.token_provider_window_days == 30 and _PARSED.provider is None


# -- what `lakana login` asks before it has a token (#32, PR 3) ---------------------------------


def test_oidc_info_sends_no_credential() -> None:
    seen: list[httpx.Request] = []
    info = SignIn(
        _transport(_recording(seen, 200, {"enabled": True, "display_name": "Keycloak"}))
    ).oidc_info()

    assert info == OidcInfo(enabled=True, display_name="Keycloak")
    assert (seen[0].method, seen[0].url.path) == ("GET", "/api/v1/sign-in/oidc")
    assert "authorization" not in seen[0].headers


def test_exchange_code_sends_the_code_and_verifier_without_a_credential() -> None:
    seen: list[httpx.Request] = []
    body = {"key_id": "k", "name": "lakana login on box", "token": "lakana_pat_k_s"}
    issued = SignIn(_transport(_recording(seen, 200, body))).exchange_code("c", "v" * 43)

    assert issued == IssuedToken(key_id="k", name="lakana login on box", token="lakana_pat_k_s")
    assert seen[0].url.path == "/api/v1/auth/cli/token"
    assert json.loads(seen[0].content) == {"code": "c", "code_verifier": "v" * 43}
    assert "authorization" not in seen[0].headers


def test_start_device_hides_the_device_code() -> None:
    seen: list[httpx.Request] = []
    body = {
        "device_code": "dev1ce",
        "user_code": "BCDF-GHJK",
        "verification_url": "http://l/sign-in/device",
        "expires_in": 600,
        "interval": 5,
    }
    started = SignIn(_transport(_recording(seen, 200, body))).start_device("box")

    assert started == DeviceSignIn(
        device_code="dev1ce",
        user_code="BCDF-GHJK",
        verification_url="http://l/sign-in/device",
        expires_in=600,
        interval=5,
    )
    assert "dev1ce" not in repr(started)
    assert json.loads(seen[0].content) == {"host": "box"}
    assert "authorization" not in seen[0].headers


def test_poll_device_reads_each_state() -> None:
    token = {"key_id": "k", "name": "n", "token": "lakana_pat_k_s"}
    approved = SignIn(
        _transport(_recording([], 200, {"state": "approved", "token": token}))
    ).poll_device("d")
    pending = SignIn(_transport(_recording([], 200, {"state": "pending", "token": None})))

    assert approved == DeviceSignInPoll(
        state="approved", token=IssuedToken(key_id="k", name="n", token="lakana_pat_k_s")
    )
    assert "lakana_pat_k_s" not in repr(approved)
    assert pending.poll_device("d") == DeviceSignInPoll(state="pending")


def test_poll_device_too_soon_is_slow_down() -> None:
    body = {"detail": "Asked too soon", "code": "slow_down", "error": "slow_down"}

    polled = SignIn(_transport(_recording([], 429, body))).poll_device("d")

    assert polled == DeviceSignInPoll(state="slow_down")


@pytest.mark.parametrize(
    ("retry_after", "seconds"),
    [
        ("20", 20.0),
        ("99999", 60.0),
        ("inf", None),
        ("1e9", None),
        ("nan", None),
        ("-5", None),
        ("Wed, 21 Oct 2026 07:28:00 GMT", None),
    ],
)
def test_poll_device_past_the_rate_is_slow_down_with_the_wait(
    retry_after: str, seconds: float | None
) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            429,
            json={"detail": "Too many.", "code": "too_many_attempts"},
            headers={"Retry-After": retry_after},
        )

    polled = SignIn(_transport(answer)).poll_device("d")

    assert polled == DeviceSignInPoll(state="slow_down", retry_after=seconds)


def test_poll_device_raises_any_other_refusal() -> None:
    body = {"detail": "This device code is not known", "code": "cli_grant_refused"}

    with pytest.raises(LakanaError, match="not known") as raised:
        SignIn(_transport(_recording([], 400, body))).poll_device("d")
    assert raised.value.status == 400


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(200, text="<html>Sign in to the guest network</html>"),
        httpx.Response(200, json={"items": [True], "next_cursor": None}),
        httpx.Response(200, json={"display_name": "Keycloak"}),
        httpx.Response(200, json={"enabled": "yes", "display_name": None}),
    ],
)
def test_oidc_info_refuses_an_answer_of_another_shape(answer: httpx.Response) -> None:
    with pytest.raises(InvalidResponse, match="did not answer like a Lakana server"):
        SignIn(_transport(lambda request: answer)).oidc_info()


def test_oidc_info_reads_a_missing_name_as_none() -> None:
    info = SignIn(_transport(_recording([], 200, {"enabled": False}))).oidc_info()

    assert info == OidcInfo(enabled=False, display_name=None)


def test_sign_in_settings_read_and_change_the_token_policy() -> None:
    """The policy's fields are read with defaults, and only the ones given are sent (#517)."""
    seen: list[httpx.Request] = []
    body = {
        **_SETTINGS,
        "person_token_max_days": 30,
        "service_account_token_max_days": 365,
        "allow_no_expiry": True,
        "default_token_days": 30,
    }
    resource = SignInSettingsResource(_transport(_recording(seen, 200, body)))
    read = resource.get()
    assert (
        read.default_token_days,
        read.person_token_max_days,
        read.service_account_token_max_days,
        read.allow_no_expiry,
    ) == (30, 30, 365, True)
    assert (read.bounds.token_max_days_min, read.bounds.token_max_days_max) == (1, 365)
    resource.update(person_token_max_days=30, allow_no_expiry=False)
    assert _sent(seen[1]) == {"person_token_max_days": 30, "allow_no_expiry": False}
    older = SignInSettingsResource(_transport(_recording(seen, 200, _SETTINGS))).get()
    assert (older.person_token_max_days, older.allow_no_expiry) == (90, False)
