"""Tests for `GET /api/v1/whoami` and `PATCH /api/v1/whoami`."""

import pytest
from fastapi.testclient import TestClient

from lakana_core.auth import Action
from tests.conftest import AUTH_HEADER
from tests.server_test_helpers import create_environment, session_headers, signed_in


def test_whoami_describes_a_pat_caller(client: TestClient) -> None:
    """A PAT caller gets its principal's name and type, and no task-token scope."""
    response = client.get("/api/v1/whoami", headers=AUTH_HEADER)

    assert response.status_code == 200, response.text
    assert response.json() == {
        "name": "admin",
        "type": "USER",
        "task_token": None,
        "ci_token": None,
        "language": None,
        "admin": True,
        "has_access": True,
        "may_deploy": False,
        "secret_environments": [],
        "manage_policy": True,
        "reads_environments": True,
        # Reading other people's query text is no part of ADMIN (it is granted on its own).
        "instance_actions": [a.value for a in Action if a is not Action.READ_QUERY_TEXT],
        "managed_environments": [],
        "picture": None,
        "token_window_ends_at": None,
        "expiring_tokens": [],
    }


@pytest.mark.usefixtures("served_environments")
def test_whoami_describes_a_task_token_callers_scope(client: TestClient) -> None:
    """A task-token caller also gets the token's environment and asset scope."""
    minted = client.post(
        "/api/v1/task-tokens",
        headers=AUTH_HEADER,
        json={
            "principal": "admin",
            "environment": "dev",
            "asset_scope": ["gold.sales"],
            "ttl_seconds": 300,
        },
    )
    assert minted.status_code == 201, minted.text

    response = client.get(
        "/api/v1/whoami", headers={"Authorization": f"Bearer {minted.json()['token']}"}
    )

    assert response.status_code == 200, response.text
    assert response.json() == {
        "name": "admin",
        "type": "USER",
        "task_token": {"environment": "dev", "asset_scope": ["gold.sales"]},
        "ci_token": None,
        "language": None,
        "admin": False,
        "has_access": True,
        "may_deploy": False,
        "secret_environments": [],
        "manage_policy": False,
        "reads_environments": True,
        "instance_actions": [],
        "managed_environments": [],
        "picture": None,
        "token_window_ends_at": None,
        "expiring_tokens": [],
    }


def test_whoami_requires_authentication(client: TestClient) -> None:
    """No credential is a 401, like every other platform route."""
    assert client.get("/api/v1/whoami").status_code == 401


def _task_token_header(client: TestClient) -> dict[str, str]:
    """Mint a task token for the admin and return its `Authorization` header.

    Parameters
    ----------
    client
        The test client.

    Returns
    -------
    dict
        The header.
    """
    minted = client.post(
        "/api/v1/task-tokens",
        headers=AUTH_HEADER,
        json={
            "principal": "admin",
            "environment": "dev",
            "asset_scope": ["gold.sales"],
            "ttl_seconds": 300,
        },
    )
    assert minted.status_code == 201, minted.text
    return {"Authorization": f"Bearer {minted.json()['token']}"}


def test_a_person_sets_their_language_and_whoami_shows_it(client: TestClient) -> None:
    """The tag is stored canonically, shown by whoami and removed by null."""
    response = client.patch("/api/v1/whoami", headers=AUTH_HEADER, json={"language": "fr-ch"})
    assert (response.status_code, response.json()["language"]) == (200, "fr-CH")
    assert client.get("/api/v1/whoami", headers=AUTH_HEADER).json()["language"] == "fr-CH"
    reset = client.patch("/api/v1/whoami", headers=AUTH_HEADER, json={"language": None})
    assert reset.json()["language"] is None


@pytest.mark.usefixtures("served_environments")
def test_a_task_token_may_not_set_a_language(client: TestClient) -> None:
    """A task token is refused with the token to use instead."""
    response = client.patch(
        "/api/v1/whoami", headers=_task_token_header(client), json={"language": "fr"}
    )
    assert response.status_code == 403
    assert response.json()["detail"] == (
        "a task or CI token cannot change its principal's profile; use a personal access token"
    )


def test_a_language_that_is_not_a_tag_is_422(client: TestClient) -> None:
    """A value outside the tag subset is refused with the tag rule."""
    response = client.patch("/api/v1/whoami", headers=AUTH_HEADER, json={"language": "French"})
    assert response.status_code == 422
    assert "is not a language tag Lakana takes" in response.json()["detail"]


def test_the_language_field_must_be_sent(client: TestClient) -> None:
    """An empty body changes nothing and is refused."""
    assert client.patch("/api/v1/whoami", headers=AUTH_HEADER, json={}).status_code == 422


def _new_person(client: TestClient, name: str) -> dict[str, str]:
    """Create a user with no grant and a token, and return its auth header.

    Parameters
    ----------
    client
        The test client.
    name
        The user's name.

    Returns
    -------
    dict of str to str
        An Authorization header.
    """
    created = client.post(
        "/api/v1/principals", headers=AUTH_HEADER, json={"name": name, "type": "USER"}
    )
    assert created.status_code == 201, created.text
    issued = client.post(
        f"/api/v1/principals/{name}/tokens", headers=AUTH_HEADER, json={"name": name}
    )
    return {"Authorization": f"Bearer {issued.json()['token']}"}


def test_whoami_says_a_new_person_has_no_access_yet(client: TestClient) -> None:
    """A person without any grant is no administrator and has no access."""
    header = _new_person(client, "kim")

    body = client.get("/api/v1/whoami", headers=header).json()

    assert (body["admin"], body["has_access"]) == (False, False)


def test_whoami_counts_a_grant_below_the_instance(client: TestClient) -> None:
    """A role on one environment is access, though no administration."""
    create_environment(client, "dev")
    header = _new_person(client, "kim")
    granted = client.post(
        "/api/v1/grants",
        headers=AUTH_HEADER,
        json={"principal": "kim", "role": "ANALYST", "kind": "ENVIRONMENT", "environment": "dev"},
    )
    assert granted.status_code == 201, granted.text

    body = client.get("/api/v1/whoami", headers=header).json()

    assert (body["admin"], body["has_access"]) == (False, True)


def _flags(client: TestClient, headers: dict[str, str]) -> tuple[bool, bool]:
    """Ask whoami for `admin` and `may_deploy`.

    Parameters
    ----------
    client
        The test client.
    headers
        The credential's headers.

    Returns
    -------
    tuple of (bool, bool)
        `admin` and `may_deploy`.
    """
    response = client.get("/api/v1/whoami", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["admin"], response.json()["may_deploy"]


def test_an_administrators_personal_token_and_session_are_admin(ui_client: TestClient) -> None:
    """A personal token and a browser session act as their person: both flags hold."""
    create_environment(ui_client, "dev")
    assert _flags(ui_client, AUTH_HEADER) == (True, True)
    name, value, csrf = signed_in(ui_client, "admin")
    assert _flags(ui_client, session_headers(name, value, csrf)) == (True, True)


def test_an_administrators_task_token_is_not_admin(client: TestClient) -> None:
    """A task token may use no administrator route and may not deploy, whoever its principal."""
    create_environment(client, "dev")
    assert _flags(client, _task_token_header(client)) == (False, False)
