"""The lifetime of new personal and service-account tokens (#517, #393)."""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from lakana_core.auth import AllowAllAuthorization, PrincipalRef, TaskScope
from lakana_core.errors import AuthenticationError, ValidationError
from lakana_core.identity.pats import PatService
from lakana_core.identity.sessions import SessionService
from lakana_core.identity.token_policy import (
    DEFAULT_TOKEN_DAYS,
    EXPIRY_NOTICE,
    NO_EXPIRY_KEY,
    PERSON_MAX_KEY,
    TOKEN_MAX_DAYS_BOUNDS,
    TOKEN_POLICY_DEFAULTS,
    TokenPolicy,
    read_token_policy,
)
from lakana_core.identity.tokens import parse_token
from lakana_core.models import (
    AuditEvent,
    AuditEventType,
    InstanceSetting,
    PersonalAccessToken,
    Principal,
    PrincipalType,
)


def _principal(session: Session, name: str, kind: PrincipalType = PrincipalType.USER) -> Principal:
    """Insert an active principal.

    Parameters
    ----------
    session
        Database session.
    name
        Its name.
    kind
        Its type.

    Returns
    -------
    Principal
        The row.
    """
    row = Principal(id=uuid.uuid4(), type=kind, name=name, is_active=True)
    session.add(row)
    session.commit()
    return row


def _ref(row: Principal) -> PrincipalRef:
    """Refer to a principal as a token would.

    Parameters
    ----------
    row
        The principal.

    Returns
    -------
    PrincipalRef
        Without a session.
    """
    return PrincipalRef(id=row.id, name=row.name, type=row.type, credential="pat")


def _row(session: Session, key_id: str) -> PersonalAccessToken:
    """Read a token's row.

    Parameters
    ----------
    session
        Database session.
    key_id
        Its key id.

    Returns
    -------
    PersonalAccessToken
        The row.
    """
    return session.execute(
        select(PersonalAccessToken).where(PersonalAccessToken.key_id == key_id)
    ).scalar_one()


def _issued_details(session: Session) -> list[dict[str, object]]:
    """Read the details of every `PAT_ISSUED` event, oldest first.

    Parameters
    ----------
    session
        Database session.

    Returns
    -------
    list of dict
        One detail per event.
    """
    return list(
        session.execute(
            select(AuditEvent.detail)
            .where(AuditEvent.event_type == AuditEventType.PAT_ISSUED)
            .order_by(AuditEvent.occurred_at)
        ).scalars()
    )


def _set(
    session: Session,
    admin: Principal,
    *,
    person_token_max_days: int | None = None,
    service_account_token_max_days: int | None = None,
    allow_no_expiry: bool | None = None,
) -> None:
    """Change the token policy as an administrator would.

    Parameters
    ----------
    session
        Database session.
    admin
        The acting principal.
    person_token_max_days
        The new maximum for people; `None` keeps it.
    service_account_token_max_days
        The new maximum for service accounts; `None` keeps it.
    allow_no_expiry
        Whether tokens without expiry are allowed; `None` keeps it.
    """
    SessionService(session, AllowAllAuthorization()).set_limits(
        _ref(admin),
        idle=None,
        absolute=None,
        person_token_max_days=person_token_max_days,
        service_account_token_max_days=service_account_token_max_days,
        allow_no_expiry=allow_no_expiry,
    )


@pytest.fixture
def admin(session: Session) -> Principal:
    """Provide an acting administrator (authorization allows all).

    Parameters
    ----------
    session
        Database session.

    Returns
    -------
    Principal
        The row.
    """
    return _principal(session, "root")


@pytest.fixture
def pats(session: Session) -> PatService:
    """Provide a token service that allows every action.

    Parameters
    ----------
    session
        Database session.

    Returns
    -------
    PatService
        The service.
    """
    return PatService(session, AllowAllAuthorization())


def test_the_defaults_are_90_days_and_no_token_without_expiry(session: Session) -> None:
    assert read_token_policy(session) == TOKEN_POLICY_DEFAULTS
    assert TokenPolicy(90, 90, allow_no_expiry=False) == TOKEN_POLICY_DEFAULTS
    assert DEFAULT_TOKEN_DAYS == 90
    assert TOKEN_MAX_DAYS_BOUNDS == (1, 365)
    assert timedelta(days=7) == EXPIRY_NOTICE


@pytest.mark.parametrize("kind", [PrincipalType.USER, PrincipalType.SERVICE_ACCOUNT])
def test_a_token_without_an_expiry_lives_90_days(
    session: Session, admin: Principal, pats: PatService, kind: PrincipalType
) -> None:
    _principal(session, "loader", kind)
    now = datetime(2026, 11, 29, 9, 0, tzinfo=UTC)
    issued = pats.issue(_ref(admin), "loader", name="nightly", now=now)
    assert issued.expires_at == now + timedelta(days=90)
    assert _row(session, issued.key_id).expires_at == now + timedelta(days=90)
    assert _issued_details(session)[-1]["expires_at"] == (now + timedelta(days=90)).isoformat()


def test_an_expiry_within_the_maximum_is_kept(
    session: Session, admin: Principal, pats: PatService
) -> None:
    _principal(session, "alice")
    ends = datetime.now(UTC) + timedelta(days=30)
    issued = pats.issue(_ref(admin), "alice", name="laptop", expires_at=ends)
    assert _row(session, issued.key_id).expires_at == ends


def test_an_expiry_past_the_maximum_is_refused_naming_the_limit(
    session: Session, admin: Principal, pats: PatService
) -> None:
    _principal(session, "alice")
    with pytest.raises(ValidationError, match=r"at most 90 days on this instance \(asked for 120"):
        pats.issue(
            _ref(admin),
            "alice",
            name="laptop",
            expires_at=datetime.now(UTC) + timedelta(days=120),
        )
    assert session.execute(select(PersonalAccessToken)).scalars().all() == []


def test_no_expiry_is_refused_unless_an_administrator_allows_it(
    session: Session, admin: Principal, pats: PatService
) -> None:
    _principal(session, "loader", PrincipalType.SERVICE_ACCOUNT)
    with pytest.raises(ValidationError, match="does not allow tokens that never expire"):
        pats.issue(_ref(admin), "loader", name="nightly", no_expiry=True)
    _set(session, admin, allow_no_expiry=True)
    issued = pats.issue(_ref(admin), "loader", name="nightly", no_expiry=True)
    assert issued.expires_at is None
    assert _row(session, issued.key_id).expires_at is None
    assert _issued_details(session)[-1] == {
        "issuer": "root",
        "subject": "loader",
        "key_id": issued.key_id,
        "expires_at": None,
        "no_expiry": True,
    }


def test_asking_for_an_expiry_and_no_expiry_at_once_is_refused(
    session: Session, admin: Principal, pats: PatService
) -> None:
    _principal(session, "alice")
    _set(session, admin, allow_no_expiry=True)
    with pytest.raises(ValidationError, match="not both"):
        pats.issue(
            _ref(admin),
            "alice",
            name="laptop",
            expires_at=datetime.now(UTC) + timedelta(days=1),
            no_expiry=True,
        )


def test_people_and_service_accounts_have_their_own_maximum(
    session: Session, admin: Principal, pats: PatService
) -> None:
    _principal(session, "alice")
    _principal(session, "loader", PrincipalType.SERVICE_ACCOUNT)
    _set(session, admin, person_token_max_days=30, service_account_token_max_days=365)
    now = datetime.now(UTC)
    person = pats.issue(_ref(admin), "alice", name="laptop", now=now)
    assert person.expires_at == now + timedelta(days=30)
    service = pats.issue(_ref(admin), "loader", name="nightly", now=now)
    assert service.expires_at == now + timedelta(days=90)
    long = pats.issue(
        _ref(admin), "loader", name="yearly", expires_at=now + timedelta(days=365), now=now
    )
    assert long.expires_at == now + timedelta(days=365)
    with pytest.raises(ValidationError, match="Tokens of people may live at most 30 days"):
        pats.issue(_ref(admin), "alice", name="phone", expires_at=now + timedelta(days=31))


@pytest.mark.parametrize(
    ("person", "service", "named"),
    [
        (0, None, "people's tokens is at least 1 day"),
        (366, None, "people's tokens is at most 365 days"),
        (None, 0, "service accounts' tokens is at least 1 day"),
        (None, 366, "service accounts' tokens is at most 365 days"),
    ],
)
def test_the_maximum_lies_between_1_and_365_days(
    session: Session, admin: Principal, person: int | None, service: int | None, named: str
) -> None:
    with pytest.raises(ValidationError, match=named):
        _set(session, admin, person_token_max_days=person, service_account_token_max_days=service)
    assert read_token_policy(session) == TOKEN_POLICY_DEFAULTS


def test_a_policy_change_is_stored_and_audited(session: Session, admin: Principal) -> None:
    _set(
        session,
        admin,
        person_token_max_days=60,
        service_account_token_max_days=365,
        allow_no_expiry=True,
    )
    assert read_token_policy(session) == TokenPolicy(60, 365, allow_no_expiry=True)
    stored = {row.key: row.value for row in session.execute(select(InstanceSetting)).scalars()}
    assert stored[PERSON_MAX_KEY] == 60
    assert stored[NO_EXPIRY_KEY] is True
    [detail] = session.execute(
        select(AuditEvent.detail).where(
            AuditEvent.event_type == AuditEventType.SIGN_IN_SETTINGS_CHANGED
        )
    ).scalars()
    picked = ("person_token_max_days", "service_account_token_max_days", "allow_no_expiry")
    assert {key: detail["before"][key] for key in picked} == {
        "person_token_max_days": 90,
        "service_account_token_max_days": 90,
        "allow_no_expiry": False,
    }
    assert {key: detail["after"][key] for key in picked} == {
        "person_token_max_days": 60,
        "service_account_token_max_days": 365,
        "allow_no_expiry": True,
    }


def test_a_stored_flag_is_never_read_as_a_number(session: Session) -> None:
    session.add(InstanceSetting(key=PERSON_MAX_KEY, value=True, updated_at=datetime.now(UTC)))
    session.commit()
    assert read_token_policy(session).person_max_days == 90


def test_the_bootstrap_token_is_outside_the_policy(
    session: Session, admin: Principal, pats: PatService
) -> None:
    _principal(session, "admin")
    issued = pats.issue(_ref(admin), "admin", name="bootstrap", bootstrap=True)
    assert issued.expires_at is None
    [listed] = pats.list(_ref(admin), "admin")
    assert listed.exceeds_policy is False


def test_the_lists_mark_the_tokens_past_the_policy(
    session: Session, admin: Principal, pats: PatService
) -> None:
    alice = _principal(session, "alice")
    fits = pats.issue(_ref(admin), "alice", name="fits")
    old = pats.issue(_ref(admin), "alice", name="old")
    _row(session, old.key_id).expires_at = None  # issued before the policy existed
    session.commit()
    marks = {listed.token.name: listed.exceeds_policy for listed in pats.list(_ref(admin), "alice")}
    assert marks == {"fits": False, "old": True}
    every = {
        listed.token.name: listed.exceeds_policy for listed in pats.list_all(_ref(admin)).items
    }
    assert every == {"fits": False, "old": True}
    _set(session, admin, person_token_max_days=30)
    marks = {listed.token.name: listed.exceeds_policy for listed in pats.list(_ref(admin), "alice")}
    assert marks == {"fits": True, "old": True}
    _set(session, admin, allow_no_expiry=True)
    marks = {listed.token.name: listed.exceeds_policy for listed in pats.list(_ref(admin), "alice")}
    assert marks == {"fits": True, "old": False}
    assert fits.key_id != old.key_id
    assert alice.is_active


def test_an_existing_token_without_expiry_keeps_working(
    session: Session, admin: Principal, pats: PatService
) -> None:
    _principal(session, "alice")
    issued = pats.issue(_ref(admin), "alice", name="old")
    _row(session, issued.key_id).expires_at = None
    session.commit()
    parsed = parse_token(issued.token, "lakana_pat")
    assert parsed is not None
    assert pats.verify(*parsed).name == "alice"


def test_an_expired_token_names_the_date_and_the_next_step(
    session: Session, admin: Principal, pats: PatService
) -> None:
    _principal(session, "alice")
    ended = datetime(2026, 11, 1, 8, 30, tzinfo=UTC)
    issued = pats.issue(_ref(admin), "alice", name="laptop", expires_at=ended)
    parsed = parse_token(issued.token, "lakana_pat")
    assert parsed is not None
    with pytest.raises(AuthenticationError) as refused:
        pats.verify(*parsed)
    message = str(refused.value)
    assert "expired on 2026-11-01 08:30 UTC" in message
    assert "lakana token issue" in message


def test_expiring_lists_ones_own_tokens_ending_within_seven_days(
    session: Session, admin: Principal, pats: PatService
) -> None:
    alice = _principal(session, "alice")
    bob = _principal(session, "bob")
    now = datetime.now(UTC)
    soon = pats.issue(_ref(admin), "alice", name="soon", expires_at=now + timedelta(days=6))
    pats.issue(_ref(admin), "alice", name="later", expires_at=now + timedelta(days=8))
    pats.issue(_ref(admin), "alice", name="gone", expires_at=now - timedelta(days=1))
    revoked = pats.issue(_ref(admin), "alice", name="revoked", expires_at=now + timedelta(days=2))
    pats.revoke(_ref(admin), "alice", revoked.key_id)
    pats.issue(_ref(admin), "bob", name="bobs", expires_at=now + timedelta(days=1))
    expiring = pats.expiring(_ref(alice), now=now)
    assert [(row.key_id, row.name) for row in expiring] == [(soon.key_id, "soon")]
    assert pats.expiring(_ref(bob), now=now)[0].name == "bobs"


def test_expiring_is_empty_for_a_task_or_ci_token(
    session: Session, admin: Principal, pats: PatService
) -> None:
    alice = _principal(session, "alice")
    now = datetime.now(UTC)
    pats.issue(_ref(admin), "alice", name="soon", expires_at=now + timedelta(days=1))
    scope = TaskScope(environment="dev", asset_scope=[], token_id=uuid.uuid4())
    assert pats.expiring(replace(_ref(alice), credential="task", task_scope=scope)) == []


def test_an_ended_token_is_never_marked(
    session: Session, admin: Principal, pats: PatService
) -> None:
    _principal(session, "alice")
    _set(session, admin, allow_no_expiry=True, person_token_max_days=365)
    now = datetime.now(UTC)
    expired = pats.issue(_ref(admin), "alice", name="expired", expires_at=now + timedelta(days=200))
    revoked = pats.issue(_ref(admin), "alice", name="revoked", no_expiry=True)
    pats.revoke(_ref(admin), "alice", revoked.key_id)
    _row(session, expired.key_id).expires_at = now - timedelta(days=1)
    session.commit()
    _set(session, admin, allow_no_expiry=False, person_token_max_days=30)
    marks = {listed.token.name: listed.exceeds_policy for listed in pats.list(_ref(admin), "alice")}
    assert marks == {"expired": False, "revoked": False}
