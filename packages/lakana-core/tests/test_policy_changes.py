"""What creating and revoking a policy leaves behind, the same for row filters and column masks."""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import UTC, datetime
from typing import TypedDict

import pytest
from core_test_helpers import FakeColumnCatalog, ensure_table
from pyiceberg.types import NestedField, StringType
from sqlalchemy import Select, event, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import ORMExecuteState, Session
from test_policy_own import _in_group, _make_admin, _person

from lakana_core.access.managed import ManagedScopeError
from lakana_core.auth import AllowAllAuthorization, PrincipalRef, SecurableKind
from lakana_core.errors import NotFoundError, ValidationError
from lakana_core.identifiers import NamespacePath, TableRef
from lakana_core.models import (
    AccessManagedScope,
    AccessOverride,
    AuditEvent,
    AuditEventType,
    ColumnMask,
    RowFilter,
)
from lakana_core.policy import table_lock
from lakana_core.policy.column_masks import ColumnMaskService
from lakana_core.policy.resolver import PolicyResolver
from lakana_core.policy.row_filters import RowFilterService
from lakana_core.policy.table_lock import lock_policy_tables


class _Target(TypedDict):
    """The table arguments of a new policy."""

    environment: str
    namespace: str
    table: str


_NAMESPACE = NamespacePath.from_parts(["gold", "eu"])
_ON: _Target = {"environment": "dev", "namespace": _NAMESPACE.joined(), "table": "customers"}

_KINDS = ["row filter", "column mask"]


class _Policies:
    """One of the two policy services, called alike.

    Parameters
    ----------
    session
        Database session.
    kind
        ``row filter`` or ``column mask``.
    """

    def __init__(self, session: Session, kind: str) -> None:
        columns = FakeColumnCatalog(schema_id=1)
        self._filters = RowFilterService(session, AllowAllAuthorization(), columns)
        self._masks = ColumnMaskService(session, AllowAllAuthorization(), columns)
        self.is_mask = kind == "column mask"

    def create(
        self,
        p: PrincipalRef,
        *,
        principal: str | None = None,
        group: str | None = None,
        commit: bool | None = None,
    ) -> RowFilter | ColumnMask:
        """Create a policy on `dev`/`gold.eu.customers`.

        Parameters
        ----------
        p
            The acting principal.
        principal
            Whom it is for.
        group
            The group it is for.
        commit
            Passed on when given.

        Returns
        -------
        RowFilter or ColumnMask
            The policy.
        """
        kept = {} if commit is None else {"commit": commit}
        if self.is_mask:
            return self._masks.create(
                p,
                **_ON,
                principal=principal,
                group=group,
                column="email",
                expression="'***'",
                **kept,
            )
        return self._filters.create(
            p, **_ON, principal=principal, group=group, expression="region = 'EU'", **kept
        )

    def revoke(self, p: PrincipalRef, policy_id: uuid.UUID, *, commit: bool | None = None) -> None:
        """Revoke a policy.

        Parameters
        ----------
        p
            The acting principal.
        policy_id
            The policy.
        commit
            Passed on when given.
        """
        kept = {} if commit is None else {"commit": commit}
        (self._masks if self.is_mask else self._filters).revoke(p, policy_id, **kept)


@pytest.mark.parametrize("subject", ["principal", "group"])
@pytest.mark.parametrize("kind", _KINDS)
def test_both_changes_of_a_policy_are_audited_with_their_table_and_subject(
    session: Session, kind: str, subject: str
) -> None:
    """The log says who made and who revoked which policy, for whom and on which table."""
    ensure_table(session, **_ON)
    root, tom, alice = (_person(session, name) for name in ("root", "tom", "alice"))
    _in_group(session, "analysts", alice)
    name = "alice" if subject == "principal" else "analysts"
    policies = _Policies(session, kind)

    made = (
        policies.create(root, principal=name)
        if subject == "principal"
        else policies.create(root, group=name)
    )
    policies.revoke(tom, made.id)

    created, revoked = (
        (AuditEventType.COLUMN_MASK_CREATED, AuditEventType.COLUMN_MASK_REVOKED)
        if policies.is_mask
        else (AuditEventType.ROW_FILTER_CREATED, AuditEventType.ROW_FILTER_REVOKED)
    )
    table = (SecurableKind.TABLE, "dev", _NAMESPACE.joined(), "customers")
    detail = {"id": str(made.id), "subject": name}
    assert [
        (
            e.event_type,
            e.principal_id,
            (
                e.securable_kind,
                e.securable_environment,
                e.securable_namespace,
                e.securable_table,
            ),
            e.detail,
        )
        for e in session.scalars(select(AuditEvent).order_by(AuditEvent.occurred_at))
    ] == [(created, root.id, table, detail), (revoked, tom.id, table, detail)]


@pytest.mark.parametrize("kind", _KINDS)
def test_a_change_of_a_policy_is_committed_unless_the_caller_does_it(
    session: Session, kind: str
) -> None:
    """A revocation or a creation that a later rollback takes back would leave data open."""
    ensure_table(session, **_ON)
    root = _person(session, "root")
    _person(session, "alice")
    policies = _Policies(session, kind)
    model = ColumnMask if policies.is_mask else RowFilter

    def active() -> list[uuid.UUID]:
        session.rollback()
        return list(session.scalars(select(model.id).where(model.revoked_at.is_(None))))

    policies.create(root, principal="alice", commit=False)
    assert active() == []
    made = policies.create(root, principal="alice").id
    assert active() == [made]
    policies.revoke(root, made, commit=False)
    assert active() == [made]
    policies.revoke(root, made)
    assert active() == []


@pytest.mark.parametrize("kind", _KINDS)
def test_a_new_policy_counts_for_its_environment(session: Session, kind: str) -> None:
    """The deletion of an environment looks for the caller's own policies by its id."""
    environment_id, _ = ensure_table(session, **_ON)
    other_id, _ = ensure_table(session, "prod", "gold", "customers")
    alice = _person(session, "alice")
    _Policies(session, kind).create(alice, principal="alice")

    policies = PolicyResolver(session)
    assert policies.any_applies(alice, environment_id=environment_id)
    assert not policies.any_applies(alice, environment_id=other_id)


@pytest.mark.parametrize("kind", _KINDS)
def test_a_policy_in_an_environment_an_access_file_manages_is_changed_there(
    session: Session, kind: str
) -> None:
    """Both changes are refused, or recorded as an administrator's override that names them."""
    ensure_table(session, **_ON)
    root = _person(session, "root")
    alice = _person(session, "alice")
    _make_admin(session, root)
    policies = _Policies(session, kind)
    before = policies.create(root, principal="alice")
    session.add(
        AccessManagedScope(
            scope="dev",
            file_sha256="0" * 64,
            file_name="access.yaml",
            apply_id=uuid.uuid4(),
            applied_at=datetime.now(UTC),
        )
    )
    session.commit()

    with pytest.raises(ManagedScopeError):
        policies.create(root, principal="alice")
    with pytest.raises(ManagedScopeError):
        policies.revoke(root, before.id)
    session.rollback()
    assert before.revoked_at is None

    overriding = replace(root, managed_override_reason="the file's owner is away")
    policies.create(overriding, principal="alice")
    policies.revoke(overriding, before.id)
    assert set(session.scalars(select(AccessOverride.change))) == {
        f"create a {kind} on dev.gold.eu.customers for {alice.name}",
        f"revoke {kind} {before.id} of {alice.name}",
    }


def test_a_struct_field_in_a_mask_is_refused_as_one(session: Session) -> None:
    """The advice comes from the table's own columns, read as the caller."""
    ensure_table(session, **_ON)
    root = _person(session, "root")
    _person(session, "alice")
    columns = FakeColumnCatalog(names=["id", "address"])
    masks = ColumnMaskService(session, AllowAllAuthorization(), columns)
    with pytest.raises(ValidationError, match="reads a field of the column 'address'"):
        masks.create(root, **_ON, principal="alice", column="address", expression="address.country")
    assert [caller for caller, _ in columns.calls] == [root]


def test_a_listing_shows_the_current_columns_read_as_the_caller(session: Session) -> None:
    """The catalog decides by its caller whether the columns may be read."""
    ensure_table(session, **_ON)
    root = _person(session, "root")
    _person(session, "alice")
    asked: list[PrincipalRef] = []

    class Renamed(FakeColumnCatalog):
        """Reports `region` (5) under its new name."""

        def policy_fields(self, p: PrincipalRef, table_id: uuid.UUID) -> tuple[NestedField, ...]:
            """Report the field, and keep who asked.

            Parameters
            ----------
            p
                The acting principal.
            table_id
                The table.

            Returns
            -------
            tuple of NestedField
                The one field.
            """
            asked.append(p)
            return (NestedField(5, "area", StringType(), required=False),)

    columns = Renamed(names=["region"], schema_id=1, field_ids={"region": 5})
    filters = RowFilterService(session, AllowAllAuthorization(), columns)
    made = filters.create(root, **_ON, principal="alice", expression="region = 'EU'")
    assert filters.shown(root, [made])[made.id].expression == "\"area\" = 'EU'"
    assert asked == [root]


@pytest.mark.parametrize("kind", _KINDS)
def test_a_policy_for_a_table_dropped_since_the_first_look_is_refused(
    session: Session, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """The table is looked at again under its lock, in the words of one that never existed."""
    ensure_table(session, **_ON)
    root = _person(session, "root")
    _person(session, "alice")
    monkeypatch.setattr(table_lock, "lock_row", lambda *_: None)
    with pytest.raises(NotFoundError) as refused:
        _Policies(session, kind).create(root, principal="alice")
    assert str(refused.value) == "No table 'customers' in 'dev'/gold.eu."


def test_a_new_policy_locks_its_environment_only_against_its_deletion(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Policies in one environment are made side by side; only its deletion has to wait.

    SQLite has no row locks, so the statement is read as Postgres would get it.
    """
    environment_id, table_id = ensure_table(session, **_ON)
    access: list[bool] = []
    monkeypatch.setattr(table_lock, "lock_access", lambda _, *, shared: access.append(shared))
    statements: list[str] = []

    def record(state: ORMExecuteState) -> None:
        if isinstance(state.statement, Select) and state.statement._for_update_arg is not None:
            statements.append(str(state.statement.compile(dialect=postgresql.dialect())))

    event.listen(session, "do_orm_execute", record)
    lock_policy_tables(
        session, [(environment_id, table_id, TableRef("dev", _NAMESPACE, "customers"))]
    )

    assert access == [True]
    [statement] = statements
    assert "WHERE environments.id IN" in statement
    assert "ORDER BY environments.id" in statement, "two makers lock in one order"
    assert statement.rstrip().endswith("FOR KEY SHARE")
