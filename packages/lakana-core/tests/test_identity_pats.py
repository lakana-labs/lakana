"""Tests for PatService."""

import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import lakana_core.identity.pats as pats_module
from lakana_core.audit.authorization import AuditingAuthorization
from lakana_core.audit.denial_limiter import DenialAuditLimiter
from lakana_core.auth import (
    Action,
    AllowAllAuthorization,
    CiScope,
    PrincipalRef,
    SecurableKind,
    SessionContext,
    TaskScope,
)
from lakana_core.errors import (
    AuthenticationError,
    ConflictError,
    NotFoundError,
    PermissionDenied,
    StepUpRequired,
    ValidationError,
)
from lakana_core.grants.admin import admin_only_message, may_manage_tokens
from lakana_core.grants.authorization import GrantAuthorization
from lakana_core.grants.roles import Role
from lakana_core.identity.pats import OWN_TOKEN_FROM_BROWSER, ListedPat, PatService
from lakana_core.identity.sessions import (
    TOKEN_WINDOW_KEY,
    TOKEN_WINDOW_MESSAGE,
    token_window_ends_at,
)
from lakana_core.identity.tokens import GeneratedToken, hash_secret, parse_token
from lakana_core.models import (
    AuditEvent,
    AuditEventType,
    Grant,
    InstanceSetting,
    PersonalAccessToken,
    Principal,
    PrincipalType,
)
from lakana_core.pagination import encode_cursor


def _admin(session: Session) -> PrincipalRef:
    """Build an acting principal for tests that don't care who it is, persisted.

    `PatService.issue`/`revoke`/`list` now record an `AuditEvent` in the same
    transaction, and `AuditEvent.principal_id` is a
    foreign key onto `principals.id` — the acting principal must exist as a
    real row, not just a bare `PrincipalRef`, or that insert fails its
    foreign key.

    Parameters
    ----------
    session
        Database session to persist the row into.

    Returns
    -------
    PrincipalRef
        A user principal, freshly persisted, independent of any fixture
        instance.
    """
    ref = PrincipalRef(
        id=uuid.uuid4(), name=f"admin-{uuid.uuid4().hex[:8]}", type=PrincipalType.USER
    )
    session.add(Principal(id=ref.id, type=ref.type, name=ref.name, is_active=True))
    session.commit()
    return ref


def _add_principal(session: Session, name: str, *, is_active: bool = True) -> Principal:
    """Insert a principal directly.

    Parameters
    ----------
    session
        Database session.
    name
        The principal's name.
    is_active
        Whether the principal starts active.

    Returns
    -------
    Principal
        The inserted row.
    """
    principal = Principal(id=uuid.uuid4(), type=PrincipalType.USER, name=name, is_active=is_active)
    session.add(principal)
    session.commit()
    return principal


def test_issue_returns_a_token_verify_accepts(session: Session) -> None:
    """The exact value `issue` returns is what `verify` accepts."""
    principal = _add_principal(session, "alice")
    service = PatService(session, AllowAllAuthorization())

    issued = service.issue(_admin(session), "alice", name="laptop")

    parsed = parse_token(issued.token, "lakana_pat")
    assert parsed is not None
    _, secret = parsed
    resolved = service.verify(issued.key_id, secret)
    assert resolved.id == principal.id
    assert resolved.name == "alice"


def test_issue_raises_for_an_unknown_principal(session: Session) -> None:
    """Issuing for a name nobody created is a NotFoundError."""
    service = PatService(session, AllowAllAuthorization())
    with pytest.raises(NotFoundError):
        service.issue(_admin(session), "nobody", name="laptop")


def test_verify_rejects_an_unknown_key_id(session: Session) -> None:
    """A key_id that was never issued fails verification."""
    service = PatService(session, AllowAllAuthorization())
    with pytest.raises(AuthenticationError):
        service.verify("nonexistent", "whatever")


def test_verify_rejects_the_wrong_secret(session: Session) -> None:
    """A correct key_id with the wrong secret fails verification."""
    _add_principal(session, "alice")
    service = PatService(session, AllowAllAuthorization())
    issued = service.issue(_admin(session), "alice", name="laptop")
    parsed = parse_token(issued.token, "lakana_pat")
    assert parsed is not None
    with pytest.raises(AuthenticationError):
        service.verify(issued.key_id, "wrong-secret")


def test_verify_updates_last_used_at(session: Session) -> None:
    """A successful verification records when it happened."""
    _add_principal(session, "alice")
    service = PatService(session, AllowAllAuthorization())
    issued = service.issue(_admin(session), "alice", name="laptop")
    parsed = parse_token(issued.token, "lakana_pat")
    assert parsed is not None
    _, secret = parsed

    service.verify(issued.key_id, secret)

    [listed] = service.list(_admin(session), "alice")
    assert listed.token.last_used_at is not None


def test_verify_rejects_an_expired_pat(session: Session) -> None:
    """A PAT past its expiry fails verification even with the right secret."""
    _add_principal(session, "alice")
    service = PatService(session, AllowAllAuthorization())
    issued = service.issue(_admin(session), "alice", name="laptop")
    parsed = parse_token(issued.token, "lakana_pat")
    assert parsed is not None
    _, secret = parsed
    session.execute(
        update(PersonalAccessToken)
        .where(PersonalAccessToken.key_id == issued.key_id)
        .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
    )
    session.commit()
    with pytest.raises(AuthenticationError):
        service.verify(issued.key_id, secret)


def test_verify_rejects_a_revoked_pat(session: Session) -> None:
    """A revoked PAT fails verification even with the right secret."""
    _add_principal(session, "alice")
    service = PatService(session, AllowAllAuthorization())
    issued = service.issue(_admin(session), "alice", name="laptop")
    parsed = parse_token(issued.token, "lakana_pat")
    assert parsed is not None
    _, secret = parsed

    service.revoke(_admin(session), "alice", issued.key_id)

    with pytest.raises(AuthenticationError):
        service.verify(issued.key_id, secret)


def test_verify_rejects_a_pat_for_a_deactivated_principal(session: Session) -> None:
    """A valid, unexpired, unrevoked PAT still fails once its principal is deactivated."""
    principal = _add_principal(session, "alice")
    service = PatService(session, AllowAllAuthorization())
    issued = service.issue(_admin(session), "alice", name="laptop")
    parsed = parse_token(issued.token, "lakana_pat")
    assert parsed is not None
    _, secret = parsed

    principal.is_active = False
    session.commit()

    with pytest.raises(AuthenticationError):
        service.verify(issued.key_id, secret)


def test_list_never_exposes_a_secret_or_its_hash(session: Session) -> None:
    """Listing surfaces metadata only — the type itself has no secret field to leak."""
    _add_principal(session, "alice")
    service = PatService(session, AllowAllAuthorization())
    service.issue(_admin(session), "alice", name="laptop")
    [listed] = service.list(_admin(session), "alice")
    pat = listed.token
    assert not hasattr(pat, "secret")
    assert pat.name == "laptop"


def test_revoke_raises_for_an_unknown_key_id(session: Session) -> None:
    """Revoking a key_id that was never issued for this principal is a NotFoundError."""
    _add_principal(session, "alice")
    service = PatService(session, AllowAllAuthorization())
    with pytest.raises(NotFoundError):
        service.revoke(_admin(session), "alice", "nonexistent")


def test_issue_with_a_fixed_key_id_collision_raises_conflict_without_retrying(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A caller-supplied (key_id, secret) that collides is a ConflictError, not retried.

    The caller asked for this specific credential — silently substituting a
    different, randomly generated one would not honor that request. This is
    also what makes the bootstrap-startup-race scenario (two replicas racing
    to insert the same deterministic bootstrap key_id/secret) fail loudly and
    distinguishably instead of masquerading as `AuthenticationError`.
    """
    _add_principal(session, "alice")
    service = PatService(session, AllowAllAuthorization())
    service.issue(_admin(session), "alice", name="laptop", key_id="unique_key_1", secret="secret1")

    def _must_not_be_called(prefix: str) -> GeneratedToken:
        raise AssertionError("a fixed key_id collision must not retry with a random one")

    monkeypatch.setattr(pats_module, "generate_token", _must_not_be_called)

    with pytest.raises(ConflictError):
        service.issue(
            _admin(session), "alice", name="laptop2", key_id="unique_key_1", secret="secret2"
        )


def test_issue_retries_once_on_a_random_key_id_collision(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A randomly generated key_id colliding with an existing row is retried once.

    The first `generate_token` call is forced to return a key_id that
    already exists; the retry call returns a fresh one. `issue` must
    succeed, using the *second* (retried) key_id/secret, not the first.
    """
    _add_principal(session, "alice")
    service = PatService(session, AllowAllAuthorization())
    service.issue(_admin(session), "alice", name="existing", key_id="taken", secret="s3cret1")

    colliding = GeneratedToken(
        key_id="taken",
        secret="whatever",
        secret_hash=hash_secret("whatever"),
        full_token="lakana_pat_taken_whatever",
    )
    fresh = GeneratedToken(
        key_id="fresh-key",
        secret="fresh-secret",
        secret_hash=hash_secret("fresh-secret"),
        full_token="lakana_pat_fresh-key_fresh-secret",
    )
    responses = iter([colliding, fresh])
    monkeypatch.setattr(pats_module, "generate_token", lambda prefix: next(responses))

    issued = service.issue(_admin(session), "alice", name="retried")

    assert issued.key_id == "fresh-key"
    assert issued.token == "lakana_pat_fresh-key_fresh-secret"


def test_issue_raises_conflict_when_the_retry_also_collides(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If the retried random key_id also collides, this is a ConflictError, not a 401."""
    _add_principal(session, "alice")
    service = PatService(session, AllowAllAuthorization())
    service.issue(_admin(session), "alice", name="existing", key_id="taken", secret="s3cret1")

    colliding = GeneratedToken(
        key_id="taken",
        secret="whatever",
        secret_hash=hash_secret("whatever"),
        full_token="lakana_pat_taken_whatever",
    )
    monkeypatch.setattr(pats_module, "generate_token", lambda prefix: colliding)

    with pytest.raises(ConflictError):
        service.issue(_admin(session), "alice", name="retried-twice")


def test_issue_with_commit_false_leaves_nothing_after_a_rollback(session: Session) -> None:
    """`commit=False` only adds the row and audit event; a rollback removes both.

    Proves `issue(..., commit=False)` never commits on
    its own — the row and its `PAT_ISSUED` event are only ever pending,
    exactly as `lakana_core.bootstrap.bootstrap_if_needed` (the only caller
    that passes `commit=False`) relies on to fold them into its own,
    larger single-commit transaction.
    """
    _add_principal(session, "alice")
    service = PatService(session, AllowAllAuthorization())

    service.issue(_admin(session), "alice", name="laptop", commit=False)
    session.rollback()

    assert session.execute(select(PersonalAccessToken)).scalars().all() == []
    assert (
        session.execute(
            select(AuditEvent).where(AuditEvent.event_type == AuditEventType.PAT_ISSUED)
        )
        .scalars()
        .all()
        == []
    )


def _unpersisted_actor() -> PrincipalRef:
    """Build an acting principal with no row, so the audit insert fails its foreign key.

    Returns
    -------
    PrincipalRef
        A reference to a principal that does not exist.
    """
    return PrincipalRef(id=uuid.uuid4(), name="ghost", type=PrincipalType.USER)


def test_issue_surfaces_a_non_key_id_integrity_error_unchanged(session: Session) -> None:
    """Only a key_id collision is retried; any other IntegrityError propagates as is."""
    _add_principal(session, "alice")
    service = PatService(session, AllowAllAuthorization())

    with pytest.raises(IntegrityError):
        service.issue(_unpersisted_actor(), "alice", name="laptop")


def test_issue_with_a_fixed_key_id_surfaces_a_non_key_id_integrity_error(
    session: Session,
) -> None:
    """A fixed-credential issue doesn't report an unrelated IntegrityError as a key_id clash."""
    _add_principal(session, "alice")
    service = PatService(session, AllowAllAuthorization())

    with pytest.raises(IntegrityError):
        service.issue(_unpersisted_actor(), "alice", name="laptop", key_id="k1", secret="s1")


def test_verify_carries_the_principals_language(session: Session) -> None:
    """`verify` reads the principal's profile language into the `PrincipalRef`."""
    principal = _add_principal(session, "alice")
    principal.language = "fr"
    session.commit()
    service = PatService(session, AllowAllAuthorization())
    issued = service.issue(_admin(session), "alice", name="laptop")
    parsed = parse_token(issued.token, "lakana_pat")
    assert parsed is not None
    assert service.verify(issued.key_id, parsed[1]).language == "fr"


def test_verify_carries_the_token_id_and_credential(session: Session) -> None:
    """A verified PAT names itself on the principal it resolves to."""
    _add_principal(session, "alice")
    service = PatService(session, AllowAllAuthorization())
    issued = service.issue(_admin(session), "alice", name="laptop")
    parsed = parse_token(issued.token, "lakana_pat")
    assert parsed is not None
    row = session.execute(
        select(PersonalAccessToken).where(PersonalAccessToken.key_id == issued.key_id)
    ).scalar_one()
    p = service.verify(*parsed)
    assert p.token_id == row.id
    assert p.credential == "pat"
    assert p.session is None


def test_only_bootstrap_if_needed_marks_a_pat_as_bootstrap(session: Session) -> None:
    """`issue` marks nothing by default, not even a PAT named like the bootstrap one."""
    _add_principal(session, "admin")
    service = PatService(session, AllowAllAuthorization())
    actor = _admin(session)
    plain = service.issue(actor, "admin", name="laptop")
    named = service.issue(actor, "admin", name="bootstrap")
    marked = service.issue(actor, "admin", name="x", bootstrap=True)
    flags = dict(
        session.execute(select(PersonalAccessToken.key_id, PersonalAccessToken.bootstrap)).all()
    )
    assert flags == {plain.key_id: False, named.key_id: False, marked.key_id: True}


def _auditing(session: Session) -> AuditingAuthorization:
    """Build the production pairing: grants, wrapped to audit denials.

    Parameters
    ----------
    session
        Database session.

    Returns
    -------
    AuditingAuthorization
        The wrapper around `GrantAuthorization`.
    """
    return AuditingAuthorization(GrantAuthorization(session), session, DenialAuditLimiter(10_000))


def _person(session: Session, name: str, *, admin: bool = False) -> PrincipalRef:
    """Persist an active user, with the `ADMIN` role on the instance when asked.

    Parameters
    ----------
    session
        Database session.
    name
        The user's name.
    admin
        Whether the user holds `ADMIN` at instance scope.

    Returns
    -------
    PrincipalRef
        A personal-token reference to the user.
    """
    row = _add_principal(session, name)
    ref = PrincipalRef(id=row.id, name=name, type=row.type, credential="pat")
    if admin:
        session.add(
            Grant(
                id=uuid.uuid4(),
                principal_id=row.id,
                role=Role.ADMIN,
                kind=SecurableKind.INSTANCE,
                granted_by=row.id,
                granted_at=datetime.now(UTC),
            )
        )
        session.commit()
    return ref


def _in_browser(ref: PrincipalRef, *, touched_minutes_ago: int | None) -> PrincipalRef:
    """Give a reference a browser session whose last passkey touch is some minutes old.

    Parameters
    ----------
    ref
        The person.
    touched_minutes_ago
        Age of the last touch at `verified_at`; `None` for no touch.

    Returns
    -------
    PrincipalRef
        The reference with a `SessionContext`.
    """
    now = datetime.now(UTC)
    touched = None if touched_minutes_ago is None else now - timedelta(minutes=touched_minutes_ago)
    context = SessionContext(
        session_id=uuid.uuid4(),
        key_id="abc",
        via="passkey",
        created_at=now,
        last_touch_at=touched,
        source_pat_id=None,
        verified_at=now,
    )
    return replace(ref, credential="session", session=context)


def _task_ref(ref: PrincipalRef) -> PrincipalRef:
    """Make a task-token reference for a person.

    Parameters
    ----------
    ref
        The person.

    Returns
    -------
    PrincipalRef
        The same person, authenticated with a task token.
    """
    scope = TaskScope(environment="dev", asset_scope=[], token_id=uuid.uuid4())
    return replace(ref, credential="task", task_scope=scope)


def _ci_ref(ref: PrincipalRef) -> PrincipalRef:
    """Make a CI-token reference for a person.

    Parameters
    ----------
    ref
        The person.

    Returns
    -------
    PrincipalRef
        The same person, authenticated with a CI token.
    """
    scope = CiScope(
        token_id=uuid.uuid4(),
        rule_id=uuid.uuid4(),
        environment="dev",
        environment_id=uuid.uuid4(),
        repository="sales",
        repository_id=uuid.uuid4(),
        kinds=frozenset(),
        sha=None,
    )
    return replace(ref, credential="ci", ci_scope=scope)


def _denials(session: Session) -> list[dict[str, object]]:
    """Read the details of the recorded denials, oldest first.

    Parameters
    ----------
    session
        Database session.

    Returns
    -------
    list of dict
        One detail dictionary per `AUTHORIZATION_DENIED` row.
    """
    rows = session.execute(
        select(AuditEvent)
        .where(AuditEvent.event_type == AuditEventType.AUTHORIZATION_DENIED)
        .order_by(AuditEvent.occurred_at)
    ).scalars()
    return [row.detail for row in rows]


def _tokens_of(session: Session, ref: PrincipalRef) -> list[PersonalAccessToken]:
    """Read every token row of a person.

    Parameters
    ----------
    session
        Database session.
    ref
        The person.

    Returns
    -------
    list of PersonalAccessToken
        Their rows.
    """
    return list(
        session.execute(
            select(PersonalAccessToken).where(PersonalAccessToken.principal_id == ref.id)
        ).scalars()
    )


def test_a_token_cannot_create_its_owners_token(session: Session) -> None:
    """A stolen token of a non-administrator cannot mint a replacement."""
    bob = _person(session, "bob")
    service = PatService(session, _auditing(session))
    with pytest.raises(PermissionDenied) as refused:
        service.issue(bob, "bob", name="mine")
    assert str(refused.value) == OWN_TOKEN_FROM_BROWSER
    assert _denials(session) == [{"operation": "issue_token", "reason": "not_from_a_browser"}]
    assert _tokens_of(session, bob) == []
    with pytest.raises(PermissionDenied):
        service.issue(_task_ref(bob), "bob", name="mine")
    with pytest.raises(PermissionDenied):
        service.issue(_ci_ref(bob), "bob", name="mine")
    assert _tokens_of(session, bob) == []


def test_a_person_creates_their_own_token_from_a_fresh_session_only(session: Session) -> None:
    """A browser session with a stale touch is asked to step up; a fresh one creates the token."""
    bob = _person(session, "bob")
    service = PatService(session, _auditing(session))
    with pytest.raises(StepUpRequired):
        service.issue(_in_browser(bob, touched_minutes_ago=16), "bob", name="laptop")
    assert _tokens_of(session, bob) == []
    issued = service.issue(_in_browser(bob, touched_minutes_ago=1), "bob", name="laptop")
    [row] = _tokens_of(session, bob)
    assert row.principal_id == bob.id
    assert row.key_id == issued.key_id
    [event] = session.execute(
        select(AuditEvent).where(AuditEvent.event_type == AuditEventType.PAT_ISSUED)
    ).scalars()
    assert event.detail["issuer"] == "bob"
    assert event.detail["subject"] == "bob"


def test_a_person_lists_and_revokes_their_own_tokens_with_a_pat_or_a_session(
    session: Session,
) -> None:
    """Listing and revoking one's own tokens need no step-up and work with either credential."""
    bob = _person(session, "bob")
    service = PatService(session, _auditing(session))
    first = service.issue(_in_browser(bob, touched_minutes_ago=0), "bob", name="one")
    second = service.issue(_in_browser(bob, touched_minutes_ago=0), "bob", name="two")
    stale = _in_browser(bob, touched_minutes_ago=60)
    for ref in (bob, stale):
        assert {t.token.key_id for t in service.list(ref, "bob")} == {first.key_id, second.key_id}
    service.revoke(bob, "bob", first.key_id)
    service.revoke(stale, "bob", second.key_id)
    assert all(t.revoked_at is not None for t in _tokens_of(session, bob))


def test_task_and_ci_tokens_may_not_list_or_revoke_their_owners_tokens(session: Session) -> None:
    """A task or CI token is not a personal credential."""
    bob = _person(session, "bob")
    service = PatService(session, _auditing(session))
    issued = service.issue(_in_browser(bob, touched_minutes_ago=0), "bob", name="one")
    for ref in (_task_ref(bob), _ci_ref(bob)):
        with pytest.raises(PermissionDenied):
            service.list(ref, "bob")
        with pytest.raises(PermissionDenied):
            service.revoke(ref, "bob", issued.key_id)


@pytest.mark.parametrize("holds_the_action", [False, True])
def test_someone_elses_tokens_are_403_whether_or_not_they_exist(
    session: Session, holds_the_action: bool
) -> None:
    """The refusal comes before any lookup, so it never says whether a principal exists.

    With a single-action grant of `MANAGE_TOKEN` the refusal is `admin_only_message`; without
    any grant it is the authorization's own. Either way it is one text for every method and
    for a person who exists and one who does not.
    """
    bob = _person(session, "bob")
    ada = _person(session, "ada", admin=True)
    if holds_the_action:
        session.add(
            Grant(
                id=uuid.uuid4(),
                principal_id=bob.id,
                action=Action.MANAGE_TOKEN,
                kind=SecurableKind.INSTANCE,
                granted_by=ada.id,
                granted_at=datetime.now(UTC),
            )
        )
        session.commit()
    service = PatService(session, _auditing(session))
    messages: set[str] = set()
    for subject in ("ada", "nobody"):
        for call in (
            lambda s=subject: service.list(bob, s),
            lambda s=subject: service.revoke(bob, s, "key"),
            lambda s=subject: service.issue(bob, s, name="x"),
        ):
            with pytest.raises(PermissionDenied) as refused:
                call()
            messages.add(str(refused.value))
    assert len(messages) == 1
    assert not any(name in text for text in messages for name in ("ada", "nobody"))
    if holds_the_action:
        assert messages == {admin_only_message(Action.MANAGE_TOKEN)}


def test_an_administrator_still_issues_with_a_token(session: Session) -> None:
    """An administrator keeps today's rule, which the CLI and the bootstrap rely on."""
    ada = _person(session, "ada", admin=True)
    _person(session, "bob")
    service = PatService(session, _auditing(session))
    service.issue(ada, "bob", name="for-bob")
    service.issue(ada, "ada", name="for-me")
    assert len(_tokens_of(session, ada)) == 1


def test_may_manage_tokens(session: Session) -> None:
    """Only an administrator's personal credential, or the bootstrap, may manage tokens."""
    ada = _person(session, "ada", admin=True)
    bob = _person(session, "bob")
    authz = _auditing(session)
    assert may_manage_tokens(session, authz, ada)
    assert may_manage_tokens(session, AllowAllAuthorization(), bob)
    assert not may_manage_tokens(session, authz, bob)
    assert not may_manage_tokens(session, authz, _task_ref(ada))
    assert _denials(session) == []


def test_a_self_made_token_stops_when_its_owner_is_deactivated(session: Session) -> None:
    """A token a person made for themselves ends with their account."""
    bob = _person(session, "bob")
    service = PatService(session, _auditing(session))
    issued = service.issue(_in_browser(bob, touched_minutes_ago=1), "bob", name="laptop")
    parsed = parse_token(issued.token, "lakana_pat")
    assert parsed is not None
    session.execute(select(Principal).where(Principal.name == "bob")).scalar_one().is_active = False
    session.commit()
    with pytest.raises(AuthenticationError):
        service.verify(*parsed)


def _stamp(
    session: Session, ref: PrincipalRef, name: str, *, minutes_ago: int, **changes: datetime
) -> str:
    """Issue a token for `ref`, then move its creation time and set other columns.

    Parameters
    ----------
    session
        Database session.
    ref
        The owner.
    name
        The token's label.
    minutes_ago
        How long ago it was created.
    **changes
        Other columns to set (`revoked_at`, `expires_at`).

    Returns
    -------
    str
        The token's key id.
    """
    issued = PatService(session, AllowAllAuthorization()).issue(ref, ref.name, name=name)
    row = session.execute(
        select(PersonalAccessToken).where(PersonalAccessToken.key_id == issued.key_id)
    ).scalar_one()
    row.created_at = datetime.now(UTC) - timedelta(minutes=minutes_ago)
    for column, value in changes.items():
        setattr(row, column, value)
    session.commit()
    return issued.key_id


def test_list_all_pages_every_live_token_once_newest_first(session: Session) -> None:
    """Five tokens over three owners, one revoked and one expired: three live ones, once each."""
    ada = _person(session, "ada", admin=True)
    bob = _person(session, "bob")
    cy = _person(session, "cy")
    now = datetime.now(UTC)
    oldest = _stamp(session, ada, "a", minutes_ago=50)
    _stamp(session, bob, "revoked", minutes_ago=40, revoked_at=now)
    newest = _stamp(session, cy, "c", minutes_ago=10)
    _stamp(session, bob, "expired", minutes_ago=30, expires_at=now - timedelta(minutes=1))
    middle = _stamp(session, bob, "b", minutes_ago=20)
    service = PatService(session, _auditing(session))

    first = service.list_all(ada, limit=2)
    assert first.next_cursor is not None
    second = service.list_all(ada, limit=2, cursor=first.next_cursor)

    seen = [(listed.token.key_id, listed.owner) for listed in (*first.items, *second.items)]
    assert seen == [(newest, "cy"), (middle, "bob"), (oldest, "ada")]
    assert all(isinstance(listed, ListedPat) for listed in first.items)
    assert second.next_cursor is None
    with pytest.raises(ValidationError):
        service.list_all(ada, cursor=encode_cursor("grants", now, uuid.uuid4()))


def test_list_all_filters_by_owner_and_404s_an_unknown_one(session: Session) -> None:
    """`owner` keeps one person's live tokens; a name nobody has is not found."""
    ada = _person(session, "ada", admin=True)
    bob = _person(session, "bob")
    _stamp(session, ada, "a", minutes_ago=5)
    mine = _stamp(session, bob, "b", minutes_ago=4)
    service = PatService(session, _auditing(session))

    assert [listed.token.key_id for listed in service.list_all(ada, owner="bob").items] == [mine]
    with pytest.raises(NotFoundError):
        service.list_all(ada, owner="nobody")


def test_list_all_is_for_an_administrator_only(session: Session) -> None:
    """A person, and the administrator's own task token, are refused."""
    ada = _person(session, "ada", admin=True)
    bob = _person(session, "bob")
    service = PatService(session, _auditing(session))
    for ref in (bob, _task_ref(ada)):
        with pytest.raises(PermissionDenied):
            service.list_all(ref)


def test_list_returns_each_token_with_its_owner(session: Session) -> None:
    """`list` answers `ListedPat` items carrying the owner's name."""
    bob = _person(session, "bob")
    _stamp(session, bob, "laptop", minutes_ago=1)
    [listed] = PatService(session, _auditing(session)).list(bob, "bob")
    assert isinstance(listed, ListedPat)
    assert listed.owner == "bob"
    assert listed.token.name == "laptop"


# -- the provider window of a linked person's tokens (#32, PR 2) --------------------------------


def _linked_with_token(session: Session, *, signed_in_ago: timedelta) -> tuple[Principal, str, str]:
    """Make a person linked to the provider, with a token, who signed in there a while ago.

    Parameters
    ----------
    session
        Database session.
    signed_in_ago
        How long ago their last provider sign-in was.

    Returns
    -------
    tuple of (Principal, str, str)
        The person, and their token's key id and secret.
    """
    carol = _add_principal(session, "carol")
    issued = PatService(session, AllowAllAuthorization()).issue(
        PrincipalRef(id=carol.id, name="carol", type=PrincipalType.USER), "carol", name="laptop"
    )
    carol.oidc_issuer, carol.oidc_subject = "https://idp.example.com", "carol"
    carol.last_provider_sign_in_at = datetime.now(UTC) - signed_in_ago
    session.commit()
    parsed = parse_token(issued.token, "lakana_pat")
    assert parsed is not None
    return carol, *parsed


def test_token_outside_the_window_is_401_and_not_revoked(session: Session) -> None:
    _, key_id, secret = _linked_with_token(session, signed_in_ago=timedelta(days=30, seconds=1))
    with pytest.raises(AuthenticationError) as refused:
        PatService(session, AllowAllAuthorization()).verify(key_id, secret)
    assert str(refused.value) == TOKEN_WINDOW_MESSAGE.format(days=30)
    assert "Sign in to Lakana in the browser" in str(refused.value)
    pat = session.execute(
        select(PersonalAccessToken).where(PersonalAccessToken.key_id == key_id)
    ).scalar_one()
    assert pat.revoked_at is None and pat.last_used_at is None


def test_token_inside_the_window_works(session: Session) -> None:
    _, key_id, secret = _linked_with_token(session, signed_in_ago=timedelta(days=29))
    assert PatService(session, AllowAllAuthorization()).verify(key_id, secret).name == "carol"


def test_a_provider_sign_in_reopens_the_window(session: Session) -> None:
    carol, key_id, secret = _linked_with_token(session, signed_in_ago=timedelta(days=40))
    service = PatService(session, AllowAllAuthorization())
    with pytest.raises(AuthenticationError):
        service.verify(key_id, secret)
    carol.last_provider_sign_in_at = datetime.now(UTC)
    session.commit()
    assert service.verify(key_id, secret).name == "carol"


def test_window_change_applies_at_once(session: Session) -> None:
    _, key_id, secret = _linked_with_token(session, signed_in_ago=timedelta(days=8))
    service = PatService(session, AllowAllAuthorization())
    assert service.verify(key_id, secret).name == "carol"
    session.add(InstanceSetting(key=TOKEN_WINDOW_KEY, value=7, updated_at=datetime.now(UTC)))
    session.commit()
    with pytest.raises(AuthenticationError) as refused:
        service.verify(key_id, secret)
    assert "7 days" in str(refused.value)


def test_a_linked_person_who_never_signed_in_there_is_outside(session: Session) -> None:
    carol, key_id, secret = _linked_with_token(session, signed_in_ago=timedelta(0))
    carol.last_provider_sign_in_at = None
    session.commit()
    with pytest.raises(AuthenticationError):
        PatService(session, AllowAllAuthorization()).verify(key_id, secret)


@pytest.mark.usefixtures("named_environments")
def test_a_task_token_an_administrator_minted_ignores_the_window(session: Session) -> None:
    from lakana_core.bootstrap import ensure_bootstrap_admin_grant
    from lakana_core.identity.task_tokens import TaskTokenService

    carol, _, _ = _linked_with_token(session, signed_in_ago=timedelta(days=90))
    admin = _admin(session)
    ensure_bootstrap_admin_grant(session, admin, AllowAllAuthorization())
    minted = TaskTokenService(session, AllowAllAuthorization()).mint(
        admin, "carol", environment="dev", asset_scope=["gold.sales"], ttl_seconds=300
    )
    parsed = parse_token(minted.token, "lakana_task")
    assert parsed is not None
    scope = TaskTokenService(session, AllowAllAuthorization()).verify(*parsed)
    assert scope.principal.id == carol.id


def test_unlinked_person_has_no_window(session: Session) -> None:
    alice = _add_principal(session, "alice")
    assert token_window_ends_at(session, alice) is None
    alice.oidc_issuer, alice.oidc_subject = "https://idp.example.com", "alice"
    alice.last_provider_sign_in_at = datetime(2026, 11, 1, tzinfo=UTC)
    session.commit()
    assert token_window_ends_at(session, alice) == datetime(2026, 12, 1, tzinfo=UTC)


def test_list_all_sorts_by_every_column_a_missing_time_last(session: Session) -> None:
    """Owner and name from A; last used latest first; expiry soonest first; never last."""
    ada = _person(session, "ada", admin=True)
    bob = _person(session, "bob")
    cy = _person(session, "cy")
    now = datetime.now(UTC)
    a = _stamp(session, ada, "zeta", minutes_ago=50, last_used_at=now - timedelta(minutes=5))
    b = _stamp(session, bob, "Alpha", minutes_ago=20, expires_at=now + timedelta(days=2))
    c = _stamp(
        session,
        cy,
        "mid",
        minutes_ago=10,
        last_used_at=now - timedelta(minutes=1),
        expires_at=now + timedelta(days=1),
    )
    session.execute(
        update(PersonalAccessToken).where(PersonalAccessToken.key_id == b).values(last_used_at=None)
    )
    # A token that never ends, as one issued before the token policy (#517).
    session.execute(
        update(PersonalAccessToken).where(PersonalAccessToken.key_id == a).values(expires_at=None)
    )
    session.commit()
    service = PatService(session, _auditing(session))

    def walk(sort: str | None = None, order: str | None = None) -> list[str]:
        """Read every live token one a page.

        Parameters
        ----------
        sort
            The field.
        order
            The direction.

        Returns
        -------
        list of str
            The key ids in the order the pages gave them.
        """
        seen: list[str] = []
        cursor: str | None = None
        while True:
            page = service.list_all(ada, limit=1, cursor=cursor, sort=sort, order=order)
            seen.extend(listed.token.key_id for listed in page.items)
            if page.next_cursor is None:
                return seen
            cursor = page.next_cursor

    assert walk(sort="owner") == [a, b, c]
    assert walk(sort="name") == [b, c, a]
    assert walk(sort="last_used") == [c, a, b]
    assert walk(sort="last_used", order="asc") == [a, c, b]
    assert walk(sort="expires") == [c, b, a]
    assert walk(sort="expires", order="desc") == [b, c, a]
    assert walk(sort="created", order="asc") == [a, b, c]
    with pytest.raises(ValidationError, match="`sort` must be one of: created, expires, last_used"):
        service.list_all(ada, sort="secret")
