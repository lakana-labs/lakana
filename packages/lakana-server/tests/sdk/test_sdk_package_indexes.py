"""`client.package_indexes` against the in-process server."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import lakana
from lakana._models import PackageIndexCredential
from lakana.errors import Conflict, InvalidResponse, NotFound, PermissionDenied, ValidationError
from lakana.resources.package_indexes import _package_index_from_json
from tests.server_test_helpers import create_environment


def test_package_index_lifecycle(lakana_client: lakana.Client) -> None:
    index = lakana_client.package_indexes.create(
        "team", "https://pkgs.example.org/simple/", credential_secret="team-index"
    )
    assert (index.name, index.url, index.credential_secret) == (
        "team",
        "https://pkgs.example.org/simple",
        "team-index",
    )
    assert [i.name for i in lakana_client.package_indexes.list()] == ["team"]
    assert lakana_client.package_indexes.get("team").created_at.tzinfo is not None
    updated = lakana_client.package_indexes.update("team", credential_secret=None)
    assert updated.credential_secret is None
    with pytest.raises(Conflict):
        lakana_client.package_indexes.create("team", "https://other.example.org/simple")
    lakana_client.package_indexes.delete("team")
    with pytest.raises(NotFound):
        lakana_client.package_indexes.get("team")


def test_update_refuses_unknown_fields_client_side(lakana_client: lakana.Client) -> None:
    # `name` is the positional parameter, so Python itself refuses it; a field that is neither
    # updatable nor a parameter reaches the SDK's own check, before any request.
    with pytest.raises(TypeError, match=r"update\(\) got unexpected field\(s\): kind"):
        lakana_client.package_indexes.update("team", kind="x")


def test_an_invalid_url_is_a_validation_error(lakana_client: lakana.Client) -> None:
    with pytest.raises(ValidationError, match="must use https"):
        lakana_client.package_indexes.create("team", "http://pkgs.example.org/simple")


def test_a_non_admin_gets_permission_denied(
    lakana_client: lakana.Client, client: TestClient
) -> None:
    lakana_client.package_indexes.create("team", "https://pkgs.example.org/simple")
    lakana_client.principals.create("bob", "USER")
    token = lakana_client.tokens.issue("bob", "laptop").token
    with lakana.Client(url="http://testserver", token=token, http_client=client) as bob:
        with pytest.raises(PermissionDenied):
            bob.package_indexes.create("x", "https://x.example.org/simple")
        with pytest.raises(PermissionDenied):
            bob.package_indexes.update("team", credential_secret="s")
        with pytest.raises(PermissionDenied):
            bob.package_indexes.delete("team")
        with pytest.raises(PermissionDenied):
            bob.package_indexes.list()


def test_the_sdk_reads_the_credential_states(
    lakana_client: lakana.Client, client: TestClient
) -> None:
    create_environment(client, "dev")
    create_environment(client, "prod")
    lakana_client.secrets.create("dev", "team-index", {"password": "pw"})
    index = lakana_client.package_indexes.create(
        "team", "https://pkgs.example.org/simple", credential_secret="team-index"
    )
    expected = (
        PackageIndexCredential(environment="dev", state="set"),
        PackageIndexCredential(environment="prod", state="missing"),
    )
    assert index.credential_environments == expected
    assert lakana_client.package_indexes.get("team").credential_environments == expected
    assert lakana_client.package_indexes.list().items[0].credential_environments == expected
    open_index = lakana_client.package_indexes.create("open", "https://o.example.org/simple")
    assert open_index.credential_environments == ()


def test_an_older_server_without_states_gives_none() -> None:
    """An answer from a server before the field reads as no environment at all."""
    body = {
        "id": "00000000-0000-0000-0000-000000000001",
        "name": "team",
        "url": "https://pkgs.example.org/simple",
        "credential_secret": "team-index",
        "created_by": None,
        "created_at": "2026-12-01T10:00:00+00:00",
        "updated_at": "2026-12-01T10:00:00+00:00",
    }
    assert _package_index_from_json(body).credential_environments == ()
    with pytest.raises(InvalidResponse):
        _package_index_from_json({**body, "credential_environments": [{"environment": "dev"}]})
