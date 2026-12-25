"""Tests for PrincipalService."""

import uuid
from dataclasses import replace
from typing import Any, cast

import pytest
from core_test_helpers import ActionAllowList, _RecordThenDeny
from sqlalchemy import select
from sqlalchemy.orm import Session

from lakana_core.audit.authorization import AuditingAuthorization
from lakana_core.audit.denial_limiter import DenialAuditLimiter
from lakana_core.auth import Action, AllowAllAuthorization, PrincipalRef, Securable, SecurableKind
from lakana_core.errors import (
    AlreadyExistsError,
    ConflictError,
    NotFoundError,
    PermissionDenied,
    ValidationError,
)
from lakana_core.grants.authorization import GrantAuthorization
from lakana_core.grants.roles import Role
from lakana_core.grants.service import GrantService
from lakana_core.identity.groups import GroupService
from lakana_core.identity.principals import PrincipalService
from lakana_core.identity.sessions import SessionService
from lakana_core.models import AuditEvent, AuditEventType, BrowserSession, Principal, PrincipalType


def _admin(session: Session) -> PrincipalRef:
    """Build an acting principal for tests that don't care who it is, persisted.

    `PrincipalService.create_principal`/`deactivate_principal` now record an
    `AuditEvent` in the same transaction, and
    `AuditEvent.principal_id` is a foreign key onto `principals.id` — the
    acting principal must exist as a real row, not just a bare
    `PrincipalRef`, or that insert fails its foreign key. `Grant.granted_by`
    has the same requirement for `GrantService` calls.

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


def test_create_principal_persists_and_returns_it(session: Session) -> None:
    """A created principal is active by default and reloadable by name."""
    service = PrincipalService(session, AllowAllAuthorization())
    created = service.create_principal(
        _admin(session), name="ci-bot", type=PrincipalType.SERVICE_ACCOUNT
    )
    assert created.is_active is True

    fetched = service.get_principal_by_name(_admin(session), "ci-bot")
    assert fetched.id == created.id


def test_create_principal_rejects_a_duplicate_name(session: Session) -> None:
    """The unique name constraint is enforced at the service layer, not just the DB."""
    service = PrincipalService(session, AllowAllAuthorization())
    service.create_principal(_admin(session), name="ci-bot", type=PrincipalType.SERVICE_ACCOUNT)
    with pytest.raises(AlreadyExistsError):
        service.create_principal(_admin(session), name="ci-bot", type=PrincipalType.SERVICE_ACCOUNT)


def test_get_principal_by_name_raises_when_missing(session: Session) -> None:
    """Looking up a name nobody created is a NotFoundError, not None."""
    service = PrincipalService(session, AllowAllAuthorization())
    with pytest.raises(NotFoundError):
        service.get_principal_by_name(_admin(session), "nobody")


def test_deactivate_principal_sets_is_active_false(session: Session) -> None:
    """Deactivation flips the flag without deleting the row."""
    service = PrincipalService(session, AllowAllAuthorization())
    service.create_principal(_admin(session), name="ci-bot", type=PrincipalType.SERVICE_ACCOUNT)

    service.deactivate_principal(_admin(session), "ci-bot")

    fetched = service.get_principal_by_name(_admin(session), "ci-bot")
    assert fetched.is_active is False


def test_deactivation_ends_every_session_of_the_person_at_once(session: Session) -> None:
    """The sessions end in the deactivation's own commit, each audited with the reason."""
    admin = _admin(session)
    principals = PrincipalService(session, AllowAllAuthorization())
    alice = principals.create_principal(admin, name="alice", type=PrincipalType.USER)
    sessions = SessionService(session, AllowAllAuthorization())
    for _ in range(2):
        sessions.start(
            alice.id, via="passkey", replacing=None, peer="1.2.3.4", user_agent="t", touched=True
        )
    session.commit()

    principals.deactivate_principal(admin, "alice")

    rows = session.execute(select(BrowserSession)).scalars().all()
    assert [(r.ended_at is not None, r.end_reason) for r in rows] == [(True, "deactivated")] * 2
    ended = session.execute(
        select(AuditEvent).where(AuditEvent.event_type == AuditEventType.SESSION_ENDED)
    ).scalars()
    assert sorted(e.detail["reason"] for e in ended) == ["deactivated", "deactivated"]


def test_deactivation_that_is_refused_ends_no_session(session: Session) -> None:
    """The lockout guard runs first: a refused deactivation leaves the sessions open."""
    admin = _admin(session)
    principals = PrincipalService(session, AllowAllAuthorization())
    grants = GrantService(session, AllowAllAuthorization())
    root = principals.create_principal(admin, name="root", type=PrincipalType.USER)
    grants.grant(admin, principal="root", role=Role.ADMIN, kind=SecurableKind.INSTANCE)
    SessionService(session, AllowAllAuthorization()).start(
        root.id, via="passkey", replacing=None, peer="1.2.3.4", user_agent="t", touched=True
    )
    session.commit()

    with pytest.raises(ConflictError):
        principals.deactivate_principal(admin, "root")

    session.rollback()
    assert session.execute(select(BrowserSession.ended_at)).scalar_one() is None


def test_list_principals_returns_every_principal(session: Session) -> None:
    """Unfiltered at M3a, matching Constraint 9's carry-forward for list endpoints."""
    admin = _admin(session)
    service = PrincipalService(session, AllowAllAuthorization())
    service.create_principal(admin, name="ci-bot", type=PrincipalType.SERVICE_ACCOUNT)
    service.create_principal(admin, name="alice", type=PrincipalType.USER)
    names = {p.name for p in service.list_principals(admin).items}
    assert names == {admin.name, "ci-bot", "alice"}


def test_create_principal_authorizes_manage_principal_on_the_instance(session: Session) -> None:
    """The call site exists and checks the right action, even though nothing enforces it yet."""
    denier = _RecordThenDeny()
    service = PrincipalService(session, denier)
    with pytest.raises(Exception):  # ruff: ignore[assert-raises-exception-or-base-exception], PermissionDenied re-raised by the stub
        service.create_principal(_admin(session), name="ci-bot", type=PrincipalType.SERVICE_ACCOUNT)
    assert denier.seen == (Action.MANAGE_PRINCIPAL, Securable.instance_scope())


def test_deactivating_the_last_admin_is_refused(session: Session) -> None:
    """Deactivating the sole active instance admin is a ConflictError."""
    admin = _admin(session)
    principals = PrincipalService(session, AllowAllAuthorization())
    grants = GrantService(session, AllowAllAuthorization())
    principals.create_principal(admin, name="root", type=PrincipalType.SERVICE_ACCOUNT)
    grants.grant(admin, principal="root", role=Role.ADMIN, kind=SecurableKind.INSTANCE)

    with pytest.raises(ConflictError):
        principals.deactivate_principal(admin, "root")


def test_deactivating_a_non_admin_is_unaffected_by_the_lockout_guard(session: Session) -> None:
    """The lockout guard only cares about admins; deactivating anyone else is unaffected."""
    admin = _admin(session)
    principals = PrincipalService(session, AllowAllAuthorization())
    principals.create_principal(admin, name="alice", type=PrincipalType.SERVICE_ACCOUNT)

    principals.deactivate_principal(admin, "alice")  # does not raise

    assert principals.get_principal_by_name(admin, "alice").is_active is False


def test_a_person_sets_and_resets_their_own_language(session: Session) -> None:
    """The tag is stored canonically, `None` removes it and a non-tag is refused."""
    me = _admin(session)
    service = PrincipalService(session, AllowAllAuthorization())
    assert service.set_own_language(me, "FR-ch") == "fr-CH"
    assert session.get_one(Principal, me.id).language == "fr-CH"
    assert service.set_own_language(me, None) is None
    assert session.get_one(Principal, me.id).language is None
    with pytest.raises(
        ValidationError, match="language: `French` is not a language tag Lakana takes"
    ):
        service.set_own_language(me, "French")


def test_a_task_or_ci_token_may_not_set_a_language(session: Session) -> None:
    """A task-scoped caller is refused with the token to use instead."""
    me = _admin(session)
    service = PrincipalService(session, AllowAllAuthorization())
    for scoped in (
        replace(me, task_scope=cast("Any", object())),
        replace(me, ci_scope=cast("Any", object())),
    ):
        with pytest.raises(
            PermissionDenied, match="a task or CI token cannot change its principal's profile"
        ):
            service.set_own_language(scoped, "fr")
    assert session.get_one(Principal, me.id).language is None


def test_a_principal_that_is_gone_cannot_set_a_language(session: Session) -> None:
    """A caller whose row no longer exists is told so."""
    ghost = PrincipalRef(id=uuid.uuid4(), name="ghost", type=PrincipalType.USER)
    with pytest.raises(NotFoundError, match="Your principal no longer exists"):
        PrincipalService(session, AllowAllAuthorization()).set_own_language(ghost, "fr")


def test_held_admin_of_names_current_and_former_administrators(session: Session) -> None:
    """ADMIN now or ever (directly or through a group) is held; a revoked ADMIN stays held."""
    admin = _admin(session)
    principals = PrincipalService(session, AllowAllAuthorization())
    grants = GrantService(session, AllowAllAuthorization())
    for name in ("now", "once", "never", "member"):
        principals.create_principal(admin, name=name, type=PrincipalType.USER)
    grants.grant(admin, principal="now", role=Role.ADMIN, kind=SecurableKind.INSTANCE)
    once = grants.grant(admin, principal="once", role=Role.ADMIN, kind=SecurableKind.INSTANCE)
    grants.revoke(admin, once.id)
    group = GroupService(session, AllowAllAuthorization())
    group.create_group(admin, name="admins")
    group.add_member(admin, "admins", "member")
    grants.grant(admin, group="admins", role=Role.ADMIN, kind=SecurableKind.INSTANCE)
    rows = principals.list_principals(admin).items
    held = principals.held_admin_of(admin, rows)
    assert held is not None
    assert {row.name: held[row.id] for row in rows if row.name != admin.name} == {
        "now": True,
        "once": True,
        "never": False,
        "member": True,
    }


def test_held_admin_of_a_principal_marked_before_the_flag_counts(session: Session) -> None:
    """ADMIN that covers a person whose flag is not set (made before it existed) still counts."""
    admin = _admin(session)
    principals = PrincipalService(session, AllowAllAuthorization())
    grants = GrantService(session, AllowAllAuthorization())
    row = principals.create_principal(admin, name="old", type=PrincipalType.USER)
    grants.grant(admin, principal="old", role=Role.ADMIN, kind=SecurableKind.INSTANCE)
    row.held_admin = False
    session.commit()
    held = principals.held_admin_of(admin, [row])
    assert held == {row.id: True}


def test_held_admin_of_is_none_for_a_caller_who_is_not_an_administrator(session: Session) -> None:
    """Someone who may manage principals but is no administrator does not learn who is one."""
    admin = _admin(session)
    setup = PrincipalService(session, AllowAllAuthorization())
    clerk = setup.create_principal(admin, name="clerk", type=PrincipalType.USER)
    GrantService(session, AllowAllAuthorization()).grant(
        admin, principal="clerk", action=Action.MANAGE_PRINCIPAL, kind=SecurableKind.INSTANCE
    )
    as_clerk = PrincipalRef(id=clerk.id, name=clerk.name, type=clerk.type)
    service = PrincipalService(session, GrantAuthorization(session))
    rows = service.list_principals(as_clerk).items
    assert service.held_admin_of(as_clerk, rows) is None


def test_list_principals_sorts_by_name_by_state_and_oldest_first(session: Session) -> None:
    """Names in any letter case; the active first; every sort pages without a gap or a repeat."""
    admin = _admin(session)
    service = PrincipalService(session, AllowAllAuthorization())
    for name in ("Carol", "alice", "bob"):
        service.create_principal(admin, name=name, type=PrincipalType.USER)
    service.deactivate_principal(admin, "alice")

    def walk(**sort: str) -> list[str]:
        """Read every page, one principal a page.

        Parameters
        ----------
        **sort
            `sort` and `order`.

        Returns
        -------
        list of str
            The names in the order the pages gave them.
        """
        seen: list[str] = []
        cursor = None
        while True:
            page = service.list_principals(admin, limit=1, cursor=cursor, **sort)
            seen += [p.name for p in page.items]
            cursor = page.next_cursor
            if cursor is None:
                return seen

    assert walk(sort="name") == [admin.name, "alice", "bob", "Carol"]
    assert walk(sort="name", order="desc") == ["Carol", "bob", "alice", admin.name]
    assert walk(sort="status") == [admin.name, "bob", "Carol", "alice"]
    assert walk(sort="status", order="desc") == ["alice", admin.name, "bob", "Carol"]
    oldest = walk(sort="created", order="asc")
    assert oldest[0] == admin.name and sorted(oldest) == sorted(walk())
    with pytest.raises(ValidationError, match="`sort` must be one of: created, name, status"):
        service.list_principals(admin, sort="type")


@pytest.mark.parametrize("through_group", [False, True], ids=["directly", "through a group"])
def test_only_an_administrator_deactivates_an_administrator(
    session: Session, through_group: bool
) -> None:
    """A holder of `MANAGE_PRINCIPAL` is refused while the account is an administrator's."""
    root, target = _admin(session), "ada"
    service = PrincipalService(session, AllowAllAuthorization())
    service.create_principal(root, name=target, type=PrincipalType.USER)
    service.create_principal(root, name="tom", type=PrincipalType.USER)
    grants, groups = (
        GrantService(session, AllowAllAuthorization()),
        GroupService(session, AllowAllAuthorization()),
    )
    if through_group:
        groups.create_group(root, name="admins")
        groups.add_member(root, "admins", target)
    grant = grants.grant(
        root,
        principal=None if through_group else target,
        group="admins" if through_group else None,
        role=Role.ADMIN,
        kind=SecurableKind.INSTANCE,
    )
    manager = _admin(session)
    limited = PrincipalService(
        session,
        AuditingAuthorization(
            ActionAllowList(Action.MANAGE_PRINCIPAL), session, DenialAuditLimiter(per_minute=60)
        ),
    )

    with pytest.raises(PermissionDenied) as refused:
        limited.deactivate_principal(manager, target)
    assert refused.value.code == "admin_deactivation_needs_admin"
    session.expire_all()
    assert service.get_principal_by_name(root, target).is_active
    denied = session.scalars(
        select(AuditEvent).where(AuditEvent.event_type == AuditEventType.AUTHORIZATION_DENIED)
    ).one()
    assert denied.detail == {
        "action": "MANAGE_PRINCIPAL",
        "reason": "admin_deactivation_needs_admin",
    }
    # Anyone who is not an administrator is theirs to deactivate, as before.
    limited.deactivate_principal(manager, "tom")
    grants.grant(root, principal=manager.name, role=Role.ADMIN, kind=SecurableKind.INSTANCE)
    grants.revoke(root, grant.id)
    limited.deactivate_principal(manager, target)
    assert not service.get_principal_by_name(root, target).is_active
