"""Tests for the version check: a client the server cannot serve is refused in words."""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from lakana_server.app import create_app
from lakana_server.client_version import CLIENT_VERSION_HEADER, client_too_new, client_too_old
from lakana_server.settings import Settings
from tests.conftest import AUTH_HEADER

SERVER = "1.4.2"
"""The version the app under test says it runs."""

ROUTE = "/api/v1/whoami"
"""An ordinary platform route."""

REFUSAL = (
    "This lakana 1.5.0 needs a server running 1.5 or later, and this server runs 1.4.2. "
    "Upgrade the server, or install lakana 1.4 (`uv tool install 'lakana==1.4.*'`)."
)


@pytest.fixture
def versioned(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """Provide a client for an app that runs `SERVER`.

    Parameters
    ----------
    settings
        The suite's settings.
    monkeypatch
        Sets the server's version.

    Yields
    ------
    TestClient
        A client for the app.
    """
    monkeypatch.setattr("lakana_server.app.platform_version", lambda: SERVER)
    with TestClient(create_app(settings)) as client:
        yield client


def _sent(client: TestClient, version: str | None, path: str = ROUTE) -> tuple[int, object]:
    """Send a GET with a client version.

    Parameters
    ----------
    client
        The test client.
    version
        The header's value, or `None` to send none.
    path
        The route.

    Returns
    -------
    tuple of int and object
        The status and the JSON body.
    """
    headers = dict(AUTH_HEADER)
    if version is not None:
        headers[CLIENT_VERSION_HEADER] = version
    response = client.get(path, headers=headers)
    return response.status_code, response.json()


def test_a_newer_minor_client_is_refused_in_words(versioned: TestClient) -> None:
    assert _sent(versioned, "1.5.0") == (
        400,
        {"detail": REFUSAL, "code": "client_newer_than_server"},
    )


def test_the_refusal_is_the_same_on_every_signed_in_route(versioned: TestClient) -> None:
    assert _sent(versioned, "2.0.0", "/api/v1/environments")[0] == 400
    response = versioned.post(
        "/api/v1/principals", headers={**AUTH_HEADER, CLIENT_VERSION_HEADER: "1.5.0"}, json={}
    )
    assert response.json() == {
        "detail": REFUSAL,
        "code": "client_newer_than_server",
    }
    assert response.status_code == 400


@pytest.mark.parametrize(
    "credential",
    [{}, {"Authorization": "Bearer lakana_pat_testkey_wrongsecret"}, {"Authorization": "x"}],
)
def test_a_caller_without_a_valid_token_learns_no_version(
    versioned: TestClient, credential: dict[str, str]
) -> None:
    """Only a signed-in caller learns the server's version: the others get the 401 first."""
    answers = {"/api/v1/environments": 401, "/api/v1/info": 401, "/api/v1/no-such-route": 404}
    for path, status in answers.items():
        response = versioned.get(path, headers={**credential, CLIENT_VERSION_HEADER: "9.0.0"})
        assert response.status_code == status, (path, response.text)
        assert SERVER not in response.text
        assert "client_newer_than_server" not in response.text


def test_an_open_route_never_checks_the_client(versioned: TestClient) -> None:
    for version in (None, "9.0.0"):
        headers = {} if version is None else {CLIENT_VERSION_HEADER: version}
        response = versioned.get("/healthz", headers=headers)
        assert (response.status_code, response.json()) == (200, {"status": "ok"})


def test_a_newer_patch_passes(versioned: TestClient) -> None:
    assert _sent(versioned, "1.4.9")[0] == 200


def test_an_older_client_passes(versioned: TestClient) -> None:
    for version in ("1.4.0", "1.0.0", "0.26.0"):
        assert _sent(versioned, version)[0] == 200, version


@pytest.mark.parametrize("path", [ROUTE, "/api/v1/environments"])
def test_an_older_client_gets_a_version_message(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    """A 0.25 client reads a list as an array: it is told to upgrade before it reads one."""
    monkeypatch.setattr("lakana_server.app.platform_version", lambda: "0.26.0")
    with TestClient(create_app(settings)) as client:
        assert _sent(client, "0.25.3", path) == (
            400,
            {
                "detail": "This lakana 0.25.3 is too old for this server, which runs 0.26.0 and "
                "answers lakana 0.26 or later. Install lakana 0.26 "
                "(`uv tool install 'lakana==0.26.*'`).",
                "code": "client_older_than_server",
            },
        )
        assert _sent(client, "0.26.0", path)[0] == 200
        assert _sent(client, "0.25.3", "/api/v1/info")[0] == 200


def test_a_request_without_a_version_is_never_refused(versioned: TestClient) -> None:
    assert _sent(versioned, None)[0] == 200


def test_a_development_version_is_never_refused(versioned: TestClient) -> None:
    for version in ("1.5.0.dev3+g1a2b3c4", "1.5.0+local", "0+unknown", "", "x" * 10_000, "1.5"):
        assert _sent(versioned, version)[0] == 200, version


def test_a_pre_release_counts_as_its_minor(versioned: TestClient) -> None:
    assert _sent(versioned, "1.5.0rc1")[0] == 400
    assert _sent(versioned, "1.4.3rc1")[0] == 200


def test_info_answers_a_newer_client(versioned: TestClient) -> None:
    status, body = _sent(versioned, "9.0.0", "/api/v1/info")
    assert status == 200
    assert isinstance(body, dict)
    assert "version" in body


def test_the_iceberg_routes_never_check_the_client(versioned: TestClient) -> None:
    path = "/v1/config?warehouse=dev"
    assert _sent(versioned, "9.0.0", path) == _sent(versioned, None, path)
    assert _sent(versioned, "9.0.0", path) == (200, {"defaults": {}, "overrides": {}})


def test_a_development_server_checks_no_client(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("lakana_server.app.platform_version", lambda: "1.4.3.dev2+g1a2b3c4")
    with TestClient(create_app(settings)) as client:
        assert _sent(client, "9.0.0")[0] == 200


@pytest.mark.parametrize(
    ("client", "server", "expected"),
    [
        ("1.5.0", "1.4.2", True),
        ("2.0.0", "1.9.9", True),
        ("0.26.0", "0.25.4", True),
        ("1.4.9", "1.4.0", False),
        ("1.3.0", "1.4.0", False),
        ("0.9.0", "1.0.0", False),
        ("1.5.0.post1", "1.4.0", True),
        ("1.5.0b2", "1.4.0", True),
        ("1.5.0.dev1", "1.4.0", False),
        ("1.5.0", "1.4.0.dev1", False),
        ("1.5.0", "0+unknown", False),
        ("v1.5.0", "1.4.0", False),
        ("\u0661.\u0665.\u0660", "1.4.0", False),
        ("9" * 10_000 + ".0.0", "1.4.0", False),
    ],
)
def test_client_too_new(client: str, server: str, expected: bool) -> None:
    assert client_too_new(client, server) is expected


@pytest.mark.parametrize(
    ("client", "server", "expected"),
    [
        ("0.25.9", "0.26.0", True),
        ("0.25.9", "1.4.0", True),
        ("0.26.0", "1.4.0", False),
        ("0.25.0", "0.25.0", False),
        ("0.24.0", "0.25.0", True),
        ("0.25.0.dev1", "0.26.0", False),
        ("0.25.0", "0.26.0.dev1", False),
        ("0.25.0", "0+unknown", False),
    ],
)
def test_client_too_old(client: str, server: str, expected: bool) -> None:
    """A server released under a lower number than the oldest client still serves its own."""
    assert client_too_old(client, server) is expected
