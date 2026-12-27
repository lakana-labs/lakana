"""Whoever a row filter or column mask applies to needs the `ADMIN` role to take it away."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import TypedDict

import pytest
from core_test_helpers import (
    ActionAllowList,
    FakeColumnCatalog,
    _prepared_catalog,
    copied_catalog,
    ensure_table,
)
from sqlalchemy import select, text, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from lakana_core.audit.authorization import AuditingAuthorization
from lakana_core.audit.denial_limiter import DenialAuditLimiter
from lakana_core.auth import Action, AllowAllAuthorization, PrincipalRef, SecurableKind, TaskScope
from lakana_core.catalog import service as service_module
from lakana_core.catalog.retention import check_days
from lakana_core.config import DatabaseConfig
from lakana_core.db import create_engine, db_now
from lakana_core.errors import ConflictError, LakanaError, PermissionDenied
from lakana_core.grants.revocation import RevokedPolicy
from lakana_core.grants.roles import Role
from lakana_core.identifiers import NamespacePath, TableRef
from lakana_core.models import (
    AuditEvent,
    AuditEventType,
    ColumnMask,
    Environment,
    Grant,
    Group,
    GroupMembership,
    Principal,
    PrincipalType,
    RowFilter,
    Table,
    TableLocation,
    TableLocationState,
)
from lakana_core.policy import shown as shown_module
from lakana_core.policy.column_masks import ColumnMaskService
from lakana_core.policy.field_binding import BY_NAME
from lakana_core.policy.own import refuse_dropping_own_policy
from lakana_core.policy.resolver import PolicyResolver
from lakana_core.policy.row_filters import RowFilterService


class _Target(TypedDict):
    """The table arguments of a new policy."""

    environment: str
    namespace: str
    table: str


class _Subject(TypedDict, total=False):
    """Whom a new policy is for: exactly one of the two."""

    principal: str
    group: str


_ON: _Target = {"environment": "dev", "namespace": "gold", "table": "customers"}
_GOLD = NamespacePath.from_parts(["gold"])
_REF = TableRef("dev", _GOLD, "customers")


def _person(session: Session, name: str) -> PrincipalRef:
    """Persist a person without any grant.

    Parameters
    ----------
    session
        Database session.
    name
        Their name.

    Returns
    -------
    PrincipalRef
        The person.
    """
    ref = PrincipalRef(id=uuid.uuid4(), name=name, type=PrincipalType.USER)
    session.add(Principal(id=ref.id, type=ref.type, name=name, is_active=True))
    session.commit()
    return ref


def _in_group(session: Session, name: str, member: PrincipalRef) -> None:
    """Create a group with one member.

    Parameters
    ----------
    session
        Database session.
    name
        The group's name.
    member
        Its member.
    """
    group = Group(id=uuid.uuid4(), name=name)
    session.add(group)
    session.flush()
    session.add(GroupMembership(group_id=group.id, principal_id=member.id))
    session.commit()


def _make_admin(session: Session, person: PrincipalRef) -> None:
    """Give a person the `ADMIN` role on the instance.

    Parameters
    ----------
    session
        Database session.
    person
        The person.
    """
    session.add(
        Grant(
            id=uuid.uuid4(),
            principal_id=person.id,
            kind=SecurableKind.INSTANCE,
            role=Role.ADMIN,
            granted_by=person.id,
            granted_at=datetime.now(UTC),
        )
    )
    session.commit()


def _authz(session: Session, *actions: Action) -> AuditingAuthorization:
    """Permit some actions and record every refusal.

    Parameters
    ----------
    session
        Database session.
    *actions
        The permitted actions.

    Returns
    -------
    AuditingAuthorization
        The authorization.
    """
    return AuditingAuthorization(
        ActionAllowList(*actions), session, DenialAuditLimiter(per_minute=60)
    )


def _services(session: Session) -> tuple[RowFilterService, ColumnMaskService]:
    """Build both policy services for a holder of `MANAGE_POLICY` alone.

    Parameters
    ----------
    session
        Database session.

    Returns
    -------
    tuple
        The row filter and the column mask service.
    """
    authz, columns = _authz(session, Action.MANAGE_POLICY), FakeColumnCatalog()
    return RowFilterService(session, authz, columns), ColumnMaskService(session, authz, columns)


def _denials(session: Session) -> list[object]:
    """List the reasons of the recorded refusals.

    Parameters
    ----------
    session
        Database session.

    Returns
    -------
    list
        One reason per refusal.
    """
    return [
        (event.detail or {}).get("reason")
        for event in session.scalars(
            select(AuditEvent).where(AuditEvent.event_type == AuditEventType.AUTHORIZATION_DENIED)
        )
    ]


def _denied_on(session: Session) -> list[tuple[str | None, str | None, str | None]]:
    """List what the recorded refusals were about.

    Parameters
    ----------
    session
        Database session.

    Returns
    -------
    list
        The environment, namespace and table of each refusal.
    """
    return [
        (event.securable_environment, event.securable_namespace, event.securable_table)
        for event in session.scalars(
            select(AuditEvent).where(AuditEvent.event_type == AuditEventType.AUTHORIZATION_DENIED)
        )
    ]


@pytest.mark.parametrize("through_group", [False, True], ids=["directly", "through a group"])
def test_a_policy_manager_cannot_remove_a_mask_that_applies_to_them(
    session: Session, through_group: bool
) -> None:
    """Neither a mask nor a filter, whoever made it: the policy stays, and the refusal is kept.

    The refusal names the kind of policy, and its audit row the table.
    """
    ensure_table(session, "dev", "gold", "customers")
    maya = _person(session, "maya")
    _in_group(session, "analysts", maya)
    subject: _Subject = {"group": "analysts"} if through_group else {"principal": "maya"}
    filters, masks = _services(session)
    mask = masks.create(maya, **_ON, **subject, column="email", expression="'***'")
    row_filter = filters.create(maya, **_ON, **subject, expression="region = 'EU'")

    for kind, revoke in (
        ("column mask", lambda: masks.revoke(maya, mask.id)),
        ("row filter", lambda: filters.revoke(maya, row_filter.id)),
    ):
        with pytest.raises(PermissionDenied, match=f"^This {kind} applies to you, so") as refused:
            revoke()
        assert refused.value.code == "policy_applies_to_you"
    session.expire_all()
    assert (mask.revoked_at, row_filter.revoked_at) == (None, None)
    assert _denials(session) == ["policy_applies_to_you"] * 2
    assert _denied_on(session) == [("dev", "gold", "customers")] * 2


def test_replacing_a_mask_that_applies_to_you_leaves_the_old_one_in_force(
    session: Session,
) -> None:
    """There is no edit: a policy is replaced by a new one and a revocation, which is refused."""
    ensure_table(session, "dev", "gold", "customers")
    maya = _person(session, "maya")
    _, masks = _services(session)
    old = masks.create(maya, **_ON, principal="maya", column="email", expression="'***'")
    masks.create(maya, **_ON, principal="maya", column="email", expression="email")
    with pytest.raises(PermissionDenied):
        masks.revoke(maya, old.id)
    session.refresh(old)
    assert old.revoked_at is None


def test_a_policy_manager_still_removes_a_policy_of_others(session: Session) -> None:
    """A mask of someone else, or of a group they are not in, is theirs to manage as before."""
    ensure_table(session, "dev", "gold", "customers")
    maya, tom = _person(session, "maya"), _person(session, "tom")
    _in_group(session, "sales", tom)
    _, masks = _services(session)
    others: tuple[_Subject, ...] = ({"principal": "tom"}, {"group": "sales"})
    for subject in others:
        mask = masks.create(maya, **_ON, **subject, column="email", expression="'***'")
        masks.revoke(maya, mask.id)
        assert mask.revoked_at is not None


def test_an_administrator_removes_a_mask_that_applies_to_them(session: Session) -> None:
    """The role on the instance is what the refusal asks for."""
    ensure_table(session, "dev", "gold", "customers")
    maya = _person(session, "maya")
    _make_admin(session, maya)
    _, masks = _services(session)
    mask = masks.create(maya, **_ON, principal="maya", column="email", expression="'***'")
    masks.revoke(maya, mask.id)
    assert mask.revoked_at is not None


def test_a_policy_that_cannot_be_read_any_more_is_still_yours(session: Session) -> None:
    """A policy without a table or with a broken text is judged by whom it names, not skipped."""
    environment_id, table_id = ensure_table(session, "dev", "gold", "customers")
    maya = _person(session, "maya")
    _, masks = _services(session)
    mask = masks.create(maya, **_ON, principal="maya", column="email", expression="'***'")
    assert (mask.environment_id, mask.table_id) == (environment_id, table_id)
    mask.table_id, mask.binding, mask.expression = None, "unknown", "((("
    session.commit()
    with pytest.raises(PermissionDenied, match="applies to you"):
        masks.revoke(maya, mask.id)


@pytest.mark.parametrize("binding", ["field ids", "names"])
def test_a_new_policy_for_yourself_may_not_read_a_column_masked_for_you(
    session: Session, binding: str
) -> None:
    """Adding stays allowed, unless the new policy reads what another one hides from its maker."""
    ensure_table(session, "dev", "gold", "customers")
    maya = _person(session, "maya")
    _person(session, "tom")
    authz = _authz(session, Action.MANAGE_POLICY)
    columns = FakeColumnCatalog(
        schema_id=1, file_format=None if binding == "field ids" else "parquet"
    )
    filters = RowFilterService(session, authz, columns)
    masks = ColumnMaskService(session, authz, columns)
    masks.create(maya, **_ON, principal="maya", column="email", expression="'***'")

    for kind, create in (
        (
            "column mask",
            lambda: masks.create(
                maya, **_ON, principal="maya", column="region", expression="substr(EMAIL, 1, 3)"
            ),
        ),
        (
            "row filter",
            lambda: filters.create(maya, **_ON, principal="maya", expression="email = 'a'"),
        ),
    ):
        with pytest.raises(PermissionDenied, match=f"^This {kind} applies to you and") as refused:
            create()
        assert refused.value.code == "policy_reads_masked_column"
    assert len(session.scalars(select(ColumnMask)).all()) == 1
    assert session.scalars(select(RowFilter)).all() == []
    assert _denials(session) == ["policy_reads_masked_column"] * 2
    assert _denied_on(session) == [("dev", "gold", "customers")] * 2

    # A second mask on the same column hides more; other columns and other people are free.
    masks.create(maya, **_ON, principal="maya", column="email", expression="substr(email, 1, 1)")
    filters.create(maya, **_ON, principal="maya", expression="region = 'EU'")
    filters.create(maya, **_ON, principal="tom", expression="email = 'a'")


def test_a_new_policy_for_your_group_may_not_read_a_column_masked_for_you(
    session: Session,
) -> None:
    """A group's policy applies to its maker when they are in the group, and only then."""
    ensure_table(session, "dev", "gold", "customers")
    maya, tom = _person(session, "maya"), _person(session, "tom")
    _in_group(session, "analysts", maya)
    _in_group(session, "sales", tom)
    filters, masks = _services(session)
    masks.create(maya, **_ON, principal="maya", column="email", expression="'***'")
    for create in (
        lambda: masks.create(maya, **_ON, group="analysts", column="region", expression="email"),
        lambda: filters.create(maya, **_ON, group="analysts", expression="email = 'a'"),
    ):
        with pytest.raises(PermissionDenied) as refused:
            create()
        assert refused.value.code == "policy_reads_masked_column"

    masks.create(maya, **_ON, group="sales", column="region", expression="email")
    filters.create(maya, **_ON, group="sales", expression="email = 'a'")


def test_a_masked_column_stays_masked_for_a_new_policy_after_a_rename(session: Session) -> None:
    """The mask follows the column's field id, so its new name opens nothing."""
    ensure_table(session, "dev", "gold", "customers")
    maya = _person(session, "maya")
    authz = _authz(session, Action.MANAGE_POLICY)
    columns = FakeColumnCatalog(names=["email", "region"], schema_id=1)
    filters = RowFilterService(session, authz, columns)
    masks = ColumnMaskService(session, authz, columns)
    masks.create(maya, **_ON, principal="maya", column="email", expression="'***'")

    columns.names = ["contact", "email"]  # the masked column, and another that took its name
    columns.field_ids = {"contact": 1, "email": 3}
    with pytest.raises(PermissionDenied) as refused:
        filters.create(maya, **_ON, principal="maya", expression="contact = 'a'")
    assert refused.value.code == "policy_reads_masked_column"
    filters.create(maya, **_ON, principal="maya", expression="email = 'a'")


def test_the_masks_of_the_checked_table_decide_when_it_is_renamed_meanwhile(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The table is known by its id: its old name, asked again, would find no mask."""
    ensure_table(session, "dev", "gold", "customers")
    maya = _person(session, "maya")
    _masked_table(session, maya)

    def renamed_before_the_lock(session: Session, _: object) -> None:
        session.execute(update(Table).values(name="clients"))

    monkeypatch.setattr(shown_module, "lock_policy_tables", renamed_before_the_lock)
    filters, _ = _services(session)
    with pytest.raises(PermissionDenied) as refused:
        filters.create(maya, **_ON, principal="maya", expression="email = 'a'")
    assert refused.value.code == "policy_reads_masked_column"


def test_a_new_policy_waits_for_an_administrator_when_a_present_one_cannot_be_read(
    session: Session,
) -> None:
    """What the unreadable policy hides is not known, so the new one may read a hidden column."""
    ensure_table(session, "dev", "gold", "customers")
    maya = _person(session, "maya")
    _masked_table(session, maya).binding = "unknown"
    session.commit()
    filters, _ = _services(session)
    with pytest.raises(PermissionDenied) as refused:
        filters.create(maya, **_ON, principal="maya", expression="region = 'EU'")
    assert refused.value.code == "policy_reads_masked_column"


def _masked_table(session: Session, person: PrincipalRef) -> ColumnMask:
    """Mask a column of `gold.customers` for a person.

    Parameters
    ----------
    session
        Database session.
    person
        Whom the mask applies to.

    Returns
    -------
    ColumnMask
        The mask.
    """
    environment_id, table_id = ensure_table(session, "dev", "gold", "customers")
    mask = ColumnMask(
        id=uuid.uuid4(),
        principal_id=person.id,
        environment="dev",
        namespace="gold",
        table="customers",
        environment_id=environment_id,
        table_id=table_id,
        column="email",
        expression="'***'",
        binding=BY_NAME,
        created_by=person.id,
        created_at=datetime.now(UTC),
    )
    session.add(mask)
    session.commit()
    return mask


@pytest.mark.parametrize("as_task", [False, True], ids=["person", "task token"])
def test_dropping_a_table_needs_an_administrator_while_a_policy_on_it_applies_to_you(
    session: Session, tmp_path: Path, as_task: bool
) -> None:
    """A drop takes the table's policies with it, so it asks for the same role."""
    maya, tom = _person(session, "maya"), _person(session, "tom")
    catalog = _prepared_catalog(
        session, tmp_path, _authz(session, Action.DROP_TABLE), namespaces=[_GOLD], tables=[_REF]
    )
    mask = _masked_table(session, maya)
    caller = maya
    if as_task:
        _make_admin(session, maya)
        caller = replace(
            maya,
            task_scope=TaskScope(environment="dev", asset_scope=["gold.*"], token_id=uuid.uuid4()),
        )
    with pytest.raises(PermissionDenied, match="and dropping the table takes it away") as refused:
        catalog.drop_table(caller, _REF)
    assert refused.value.code == "policy_applies_to_you"
    session.expire_all()
    assert mask.revoked_at is None
    assert _denials(session) == ["policy_applies_to_you"]
    assert _denied_on(session) == [("dev", "gold", "customers")]

    catalog.drop_table(tom, _REF)
    assert session.scalars(select(Table)).all() == []


def test_deleting_an_environment_needs_an_administrator_while_a_policy_in_it_applies_to_you(
    session: Session, tmp_path: Path
) -> None:
    """Deleting the environment drops its tables, and their policies with them."""
    maya = _person(session, "maya")
    catalog = _prepared_catalog(
        session,
        tmp_path,
        _authz(session, Action.MANAGE_ENVIRONMENT),
        namespaces=[_GOLD],
        tables=[_REF],
    )
    _masked_table(session, maya)
    with pytest.raises(PermissionDenied) as refused:
        catalog.delete_environment(maya, "dev")
    assert refused.value.code == "policy_applies_to_you"
    assert _denied_on(session) == [("dev", None, None)]
    session.expire_all()
    env = session.scalars(select(Environment)).one()
    assert env.deleted_at is None
    _make_admin(session, maya)
    assert catalog.delete_environment(maya, "dev").deleted_at is not None


def test_a_table_without_a_policy_of_yours_is_dropped_whatever_applies_elsewhere(
    session: Session, tmp_path: Path
) -> None:
    """Neither a mask on another table nor a grant on this one stands in the way."""
    maya = _person(session, "maya")
    orders = TableRef("dev", _GOLD, "orders")
    catalog = _prepared_catalog(
        session,
        tmp_path,
        _authz(session, Action.DROP_TABLE),
        namespaces=[_GOLD],
        tables=[_REF, orders],
    )
    _masked_table(session, maya)
    table = session.scalars(select(Table).where(Table.name == "orders")).one()
    grant = Grant(
        id=uuid.uuid4(),
        principal_id=maya.id,
        kind=SecurableKind.TABLE,
        environment="dev",
        namespace="gold",
        table="orders",
        environment_id=session.scalars(select(Environment.id)).one(),
        table_id=table.id,
        role=Role.DATA_ENGINEER,
        granted_by=maya.id,
        granted_at=datetime.now(UTC),
    )
    session.add(grant)
    session.commit()

    catalog.drop_table(maya, orders)

    session.expire_all()
    assert grant.revoked_at is not None
    assert [table.name for table in session.scalars(select(Table))] == ["customers"]


@pytest.mark.parametrize("act", ["drop", "delete the environment"])
def test_a_drop_is_refused_before_it_changes_anything(
    session: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, act: str
) -> None:
    """The first look finds the policy by the table's or the environment's id, without the last."""
    maya = _person(session, "maya")
    authz = _authz(session, Action.DROP_TABLE, Action.MANAGE_ENVIRONMENT)
    catalog = _prepared_catalog(session, tmp_path, authz, namespaces=[_GOLD], tables=[_REF])
    _masked_table(session, maya)
    monkeypatch.setattr(PolicyResolver, "any_names", lambda *_: False)
    with pytest.raises(PermissionDenied) as refused:
        if act == "drop":
            catalog.drop_table(maya, _REF)
        else:
            catalog.delete_environment(maya, "dev")
    assert refused.value.code == "policy_applies_to_you"


@pytest.mark.parametrize("act", ["drop", "delete the environment"])
def test_a_mask_that_lands_after_the_first_look_still_stops_the_drop(
    session: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, act: str
) -> None:
    """The policies a drop really revokes decide, in the drop's own transaction."""
    maya = _person(session, "maya")
    catalog = _prepared_catalog(
        session,
        tmp_path,
        _authz(session, Action.DROP_TABLE, Action.MANAGE_ENVIRONMENT),
        namespaces=[_GOLD],
        tables=[_REF],
    )
    mask = _masked_table(session, maya)
    monkeypatch.setattr(PolicyResolver, "any_applies", lambda *_, **__: False)

    def run() -> None:
        if act == "drop":
            catalog.drop_table(maya, _REF)
        else:
            catalog.delete_environment(maya, "dev")

    with pytest.raises(PermissionDenied, match="Ask someone with the ADMIN role") as refused:
        run()
    assert refused.value.code == "policy_applies_to_you"
    session.expire_all()
    assert mask.revoked_at is None
    assert session.scalars(select(Environment)).one().deleted_at is None
    assert len(session.scalars(select(Table)).all()) == 1
    assert session.scalars(select(TableLocation.state)).all() == [TableLocationState.LIVE]
    assert _denials(session) == ["policy_applies_to_you"]
    assert _denied_on(session) == [
        ("dev", "gold", "customers") if act == "drop" else ("dev", None, None)
    ]

    _make_admin(session, maya)
    run()
    session.expire_all()
    assert mask.revoked_at is not None


def test_a_server_that_asks_for_no_role_asks_for_none_after_the_drop_either(
    session: Session,
) -> None:
    maya = _person(session, "maya")
    revoked = [RevokedPolicy("column_mask", uuid.uuid4(), maya.id, None)]
    refuse_dropping_own_policy(session, AllowAllAuthorization(), maya, _REF, revoked)
    with pytest.raises(PermissionDenied):
        refuse_dropping_own_policy(session, _authz(session), maya, _REF, revoked)


@pytest.mark.parametrize("binding", ["field ids", "names"])
@pytest.mark.parametrize("kind", ["row filter", "column mask"])
def test_a_mask_waits_for_the_policy_that_its_reader_made_for_themselves(
    session: Session, binding: str, kind: str
) -> None:
    """Both orders end the same: nobody's own policy reads a column that is masked for them."""
    ensure_table(session, "dev", "gold", "customers")
    maya, tom = _person(session, "maya"), _person(session, "tom")
    _in_group(session, "analysts", maya)
    authz = _authz(session, Action.MANAGE_POLICY)
    columns = FakeColumnCatalog(
        schema_id=1, file_format=None if binding == "field ids" else "parquet"
    )
    filters = RowFilterService(session, authz, columns)
    masks = ColumnMaskService(session, authz, columns)
    own = (
        filters.create(maya, **_ON, principal="maya", expression="EMAIL = 'a'")
        if kind == "row filter"
        else masks.create(maya, **_ON, principal="maya", column="region", expression="email")
    )
    subjects: tuple[_Subject, ...] = ({"principal": "maya"}, {"group": "analysts"})
    for subject in subjects:
        named = f"The {kind} {own.id} on this table reads 'email', and it applies to 'maya'"
        with pytest.raises(ConflictError, match=named) as refused:
            masks.create(tom, **_ON, **subject, column="email", expression="'***'")
        assert refused.value.code == "mask_read_by_policy"

    # Someone it does not apply to, and another column, are free; so is the mask afterwards.
    masks.create(tom, **_ON, principal="tom", column="email", expression="'***'")
    masks.create(tom, **_ON, principal="maya", column="region", expression="'***'")
    (filters if kind == "row filter" else masks).revoke(tom, own.id)
    masks.create(tom, **_ON, principal="maya", column="email", expression="'***'")


def test_a_mask_waits_for_an_own_policy_that_reads_the_column_under_an_older_name(
    session: Session,
) -> None:
    """The field id says which column a policy reads, whatever the columns are called now."""
    ensure_table(session, "dev", "gold", "customers")
    maya, tom = _person(session, "maya"), _person(session, "tom")
    authz = _authz(session, Action.MANAGE_POLICY)
    columns = FakeColumnCatalog(names=["email", "region"], schema_id=1)
    filters = RowFilterService(session, authz, columns)
    masks = ColumnMaskService(session, authz, columns)
    filters.create(maya, **_ON, principal="maya", expression="email = 'a'")

    columns.names = ["contact", "email"]
    columns.field_ids = {"contact": 1, "email": 3}
    with pytest.raises(ConflictError) as refused:
        masks.create(tom, **_ON, principal="maya", column="contact", expression="'***'")
    assert refused.value.code == "mask_read_by_policy"
    masks.create(tom, **_ON, principal="maya", column="email", expression="'***'")


def test_a_mask_waits_for_an_own_policy_stored_without_field_ids(session: Session) -> None:
    """A policy bound by name is compared by name, also with a mask that has a field id."""
    ensure_table(session, "dev", "gold", "customers")
    maya, tom = _person(session, "maya"), _person(session, "tom")
    authz = _authz(session, Action.MANAGE_POLICY)
    masks = ColumnMaskService(session, authz, FakeColumnCatalog(schema_id=1))
    by_name = RowFilterService(session, authz, FakeColumnCatalog(file_format="parquet"))
    by_name.create(maya, **_ON, principal="maya", expression="email = 'a'")
    with pytest.raises(ConflictError) as refused:
        masks.create(tom, **_ON, principal="maya", column="email", expression="'***'")
    assert refused.value.code == "mask_read_by_policy"


def test_a_mask_names_the_oldest_policy_in_its_way_on_its_own_table_only(
    session: Session,
) -> None:
    """The order is the time of creation, then the id, so every attempt names the same one."""
    ensure_table(session, "dev", "gold", "customers")
    ensure_table(session, "dev", "gold", "orders")
    maya, tom = _person(session, "maya"), _person(session, "tom")
    filters, masks = _services(session)
    elsewhere: _Target = {"environment": "dev", "namespace": "gold", "table": "orders"}
    filters.create(maya, **elsewhere, principal="maya", expression="email = 'a'")
    masks.create(tom, **_ON, principal="maya", column="region", expression="'***'")

    start = datetime(2026, 12, 1, tzinfo=UTC)
    # Stored in an order that is neither the one of time nor the one of the ids.
    for number, minute in ((3, 1), (2, 1), (1, 2), (4, 0)):
        made = filters.create(maya, **_ON, principal="maya", expression="email = 'a'")
        made.id, made.created_at = uuid.UUID(int=number), start + timedelta(minutes=minute)
        session.commit()
    for number in (4, 2, 3, 1):
        with pytest.raises(ConflictError, match=str(uuid.UUID(int=number))):
            masks.create(tom, **_ON, principal="maya", column="email", expression="'***'")
        filters.revoke(tom, uuid.UUID(int=number))
    masks.create(tom, **_ON, principal="maya", column="email", expression="'***'")


def test_a_mask_may_hide_a_column_that_a_policy_others_made_reads(session: Session) -> None:
    """A filter by a column its readers never see is a rule for them, not one of their own."""
    ensure_table(session, "dev", "gold", "customers")
    _person(session, "maya")
    tom, root = _person(session, "tom"), _person(session, "root")
    _make_admin(session, root)
    filters, masks = _services(session)
    filters.create(tom, **_ON, principal="maya", expression="email = current_user()")
    filters.create(root, **_ON, principal="root", expression="email = current_user()")
    for name in ("maya", "root"):
        masks.create(tom, **_ON, principal=name, column="email", expression="'***'")
    assert len(session.scalars(select(ColumnMask)).all()) == 2


def test_a_policy_whose_text_cannot_be_read_stands_in_the_way_of_a_mask(session: Session) -> None:
    ensure_table(session, "dev", "gold", "customers")
    maya, tom = _person(session, "maya"), _person(session, "tom")
    filters, masks = _services(session)
    filters.create(maya, **_ON, principal="maya", expression="region = 'EU'").expression = "((("
    session.commit()
    with pytest.raises(ConflictError):
        masks.create(tom, **_ON, principal="maya", column="email", expression="'***'")


def test_letting_a_table_go_earlier_needs_an_administrator_while_a_policy_applies_to_you(
    session: Session, tmp_path: Path
) -> None:
    """A retention drops the table later, so setting or shortening one asks as the drop does."""
    maya, tom = _person(session, "maya"), _person(session, "tom")
    authz = _authz(session, Action.DROP_TABLE, Action.WRITE_TABLE)
    catalog = _prepared_catalog(session, tmp_path, authz, namespaces=[_GOLD], tables=[_REF])
    _masked_table(session, maya)
    table = session.scalars(select(Table)).one()
    # The owner is no exception: their own rights are not what the policy is about.
    table.owner_id = maya.id
    session.commit()
    today = datetime.now(UTC).date()

    def refused(**rule: int | date) -> None:
        kept = (table.retention_days, table.retention_on, table.retention_never)
        with pytest.raises(PermissionDenied, match="mask on this table applies to you") as caught:
            catalog.set_table_retention(maya, _REF, **rule)  # ty: ignore[invalid-argument-type]
        assert caught.value.code == "policy_applies_to_you"
        session.expire_all()
        assert (table.retention_days, table.retention_on, table.retention_never) == kept

    refused(days=3650)
    refused(on=today + timedelta(days=9))
    assert _denials(session) == ["policy_applies_to_you"] * 2
    assert _denied_on(session) == [("dev", "gold", "customers")] * 2

    catalog.set_table_retention(tom, _REF, days=30)
    # Long after its last activity, 20 days from now is later than the table's expiry, and still
    # a shorter rule; a fixed day is no longer moved by use.
    earlier = datetime.now(UTC) - timedelta(days=25)
    table.retention_set_at, table.updated_at = earlier, earlier
    session.commit()
    refused(days=20)
    refused(on=today + timedelta(days=29))
    catalog.set_table_retention(maya, _REF, days=30)
    catalog.set_table_retention(maya, _REF, days=31)
    catalog.set_table_retention(tom, _REF, on=today + timedelta(days=40))
    refused(on=today + timedelta(days=39))
    catalog.set_table_retention(maya, _REF, on=today + timedelta(days=40))
    catalog.set_table_retention(maya, _REF, on=today + timedelta(days=41))
    catalog.set_table_retention(maya, _REF, never=True)
    refused(days=3650)
    _make_admin(session, maya)
    assert catalog.set_table_retention(maya, _REF, days=1).days == 1


def test_an_environment_retention_asks_the_same_for_the_tables_it_governs(
    session: Session, tmp_path: Path
) -> None:
    """A table with a rule of its own is not let go by the environment's retention."""
    maya, tom = _person(session, "maya"), _person(session, "tom")
    authz = _authz(session, Action.MANAGE_ENVIRONMENT, Action.WRITE_TABLE)
    catalog = _prepared_catalog(session, tmp_path, authz, namespaces=[_GOLD], tables=[_REF])
    _masked_table(session, maya)
    env = session.scalars(select(Environment)).one()

    def refused(days: int) -> None:
        kept = env.retention_days
        with pytest.raises(PermissionDenied, match="mask on a table of this environment") as caught:
            catalog.set_environment_retention(maya, "dev", days)
        assert caught.value.code == "policy_applies_to_you"
        session.expire_all()
        assert env.retention_days == kept

    refused(3650)
    assert _denials(session) == ["policy_applies_to_you"]
    catalog.set_environment_retention(tom, "dev", 30)
    refused(29)
    catalog.set_environment_retention(maya, "dev", 30)
    catalog.set_environment_retention(maya, "dev", 31)
    catalog.set_environment_retention(maya, "dev", None)
    refused(31)
    catalog.set_table_retention(maya, _REF, never=True)
    catalog.set_environment_retention(maya, "dev", 5)
    catalog.set_environment_retention(maya, "dev", 4)


def test_the_order_a_refused_mask_names_never_leaves_the_group_without_its_filter(
    session: Session,
) -> None:
    """An administrator's copy does not stand in the way, so the old policy goes before the mask."""
    ensure_table(session, "dev", "gold", "customers")
    maya, root = _person(session, "maya"), _person(session, "root")
    _in_group(session, "staff", maya)
    _make_admin(session, root)
    filters, masks = _services(session)
    expression = "email = 'a'"
    old = filters.create(maya, **_ON, group="staff", expression=expression)
    with pytest.raises(ConflictError, match="creates the same one again; then revoke"):
        masks.create(root, **_ON, group="staff", column="email", expression="'***'")
    filters.create(root, **_ON, group="staff", expression=expression)
    filters.revoke(root, old.id)
    masks.create(root, **_ON, group="staff", column="email", expression="'***'")
    policies = PolicyResolver(session).resolve(maya, _REF)
    assert policies.column_masks == {"email": "'***'"}
    assert len(policies.row_filters) == 1


@pytest.fixture
def on_file(tmp_path: Path, catalog_template: Path) -> Iterator[Session]:
    """Provide a session on a SQLite file, which a second session can write to beside it.

    Parameters
    ----------
    tmp_path
        Holds the database.
    catalog_template
        The database with the schema created.

    Yields
    ------
    Session
        The session.
    """
    url = copied_catalog(catalog_template, tmp_path / "catalog.db")
    engine = create_engine(DatabaseConfig(url=url))
    with Session(engine) as session:
        yield session
    engine.dispose()


def test_an_environment_retention_holds_its_row_from_the_check_to_the_change(
    on_file: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nobody sets a longer one in between, which the change would then shorten unasked."""
    maya, tom = _person(on_file, "maya"), _person(on_file, "tom")
    authz = _authz(on_file, Action.MANAGE_ENVIRONMENT)
    catalog = _prepared_catalog(on_file, tmp_path, authz, namespaces=[_GOLD], tables=[_REF])
    _masked_table(on_file, maya)
    catalog.set_environment_retention(tom, "dev", 10)
    blocked: list[bool] = []

    def someone_else_then_now(session: Session) -> datetime:
        with Session(on_file.get_bind()) as other:
            other.execute(text("PRAGMA busy_timeout = 0"))
            try:
                other.execute(update(Environment).values(retention_days=100))
                other.commit()
            except OperationalError:
                blocked.append(True)
        return db_now(session)

    monkeypatch.setattr(service_module, "db_now", someone_else_then_now)
    catalog.set_environment_retention(maya, "dev", 20)
    assert blocked == [True]


@pytest.mark.parametrize(
    ("meanwhile", "error"),
    [
        ({"retention_days": 100}, "applies to you"),
        ({"is_protected": True}, "is protected"),
    ],
    ids=["a longer retention", "a protection"],
)
def test_an_environment_retention_is_judged_by_what_is_there_under_the_lock(
    on_file: Session,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    meanwhile: dict[str, object],
    error: str,
) -> None:
    """What someone else sets before the lock is taken counts, not what was read before it."""
    maya, tom = _person(on_file, "maya"), _person(on_file, "tom")
    authz = _authz(on_file, Action.MANAGE_ENVIRONMENT)
    catalog = _prepared_catalog(on_file, tmp_path, authz, namespaces=[_GOLD], tables=[_REF])
    _masked_table(on_file, maya)
    catalog.set_environment_retention(tom, "dev", 10)

    def changed_meanwhile(days: int, what: str) -> None:
        check_days(days, what)
        with Session(on_file.get_bind()) as other:
            other.execute(update(Environment).values(meanwhile))
            other.commit()

    monkeypatch.setattr(service_module, "check_days", changed_meanwhile)
    with pytest.raises(LakanaError, match=error):
        catalog.set_environment_retention(maya, "dev", 20)
    on_file.expire_all()
    kept = meanwhile.get("retention_days", 10)
    assert on_file.scalars(select(Environment.retention_days)).all() == [kept]


def test_ending_a_protection_asks_when_a_retention_there_would_let_your_table_go(
    session: Session, tmp_path: Path
) -> None:
    """A protected environment holds its retentions back; without it they take the policy away."""
    maya, tom = _person(session, "maya"), _person(session, "tom")
    authz = _authz(session, Action.MANAGE_ENVIRONMENT, Action.WRITE_TABLE, Action.DROP_TABLE)
    catalog = _prepared_catalog(session, tmp_path, authz, namespaces=[_GOLD], tables=[_REF])
    _masked_table(session, maya)
    env = session.scalars(select(Environment)).one()

    def unprotect() -> None:
        catalog.set_environment_protection(tom, "dev", True)
        catalog.set_environment_protection(maya, "dev", False)
        assert not env.is_protected

    def refused() -> None:
        catalog.set_environment_protection(maya, "dev", True)
        with pytest.raises(PermissionDenied, match="protection") as caught:
            catalog.set_environment_protection(maya, "dev", False)
        assert caught.value.code == "policy_applies_to_you"
        session.expire_all()
        assert env.is_protected
        catalog.set_environment_protection(tom, "dev", False)

    unprotect()
    catalog.set_environment_retention(tom, "dev", 30)
    refused()
    assert _denials(session) == ["policy_applies_to_you"]
    # The value that is already there takes nothing away.
    catalog.set_environment_protection(maya, "dev", False)
    catalog.set_table_retention(tom, _REF, never=True)
    unprotect()
    catalog.set_environment_retention(tom, "dev", None)
    catalog.set_table_retention(tom, _REF, days=30)
    refused()
    _make_admin(session, maya)
    unprotect()
