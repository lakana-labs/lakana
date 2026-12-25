"""Renaming a namespace or a table: who may, what moves with it, and what refuses it."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

import pytest
from core_test_helpers import ActionAllowList, ensure_table
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from test_table_location_sweep import _schema
from test_table_writes import _catalog as _catalog_at
from test_table_writes import _ref

from lakana_core.auth import (
    Action,
    AllowAllAuthorization,
    AuthorizationService,
    PrincipalRef,
    SecurableKind,
)
from lakana_core.catalog.service import CatalogService
from lakana_core.errors import (
    AlreadyExistsError,
    ConflictError,
    NotFoundError,
    PermissionDenied,
    ValidationError,
)
from lakana_core.identifiers import NAMESPACE_SEPARATOR, NamespacePath, TableRef
from lakana_core.models import (
    AuditEvent,
    AuditEventType,
    ColumnMask,
    Environment,
    Grant,
    Namespace,
    RowFilter,
    Table,
    TableType,
)
from lakana_core.storage.resolver import StorageResolver

_SEP = NAMESPACE_SEPARATOR


def _namespace(session: Session, environment: str, joined: str) -> None:
    """Insert a namespace row without the service, as a parent without a row needs.

    Parameters
    ----------
    session
        Database session; commits.
    environment
        The environment's name; it must exist.
    joined
        The stored path.
    """
    env_id = session.execute(
        select(Environment.id).where(Environment.name == environment)
    ).scalar_one()
    session.add(Namespace(id=uuid.uuid4(), environment_id=env_id, path=joined, properties={}))
    session.commit()


def _catalog(session: Session, authz: AuthorizationService | None = None) -> CatalogService:
    """Build a catalog service.

    Parameters
    ----------
    session
        Database session.
    authz
        Authorization; allow-all by default.

    Returns
    -------
    CatalogService
        The service.
    """
    return CatalogService(session, StorageResolver(session), authz or AllowAllAuthorization())


def _grant(
    session: Session,
    principal: PrincipalRef,
    kind: SecurableKind,
    namespace: str,
    *,
    table: tuple[str, uuid.UUID] | None = None,
    revoked: bool = False,
) -> Grant:
    """Insert a grant row directly, on a namespace or a table.

    Parameters
    ----------
    session
        Database session; commits.
    principal
        The subject and granter.
    kind
        `NAMESPACE` or `TABLE`.
    namespace
        The stored namespace path.
    table
        The table's name and id, for a table grant.
    revoked
        Whether the grant is revoked.

    Returns
    -------
    Grant
        The row.
    """
    env_id = session.execute(select(Environment.id).where(Environment.name == "dev")).scalar_one()
    now = datetime.now(UTC)
    grant = Grant(
        id=uuid.uuid4(),
        principal_id=principal.id,
        action=Action.READ_TABLE,
        kind=kind,
        environment="dev",
        namespace=namespace,
        table=None if table is None else table[0],
        environment_id=env_id,
        table_id=None if table is None else table[1],
        granted_by=principal.id,
        granted_at=now,
        revoked_by=principal.id if revoked else None,
        revoked_at=now if revoked else None,
    )
    session.add(grant)
    session.commit()
    return grant


def test_a_namespace_is_renamed_with_everything_below_it(
    session: Session, principal: PrincipalRef
) -> None:
    """Child namespaces and tables move; grants, filters and masks follow; one event says so."""
    env_id, table_id = ensure_table(session, "dev", "lab", "t")
    _, child_table = ensure_table(session, "dev", f"lab{_SEP}sub", "u")
    ensure_table(session, "dev", "labs", "unrelated")
    on_namespace = _grant(session, principal, SecurableKind.NAMESPACE, "lab")
    on_child = _grant(session, principal, SecurableKind.NAMESPACE, f"lab{_SEP}sub")
    revoked = _grant(session, principal, SecurableKind.NAMESPACE, "lab", revoked=True)
    on_table = _grant(session, principal, SecurableKind.TABLE, "lab", table=("t", table_id))
    now = datetime.now(UTC)
    for policy in (
        RowFilter(
            id=uuid.uuid4(),
            principal_id=principal.id,
            environment="dev",
            namespace=f"lab{_SEP}sub",
            table="u",
            environment_id=env_id,
            table_id=child_table,
            created_by=principal.id,
            created_at=now,
            expression="1 = 1",
        ),
        ColumnMask(
            id=uuid.uuid4(),
            principal_id=principal.id,
            environment="dev",
            namespace="lab",
            table="t",
            environment_id=env_id,
            table_id=table_id,
            created_by=principal.id,
            created_at=now,
            column="c",
            expression="NULL",
        ),
    ):
        session.add(policy)
    session.commit()

    renamed = _catalog(session).rename_namespace(principal, "dev", NamespacePath(("lab",)), "attic")

    assert renamed == NamespacePath(("attic",))
    paths = set(session.execute(select(Namespace.path)).scalars())
    assert paths == {"attic", f"attic{_SEP}sub", "labs"}
    moved = session.execute(select(Table).where(Table.id == table_id)).scalar_one()
    assert moved.name == "t"
    for grant, expected in (
        (on_namespace, "attic"),
        (on_child, f"attic{_SEP}sub"),
        (revoked, "lab"),
        (on_table, "attic"),
    ):
        session.refresh(grant)
        assert grant.namespace == expected
    assert set(session.execute(select(RowFilter.namespace)).scalars()) == {f"attic{_SEP}sub"}
    assert set(session.execute(select(ColumnMask.namespace)).scalars()) == {"attic"}
    (event,) = session.execute(
        select(AuditEvent).where(AuditEvent.event_type == AuditEventType.NAMESPACE_RENAMED)
    ).scalars()
    assert event.detail == {"namespace": "lab", "renamed_to": "attic", "moved_grants": 2}


def test_a_path_with_only_namespaces_below_it_is_renamed(
    session: Session, principal: PrincipalRef
) -> None:
    """A namespace's parent need not have a row, and is still what the list names."""
    ensure_table(session, "dev", "gold", "orders")
    _namespace(session, "dev", f"parent{_SEP}leaf")

    _catalog(session).rename_namespace(principal, "dev", NamespacePath(("parent",)), "renamed")

    assert f"renamed{_SEP}leaf" in set(session.execute(select(Namespace.path)).scalars())


def test_a_namespace_rename_needs_the_right_to_manage_the_environment(
    session: Session, principal: PrincipalRef
) -> None:
    """Every other right is not enough: the rename moves other people's namespace grants."""
    ensure_table(session, "dev", "lab", "t")
    authz = ActionAllowList(
        *(action for action in Action if action is not Action.MANAGE_ENVIRONMENT)
    )

    with pytest.raises(PermissionDenied):
        _catalog(session, authz).rename_namespace(
            principal, "dev", NamespacePath(("lab",)), "attic"
        )

    assert "lab" in set(session.execute(select(Namespace.path)).scalars())


@pytest.mark.parametrize(
    ("existing", "new_name", "error"),
    [
        ("taken", "taken", AlreadyExistsError),
        (f"taken{_SEP}below", "taken", AlreadyExistsError),
        (None, "still.dotted", ValidationError),
        (None, "50%", ValidationError),
    ],
    ids=["taken", "taken-below", "dotted", "percent"],
)
def test_a_namespace_rename_is_refused_onto_a_taken_or_invalid_name(
    session: Session,
    principal: PrincipalRef,
    existing: str | None,
    new_name: str,
    error: type[Exception],
) -> None:
    """The new path must be free, at it and below it, and follow the rules of a new name."""
    ensure_table(session, "dev", "lab", "t")
    if existing is not None:
        _namespace(session, "dev", existing)

    with pytest.raises(error):
        _catalog(session).rename_namespace(principal, "dev", NamespacePath(("lab",)), new_name)


def test_a_missing_namespace_is_not_found(session: Session, principal: PrincipalRef) -> None:
    """Nothing at or below the path."""
    ensure_table(session, "dev", "gold", "orders")

    with pytest.raises(NotFoundError, match="not found"):
        _catalog(session).rename_namespace(principal, "dev", NamespacePath(("nope",)), "x")


def test_a_failed_write_is_a_conflict_that_names_no_statement(
    session: Session, principal: PrincipalRef
) -> None:
    """A race on the unique path is told in words, never as the database's statement."""
    ensure_table(session, "dev", "lab", "t")

    def _fail(self: Session) -> None:
        raise IntegrityError("UPDATE namespaces SET path=?", {"path": "x"}, Exception("unique"))

    with mock.patch.object(Session, "commit", _fail), pytest.raises(ConflictError) as caught:
        _catalog(session).rename_namespace(principal, "dev", NamespacePath(("lab",)), "attic")

    assert "UPDATE" not in str(caught.value)
    assert "attic" in str(caught.value)


def test_a_table_rename_is_audited_and_may_rename_a_view_when_asked(
    session: Session, principal: PrincipalRef
) -> None:
    """The platform route renames a view too; the Iceberg route still refuses one."""
    _, view_id = ensure_table(session, "dev", "gold", "v1")
    view = session.execute(select(Table).where(Table.id == view_id)).scalar_one()
    view.table_type = TableType.VIEW
    session.commit()
    source = TableRef("dev", NamespacePath(("gold",)), "v1")
    destination = TableRef("dev", NamespacePath(("gold",)), "v2")
    catalog = _catalog(session)

    with pytest.raises(NotFoundError, match="is a view"):
        catalog.rename_table(principal, source, destination)
    assert catalog.rename_in_place(principal, source, "v2") == destination

    assert session.execute(select(Table.name).where(Table.id == view_id)).scalar_one() == "v2"
    (event,) = session.execute(
        select(AuditEvent).where(AuditEvent.event_type == AuditEventType.TABLE_RENAMED)
    ).scalars()
    assert event.detail == {"table": "gold.v1", "renamed_to": "gold.v2"}


def test_a_table_dropped_below_a_renamed_namespace_is_listed_and_restored_there(
    session: Session, principal: PrincipalRef, tmp_path: Path
) -> None:
    """The tombstone's namespace moves with the rename, so the undo period still holds."""
    catalog = _catalog_at(session, principal, tmp_path)
    catalog.create_namespace(principal, "dev", NamespacePath(("gold", "team")))
    catalog.create_namespace(principal, "dev", NamespacePath(("gold", "other")))
    for ref in (_ref("gold.team.orders"), _ref("gold.other.kept")):
        catalog.create_table(principal, ref, schema=_schema())
        catalog.drop_table(principal, ref)

    catalog.rename_namespace(principal, "dev", NamespacePath(("gold", "team")), "people")

    people = NamespacePath(("gold", "people"))
    assert [d.name for d in catalog.list_dropped_tables(principal, "dev", people).items] == [
        "orders"
    ]
    assert [
        d.name
        for d in catalog.list_dropped_tables(
            principal, "dev", NamespacePath(("gold", "other"))
        ).items
    ] == ["kept"]
    restored = catalog.undrop_table(principal, _ref("gold.people.orders"))
    assert restored.ref == _ref("gold.people.orders")
