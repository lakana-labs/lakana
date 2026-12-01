"""The lifetime of new personal and service-account tokens (#517, #393)."""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

import lakana_core.identity.sessions as sessions_module
import lakana_core.identity.task_tokens as task_tokens_module
from lakana_core.audit.authorization import AuditingAuthorization
from lakana_core.audit.denial_limiter import DenialAuditLimiter
from lakana_core.auth import (
    AllowAllAuthorization,
    PrincipalRef,
    SecurableKind,
    SessionContext,
    TaskScope,
)
from lakana_core.errors import (
    AuthenticationError,
    PermissionDenied,
    StepUpRequired,
    ValidationError,
)
from lakana_core.grants.authorization import GrantAuthorization
from lakana_core.grants.roles import Role
from lakana_core.identity.pats import PatService
from lakana_core.identity.sessions import SessionService
from lakana_core.identity.token_policy import (
    DEFAULT_TOKEN_DAYS,
    EXPIRY_NOTICE,
    NO_EXPIRY_KEY,
    PERSON_MAX_KEY,
    TOKEN_MAX_DAYS_BOUNDS,
    TOKEN_POLICY_DEFAULTS,
    WIDEN_FROM_BROWSER,
    TokenPolicy,
    read_token_policy,
)
from lakana_core.identity.tokens import parse_token
from lakana_core.models import (
    AuditEvent,
    AuditEventType,
    Grant,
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
    """Change the token policy as an administrator would, from a browser after a passkey touch.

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
        _in_browser(admin),
        idle=None,
        absolute=None,
        person_token_max_days=person_token_max_days,
        service_account_token_max_days=service_account_token_max_days,
        allow_no_expiry=allow_no_expiry,
    )


def _in_browser(row: Principal) -> PrincipalRef:
    """Refer to a principal as a browser session whose passkey touch is fresh.

    Parameters
    ----------
    row
        The principal.

    Returns
    -------
    PrincipalRef
        With a `SessionContext` touched now.
    """
    now = datetime.now(UTC)
    context = SessionContext(
        session_id=uuid.uuid4(),
        key_id="abc",
        via="passkey",
        created_at=now,
        last_touch_at=now,
        source_pat_id=None,
        verified_at=now,
    )
    return replace(_ref(row), credential="session", session=context)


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
    issued = pats.issue(_ref(admin), "alice", name="laptop")
    _row(session, issued.key_id).expires_at = ended
    session.commit()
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
    gone = pats.issue(_ref(admin), "alice", name="gone")
    _row(session, gone.key_id).expires_at = now - timedelta(days=1)
    session.commit()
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


# -- widening needs a browser and a fresh passkey touch (maintainer, #517) -------------------------


@pytest.mark.parametrize(
    "change",
    [
        {"person_token_max_days": 91},
        {"service_account_token_max_days": 365},
        {"allow_no_expiry": True},
    ],
)
def test_a_token_cannot_widen_the_policy(
    session: Session, admin: Principal, change: dict[str, int | bool]
) -> None:
    service = SessionService(session, AllowAllAuthorization())
    with pytest.raises(PermissionDenied, match="Only the web interface can widen") as refused:
        service.set_limits(
            _ref(admin),
            idle=None,
            absolute=None,
            person_token_max_days=_int(change, "person_token_max_days"),
            service_account_token_max_days=_int(change, "service_account_token_max_days"),
            allow_no_expiry=_flag(change, "allow_no_expiry"),
        )
    assert str(refused.value) == WIDEN_FROM_BROWSER
    assert "Settings → Sign-in" in WIDEN_FROM_BROWSER
    assert read_token_policy(session) == TOKEN_POLICY_DEFAULTS
    [detail] = session.execute(
        select(AuditEvent.detail).where(
            AuditEvent.event_type == AuditEventType.AUTHORIZATION_DENIED
        )
    ).scalars()
    assert detail == {"operation": "widen_token_policy", "reason": "not_from_a_browser"}


def test_a_token_may_narrow_the_policy(session: Session, admin: Principal) -> None:
    _set(
        session,
        admin,
        person_token_max_days=200,
        service_account_token_max_days=300,
        allow_no_expiry=True,
    )
    SessionService(session, AllowAllAuthorization()).set_limits(
        _ref(admin),
        idle=None,
        absolute=None,
        person_token_max_days=30,
        service_account_token_max_days=300,
        allow_no_expiry=False,
    )
    assert read_token_policy(session) == TokenPolicy(30, 300, allow_no_expiry=False)


def test_a_browser_widens_only_after_a_fresh_touch(session: Session, admin: Principal) -> None:
    service = SessionService(session, AllowAllAuthorization())
    stale = _in_browser(admin)
    assert stale.session is not None
    stale = replace(
        stale,
        session=replace(stale.session, last_touch_at=datetime.now(UTC) - timedelta(hours=1)),
    )
    with pytest.raises(StepUpRequired):
        service.set_limits(stale, idle=None, absolute=None, allow_no_expiry=True)
    service.set_limits(_in_browser(admin), idle=None, absolute=None, allow_no_expiry=True)
    assert read_token_policy(session).allow_no_expiry is True


def test_a_non_administrator_cannot_change_the_policy(session: Session) -> None:
    root = _principal(session, "root")
    session.add(
        Grant(
            id=uuid.uuid4(),
            principal_id=root.id,
            role=Role.ADMIN,
            kind=SecurableKind.INSTANCE,
            granted_by=root.id,
            granted_at=datetime.now(UTC),
        )
    )
    session.commit()
    kim = _principal(session, "kim")
    authz = AuditingAuthorization(GrantAuthorization(session), session, DenialAuditLimiter(10_000))
    service = SessionService(session, authz)
    for allowed in (False, True):
        with pytest.raises(PermissionDenied):
            service.set_limits(_in_browser(kim), idle=None, absolute=None, allow_no_expiry=allowed)
    assert read_token_policy(session) == TOKEN_POLICY_DEFAULTS


def _int(change: dict[str, int | bool], key: str) -> int | None:
    """Read a whole number from a change, if it names one.

    Parameters
    ----------
    change
        The change.
    key
        Its field.

    Returns
    -------
    int or None
        The number, or `None`.
    """
    value = change.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _flag(change: dict[str, int | bool], key: str) -> bool | None:
    """Read a flag from a change, if it names one.

    Parameters
    ----------
    change
        The change.
    key
        Its field.

    Returns
    -------
    bool or None
        The flag, or `None`.
    """
    value = change.get(key)
    return value if isinstance(value, bool) else None


# -- boundaries ------------------------------------------------------------------------------------


def test_a_token_is_refused_from_the_moment_it_expires(
    session: Session, admin: Principal, pats: PatService
) -> None:
    _principal(session, "alice")
    issued = pats.issue(_ref(admin), "alice", name="laptop")
    assert issued.expires_at is not None
    parsed = parse_token(issued.token, "lakana_pat")
    assert parsed is not None
    ends = issued.expires_at
    assert pats.verify(*parsed, now=ends - timedelta(microseconds=1)).name == "alice"
    with pytest.raises(AuthenticationError, match="expired on"):
        pats.verify(*parsed, now=ends)


def test_exactly_the_maximum_passes_and_a_part_of_a_day_more_is_refused(
    session: Session, admin: Principal, pats: PatService
) -> None:
    _principal(session, "alice")
    now = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)
    exact = now + timedelta(days=90)
    assert pats.issue(_ref(admin), "alice", name="a", expires_at=exact, now=now).expires_at == exact
    with pytest.raises(ValidationError, match=r"at most 90 days .*asked for 91 days"):
        pats.issue(_ref(admin), "alice", name="b", expires_at=exact + timedelta(hours=1), now=now)


def test_an_expiry_in_the_past_or_now_is_refused(
    session: Session, admin: Principal, pats: PatService
) -> None:
    _principal(session, "alice")
    now = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)
    for ends in (now, now - timedelta(days=1)):
        with pytest.raises(ValidationError, match="must lie in the future"):
            pats.issue(_ref(admin), "alice", name="laptop", expires_at=ends, now=now)


def test_days_are_judged_against_the_maximum_whatever_their_size(
    session: Session, admin: Principal, pats: PatService
) -> None:
    _principal(session, "alice")
    now = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)
    issued = pats.issue(_ref(admin), "alice", name="a", expires_in_days=90, now=now)
    assert issued.expires_at == now + timedelta(days=90)
    for days in (91, 10**12):
        with pytest.raises(ValidationError, match=rf"at most 90 days .*asked for {days} days"):
            pats.issue(_ref(admin), "alice", name="b", expires_in_days=days, now=now)
    with pytest.raises(ValidationError, match="at least 1 day"):
        pats.issue(_ref(admin), "alice", name="c", expires_in_days=0, now=now)
    with pytest.raises(ValidationError, match="not both"):
        pats.issue(_ref(admin), "alice", name="d", expires_in_days=3, expires_at=now, now=now)
    _set(session, admin, allow_no_expiry=True)
    with pytest.raises(ValidationError, match="not both"):
        pats.issue(_ref(admin), "alice", name="e", expires_in_days=3, no_expiry=True, now=now)


def test_a_token_ending_exactly_seven_days_ahead_is_announced(
    session: Session, admin: Principal, pats: PatService
) -> None:
    alice = _principal(session, "alice")
    now = datetime.now(UTC)
    week = pats.issue(_ref(admin), "alice", name="week", expires_at=now + timedelta(days=7))
    pats.issue(
        _ref(admin), "alice", name="after", expires_at=now + timedelta(days=7, microseconds=1)
    )
    assert [row.key_id for row in pats.expiring(_ref(alice), now=now)] == [week.key_id]


def test_a_mixed_change_that_raises_one_maximum_is_a_widening(
    session: Session, admin: Principal
) -> None:
    service = SessionService(session, AllowAllAuthorization())
    with pytest.raises(PermissionDenied, match="Only the web interface can widen"):
        service.set_limits(
            _ref(admin),
            idle=None,
            absolute=None,
            person_token_max_days=30,
            service_account_token_max_days=120,
        )
    with pytest.raises(PermissionDenied, match="Only the web interface can widen"):
        service.set_limits(
            _ref(admin),
            idle=None,
            absolute=None,
            person_token_max_days=30,
            service_account_token_max_days=30,
            allow_no_expiry=True,
        )
    assert read_token_policy(session) == TOKEN_POLICY_DEFAULTS


def test_the_session_and_task_token_checks_end_a_token_at_its_expiry(
    session: Session, admin: Principal, pats: PatService
) -> None:
    """`sessions._pat_valid` and `task_tokens._minting_pat_works` share `verify`'s boundary."""
    _principal(session, "alice")
    issued = pats.issue(_ref(admin), "alice", name="laptop")
    row = _row(session, issued.key_id)
    assert row.expires_at is not None
    ends = row.expires_at
    before = ends - timedelta(microseconds=1)
    assert sessions_module._pat_valid(row, before) is True
    assert sessions_module._pat_valid(row, ends) is False
    assert task_tokens_module._minting_pat_works(session, row.id, before) is True
    assert task_tokens_module._minting_pat_works(session, row.id, ends) is False
