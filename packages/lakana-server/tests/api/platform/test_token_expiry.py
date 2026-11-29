"""The lifetime of personal and service-account tokens over REST (#517, #393)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from lakana_core.models import AuditEvent, AuditEventType, PersonalAccessToken
from tests.conftest import AUTH_HEADER


def _service_account(client: TestClient, name: str = "loader") -> None:
    """Create a service account.

    Parameters
    ----------
    client
        The test client.
    name
        Its name.
    """
    created = client.post(
        "/api/v1/principals", headers=AUTH_HEADER, json={"name": name, "type": "SERVICE_ACCOUNT"}
    )
    assert created.status_code == 201, created.text


def _issue(client: TestClient, body: dict[str, object], name: str = "loader") -> dict:
    """Issue a token and expect success.

    Parameters
    ----------
    client
        The test client.
    body
        The request body.
    name
        The token's owner.

    Returns
    -------
    dict
        The answer.
    """
    answer = client.post(f"/api/v1/principals/{name}/tokens", headers=AUTH_HEADER, json=body)
    assert answer.status_code == 201, answer.text
    return answer.json()


def _settings(client: TestClient, body: dict[str, object]) -> dict:
    """Change the sign-in settings as the administrator.

    Parameters
    ----------
    client
        The test client.
    body
        The changes.

    Returns
    -------
    dict
        The answer.
    """
    answer = client.patch("/api/v1/settings/sign-in", headers=AUTH_HEADER, json=body)
    assert answer.status_code == 200, answer.text
    return answer.json()


def _set_expiry(client: TestClient, key_id: str, expires_at: datetime | None) -> None:
    """Move a token's expiry in the database, as time passing would.

    Parameters
    ----------
    client
        The test client.
    key_id
        The token.
    expires_at
        The new expiry.
    """
    with Session(client.app.state.engine) as session:
        session.execute(
            update(PersonalAccessToken)
            .where(PersonalAccessToken.key_id == key_id)
            .values(expires_at=expires_at)
        )
        session.commit()


def test_a_new_token_expires_after_90_days(client: TestClient) -> None:
    _service_account(client)
    before = datetime.now(UTC)
    issued = _issue(client, {"name": "nightly"})
    ends = datetime.fromisoformat(issued["expires_at"])
    assert before + timedelta(days=90) <= ends <= datetime.now(UTC) + timedelta(days=90)
    [row] = client.get("/api/v1/principals/loader/tokens", headers=AUTH_HEADER).json()
    assert datetime.fromisoformat(row["expires_at"]) == ends
    assert row["exceeds_policy"] is False


def test_an_expiry_in_days_within_the_maximum(client: TestClient) -> None:
    _service_account(client)
    issued = _issue(client, {"name": "nightly", "expires_in_days": 7})
    ends = datetime.fromisoformat(issued["expires_at"])
    assert abs(ends - (datetime.now(UTC) + timedelta(days=7))) < timedelta(minutes=1)


def test_past_the_maximum_is_422_naming_the_limit(client: TestClient) -> None:
    _service_account(client)
    refused = client.post(
        "/api/v1/principals/loader/tokens",
        headers=AUTH_HEADER,
        json={"name": "nightly", "expires_in_days": 120},
    )
    assert refused.status_code == 422, refused.text
    assert "at most 90 days" in refused.text
    assert client.get("/api/v1/principals/loader/tokens", headers=AUTH_HEADER).json() == []


def test_no_expiry_needs_the_instance_to_allow_it_and_is_audited(client: TestClient) -> None:
    _service_account(client)
    refused = client.post(
        "/api/v1/principals/loader/tokens",
        headers=AUTH_HEADER,
        json={"name": "nightly", "no_expiry": True},
    )
    assert refused.status_code == 422, refused.text
    assert "does not allow tokens that never expire" in refused.text
    settings = _settings(client, {"allow_no_expiry": True})
    assert settings["allow_no_expiry"] is True
    issued = _issue(client, {"name": "nightly", "no_expiry": True})
    assert issued["expires_at"] is None
    with Session(client.app.state.engine) as session:
        detail = session.execute(
            select(AuditEvent.detail)
            .where(AuditEvent.event_type == AuditEventType.PAT_ISSUED)
            .order_by(AuditEvent.occurred_at.desc())
            .limit(1)
        ).scalar_one()
    assert detail["no_expiry"] is True
    assert detail["key_id"] == issued["key_id"]
    both = client.post(
        "/api/v1/principals/loader/tokens",
        headers=AUTH_HEADER,
        json={"name": "both", "no_expiry": True, "expires_in_days": 3},
    )
    assert both.status_code == 422


def test_the_settings_show_and_change_the_token_policy(client: TestClient) -> None:
    shown = client.get("/api/v1/settings/sign-in", headers=AUTH_HEADER).json()
    assert (
        shown["default_token_days"],
        shown["person_token_max_days"],
        shown["service_account_token_max_days"],
        shown["allow_no_expiry"],
    ) == (90, 90, 90, False)
    assert (shown["bounds"]["token_max_days_min"], shown["bounds"]["token_max_days_max"]) == (
        1,
        365,
    )
    changed = _settings(
        client, {"person_token_max_days": 30, "service_account_token_max_days": 365}
    )
    assert (changed["person_token_max_days"], changed["service_account_token_max_days"]) == (
        30,
        365,
    )
    for body in ({"person_token_max_days": 366}, {"service_account_token_max_days": 0}):
        refused = client.patch("/api/v1/settings/sign-in", headers=AUTH_HEADER, json=body)
        assert refused.status_code == 422, refused.text
    _service_account(client)
    year = _issue(client, {"name": "yearly", "expires_in_days": 365})
    assert year["expires_at"] is not None


def test_the_lists_mark_a_token_past_the_policy(client: TestClient) -> None:
    _service_account(client)
    fits = _issue(client, {"name": "fits"})
    old = _issue(client, {"name": "old"})
    _set_expiry(client, old["key_id"], None)
    for path in ("/api/v1/principals/loader/tokens", "/api/v1/tokens?owner=loader"):
        rows = client.get(path, headers=AUTH_HEADER).json()
        assert {row["name"]: row["exceeds_policy"] for row in rows} == {
            "fits": False,
            "old": True,
        }, path
    # The operator's bootstrap token is outside the policy.
    admins = client.get("/api/v1/principals/admin/tokens", headers=AUTH_HEADER).json()
    assert [row["exceeds_policy"] for row in admins] == [False]
    assert fits["key_id"] != old["key_id"]


def test_a_token_without_expiry_from_before_keeps_working(client: TestClient) -> None:
    _service_account(client)
    issued = _issue(client, {"name": "old"})
    _set_expiry(client, issued["key_id"], None)
    answer = client.get("/api/v1/whoami", headers={"Authorization": f"Bearer {issued['token']}"})
    assert answer.status_code == 200, answer.text


def test_an_expired_token_is_401_with_the_date_and_the_next_step(client: TestClient) -> None:
    _service_account(client)
    issued = _issue(client, {"name": "nightly"})
    _set_expiry(client, issued["key_id"], datetime(2026, 11, 1, 8, 30, tzinfo=UTC))
    bearer = {"Authorization": f"Bearer {issued['token']}"}
    for path in ("/api/v1/whoami", "/v1/dev/namespaces"):
        refused = client.get(path, headers=bearer)
        assert refused.status_code == 401, (path, refused.text)
        assert "expired on 2026-11-01 08:30 UTC" in refused.text, path
        assert "lakana token issue" in refused.text, path


def test_whoami_names_ones_own_tokens_that_end_within_seven_days(client: TestClient) -> None:
    _service_account(client)
    soon = _issue(client, {"name": "soon", "expires_in_days": 3})
    _issue(client, {"name": "later", "expires_in_days": 30})
    me = client.get("/api/v1/whoami", headers={"Authorization": f"Bearer {soon['token']}"})
    assert me.status_code == 200, me.text
    [expiring] = me.json()["expiring_tokens"]
    assert (expiring["key_id"], expiring["name"]) == (soon["key_id"], "soon")
    assert expiring["expires_at"] == soon["expires_at"]
    admin = client.get("/api/v1/whoami", headers=AUTH_HEADER).json()
    assert admin["expiring_tokens"] == []
