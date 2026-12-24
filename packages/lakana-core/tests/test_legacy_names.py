"""Names with a dot inside one part: finding them, the command, the refusal and the renames."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

import pytest
from core_test_helpers import ActionAllowList, ensure_table
from sqlalchemy import event, select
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
    Securable,
    SecurableKind,
)
from lakana_core.catalog.legacy_names import (
    LegacyName,
    find_legacy_names,
    legacy_name_message,
    legacy_name_of,
    legacy_names_warning,
    legacy_reference_refusal,
    legacy_tables_by_dotted,
)
from lakana_core.catalog.service import CatalogService
from lakana_core.errors import (
    AlreadyExistsError,
    ConflictError,
    NotFoundError,
    PermissionDenied,
    UnsupportedTableError,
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
    """Insert a namespace row with any path, as an earlier release could have.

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


class _ReadsOnly:
    """Permits `READ_TABLE` on one table only, by `permits`."""

    def __init__(self, ref: TableRef) -> None:
        self.ref = ref

    def authorize(self, principal: PrincipalRef, action: Action, securable: Securable) -> None:
        """Refuse everything.

        Parameters
        ----------
        principal
            The caller.
        action
            The action.
        securable
            The object.

        Raises
        ------
        PermissionDenied
            Always.
        """
        raise PermissionDenied("no")

    def permits(self, principal: PrincipalRef, action: Action, securable: Securable) -> bool:
        """Permit reading the one table.

        Parameters
        ----------
        principal
            The caller.
        action
            The action.
        securable
            The object.

        Returns
        -------
        bool
            Whether it is `READ_TABLE` on the table.
        """
        return (
            action is Action.READ_TABLE
            and securable.kind is SecurableKind.TABLE
            and securable.namespace == self.ref.namespace
            and securable.table == self.ref.name
        )


# --- what to rename, and the command ---------------------------------------------------------


def test_the_outermost_dotted_namespace_is_what_to_rename() -> None:
    """A namespace part comes first; a table's own dot only counts under a clean namespace."""
    deep = NamespacePath(("gold", "le.gacy", "x.y"))

    found = legacy_name_of("dev", deep, "t.u")

    assert found == LegacyName("namespace", "dev", NamespacePath(("gold", "le.gacy")))
    assert legacy_name_of("dev", NamespacePath(("gold",)), "t.u") == LegacyName(
        "table", "dev", NamespacePath(("gold",)), "t.u"
    )
    assert legacy_name_of("dev", NamespacePath(("gold",)), "orders") is None


def test_the_command_names_each_part_as_its_own_quoted_argument() -> None:
    """A part with a space is quoted, and the proposal writes each dot as an underscore."""
    table = LegacyName("table", "my env", NamespacePath(("sales team",)), "q1.v2")
    namespace = LegacyName("namespace", "dev", NamespacePath(("le.gacy",)))

    assert table.dotted() == "sales team.q1.v2"
    assert table.suggested_name() == "q1_v2"
    assert table.command() == (
        "lakana table rename --parts 'sales team' q1.v2 --to q1_v2 --env 'my env'"
    )
    assert namespace.parts == ("le.gacy",)
    assert namespace.command() == "lakana ns rename --parts le.gacy --to le_gacy --env dev"


def test_the_message_names_the_cause_and_the_command() -> None:
    """Both messages say what a rename keeps."""
    namespace = LegacyName("namespace", "dev", NamespacePath(("le.gacy",)))
    table = LegacyName("table", "dev", NamespacePath(("gold",)), "a.b")

    assert legacy_name_message("le.gacy.t", namespace) == (
        "le.gacy.t is in the namespace le.gacy, whose name holds a dot, so no query can name "
        "it. Renaming the namespace keeps its tables' grants, row filters, column masks and "
        "history; an administrator of the environment can run: "
        "`lakana ns rename --parts le.gacy --to le_gacy --env dev`"
    )
    assert legacy_name_message("gold.a.b", table) == (
        "gold.a.b has a dot in its name, so no query can name it. Renaming it keeps its "
        "grants, row filters, column masks and history; an administrator of the environment "
        "can run: `lakana table rename --parts gold a.b --to a_b --env dev`"
    )


# --- finding them ------------------------------------------------------------------------------


def test_every_name_to_rename_is_found_once_and_nothing_else(session: Session) -> None:
    """Below a dotted namespace nothing is listed apart; a deleted environment counts not."""
    ensure_table(session, "dev", "gold", "orders")
    ensure_table(session, "dev", "gold", "a.b")
    ensure_table(session, "dev", "le.gacy", "t")
    ensure_table(session, "dev", f"le.gacy{_SEP}x.y", "u.v")
    _namespace(session, "dev", f"only{_SEP}parent.missing{_SEP}leaf")
    ensure_table(session, "gone", "old.ns", "t")
    gone = session.execute(select(Environment).where(Environment.name == "gone")).scalar_one()
    gone.deleted_at = datetime.now(UTC)
    session.commit()

    found = find_legacy_names(session)

    assert [(legacy.kind, legacy.environment, legacy.parts) for legacy in found] == [
        ("table", "dev", ("gold", "a.b")),
        ("namespace", "dev", ("le.gacy",)),
        ("namespace", "dev", ("only", "parent.missing")),
    ]


def test_no_warning_without_such_names(session: Session) -> None:
    """A catalog of clean names logs nothing."""
    ensure_table(session, "dev", "gold", "orders")

    assert legacy_names_warning(session) is None


def test_the_warning_names_each_with_its_command(session: Session) -> None:
    """One line per name, after a sentence that says queries of them are refused."""
    ensure_table(session, "dev", "le.gacy", "t")
    ensure_table(session, "dev", "gold", "a.b")

    warning = legacy_names_warning(session)

    assert warning == (
        "2 name(s) hold a dot inside one part, so no query can name their tables (queries of "
        "them are refused; everything else works). Rename each; a rename keeps grants, row "
        "filters, column masks and history. An administrator also sees them in Needs your "
        "attention on Home.\n"
        "- dev: table gold.a.b: lakana table rename --parts gold a.b --to a_b --env dev\n"
        "- dev: namespace le.gacy: lakana ns rename --parts le.gacy --to le_gacy --env dev"
    )


# --- the refusal of a query ------------------------------------------------------------------


def test_a_query_of_the_dotted_name_is_refused_with_the_command(
    session: Session, principal: PrincipalRef
) -> None:
    """``"le.gacy".t`` and ``le.gacy.t`` both reach the table's dotted name."""
    ensure_table(session, "dev", "le.gacy", "t")
    ensure_table(session, "other", "le.gacy", "elsewhere")
    legacy = legacy_tables_by_dotted(session, "dev", ["le.gacy.t", "gold.orders"])

    assert list(legacy) == ["le.gacy.t"]
    with pytest.raises(UnsupportedTableError) as caught:
        legacy_reference_refusal(AllowAllAuthorization(), principal, "le.gacy.t", legacy)
    assert str(caught.value) == legacy_name_message(
        "le.gacy.t", LegacyName("namespace", "dev", NamespacePath(("le.gacy",)))
    )
    legacy_reference_refusal(AllowAllAuthorization(), principal, "gold.orders", legacy)


def test_a_reader_who_may_not_read_the_table_learns_nothing_of_it(
    session: Session, principal: PrincipalRef
) -> None:
    """Without the read grant the name goes on as it is split, so the ordinary answer follows."""
    ensure_table(session, "dev", "gold", "a.b")
    legacy = legacy_tables_by_dotted(session, "dev", ["gold.a.b"])
    other = TableRef("dev", NamespacePath(("gold",)), "c")
    mine = TableRef("dev", NamespacePath(("gold",)), "a.b")

    legacy_reference_refusal(_ReadsOnly(other), principal, "gold.a.b", legacy)
    with pytest.raises(UnsupportedTableError, match=r"table rename --parts gold a\.b"):
        legacy_reference_refusal(_ReadsOnly(mine), principal, "gold.a.b", legacy)


# --- renaming a namespace ----------------------------------------------------------------------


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
    env_id, table_id = ensure_table(session, "dev", "le.gacy", "t")
    _, child_table = ensure_table(session, "dev", f"le.gacy{_SEP}sub", "u")
    ensure_table(session, "dev", "le.gacyz", "unrelated")
    on_namespace = _grant(session, principal, SecurableKind.NAMESPACE, "le.gacy")
    on_child = _grant(session, principal, SecurableKind.NAMESPACE, f"le.gacy{_SEP}sub")
    revoked = _grant(session, principal, SecurableKind.NAMESPACE, "le.gacy", revoked=True)
    on_table = _grant(session, principal, SecurableKind.TABLE, "le.gacy", table=("t", table_id))
    now = datetime.now(UTC)
    for policy in (
        RowFilter(
            id=uuid.uuid4(),
            principal_id=principal.id,
            environment="dev",
            namespace=f"le.gacy{_SEP}sub",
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
            namespace="le.gacy",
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

    renamed = _catalog(session).rename_namespace(
        principal, "dev", NamespacePath(("le.gacy",)), "le_gacy"
    )

    assert renamed == NamespacePath(("le_gacy",))
    paths = set(session.execute(select(Namespace.path)).scalars())
    assert paths == {"le_gacy", f"le_gacy{_SEP}sub", "le.gacyz"}
    moved = session.execute(select(Table).where(Table.id == table_id)).scalar_one()
    assert moved.name == "t"
    for grant, expected in (
        (on_namespace, "le_gacy"),
        (on_child, f"le_gacy{_SEP}sub"),
        (revoked, "le.gacy"),
        (on_table, "le_gacy"),
    ):
        session.refresh(grant)
        assert grant.namespace == expected
    assert set(session.execute(select(RowFilter.namespace)).scalars()) == {f"le_gacy{_SEP}sub"}
    assert set(session.execute(select(ColumnMask.namespace)).scalars()) == {"le_gacy"}
    (event,) = session.execute(
        select(AuditEvent).where(AuditEvent.event_type == AuditEventType.NAMESPACE_RENAMED)
    ).scalars()
    assert event.detail == {"namespace": "le.gacy", "renamed_to": "le_gacy", "moved_grants": 2}
    assert find_legacy_names(session) == [
        LegacyName("namespace", "dev", NamespacePath(("le.gacyz",)))
    ]


def test_a_path_with_only_namespaces_below_it_is_renamed(
    session: Session, principal: PrincipalRef
) -> None:
    """A namespace's parent need not have a row, and is still what the list names."""
    ensure_table(session, "dev", "gold", "orders")
    _namespace(session, "dev", f"parent.missing{_SEP}leaf")

    _catalog(session).rename_namespace(
        principal, "dev", NamespacePath(("parent.missing",)), "parent_missing"
    )

    assert f"parent_missing{_SEP}leaf" in set(session.execute(select(Namespace.path)).scalars())


def test_a_namespace_rename_needs_the_right_to_manage_the_environment(
    session: Session, principal: PrincipalRef
) -> None:
    """Every other right is not enough: the rename moves other people's namespace grants."""
    ensure_table(session, "dev", "le.gacy", "t")
    authz = ActionAllowList(
        *(action for action in Action if action is not Action.MANAGE_ENVIRONMENT)
    )

    with pytest.raises(PermissionDenied):
        _catalog(session, authz).rename_namespace(
            principal, "dev", NamespacePath(("le.gacy",)), "le_gacy"
        )

    assert "le.gacy" in set(session.execute(select(Namespace.path)).scalars())


@pytest.mark.parametrize(
    ("existing", "new_name", "error"),
    [
        ("taken", "taken", AlreadyExistsError),
        (f"taken{_SEP}below", "taken", AlreadyExistsError),
        (None, "still.dotted", ValidationError),
    ],
    ids=["taken", "taken-below", "dotted"],
)
def test_a_namespace_rename_is_refused_onto_a_taken_or_invalid_name(
    session: Session,
    principal: PrincipalRef,
    existing: str | None,
    new_name: str,
    error: type[Exception],
) -> None:
    """The new path must be free, at it and below it, and follow the rules of a new name."""
    ensure_table(session, "dev", "le.gacy", "t")
    if existing is not None:
        _namespace(session, "dev", existing)

    with pytest.raises(error):
        _catalog(session).rename_namespace(principal, "dev", NamespacePath(("le.gacy",)), new_name)


def test_a_missing_namespace_is_not_found(session: Session, principal: PrincipalRef) -> None:
    """Nothing at or below the path."""
    ensure_table(session, "dev", "gold", "orders")

    with pytest.raises(NotFoundError, match="not found"):
        _catalog(session).rename_namespace(principal, "dev", NamespacePath(("nope",)), "x")


def test_a_failed_write_is_a_conflict_that_names_no_statement(
    session: Session, principal: PrincipalRef
) -> None:
    """A race on the unique path is told in words, never as the database's statement."""
    ensure_table(session, "dev", "le.gacy", "t")

    def _fail(self: Session) -> None:
        raise IntegrityError("UPDATE namespaces SET path=?", {"path": "x"}, Exception("unique"))

    with mock.patch.object(Session, "commit", _fail), pytest.raises(ConflictError) as caught:
        _catalog(session).rename_namespace(principal, "dev", NamespacePath(("le.gacy",)), "le_gacy")

    assert "UPDATE" not in str(caught.value)
    assert "le_gacy" in str(caught.value)


# --- renaming a table --------------------------------------------------------------------------


def test_a_table_rename_is_audited_and_may_rename_a_view_when_asked(
    session: Session, principal: PrincipalRef
) -> None:
    """The platform route renames a view too; the Iceberg route still refuses one."""
    _, view_id = ensure_table(session, "dev", "gold", "v.1")
    view = session.execute(select(Table).where(Table.id == view_id)).scalar_one()
    view.table_type = TableType.VIEW
    session.commit()
    source = TableRef("dev", NamespacePath(("gold",)), "v.1")
    destination = TableRef("dev", NamespacePath(("gold",)), "v_1")
    catalog = _catalog(session)

    with pytest.raises(NotFoundError, match="is a view"):
        catalog.rename_table(principal, source, destination)
    assert catalog.rename_in_place(principal, source, "v_1") == destination

    assert session.execute(select(Table.name).where(Table.id == view_id)).scalar_one() == "v_1"
    (event,) = session.execute(
        select(AuditEvent).where(AuditEvent.event_type == AuditEventType.TABLE_RENAMED)
    ).scalars()
    assert event.detail == {"table": "gold.v.1", "renamed_to": "gold.v_1"}


def test_a_query_whose_names_have_at_most_one_dot_reads_nothing(
    session: Session, principal: PrincipalRef
) -> None:
    """Every such table's dotted name has two dots, so ``ns.table`` names need no statement."""
    ensure_table(session, "dev", "le.gacy", "t")
    statements: list[str] = []
    event.listen(session.get_bind(), "before_cursor_execute", _record(statements))

    assert legacy_tables_by_dotted(session, "dev", ["gold.orders", "x"]) == {}
    assert statements == []
    assert list(legacy_tables_by_dotted(session, "dev", ["gold.orders", "le.gacy.t"])) == [
        "le.gacy.t"
    ]
    assert len(statements) == 1


def _record(statements: list[str]) -> Callable[..., None]:
    """Build a listener that records every statement sent.

    Parameters
    ----------
    statements
        Gets each statement.

    Returns
    -------
    callable
        The listener.
    """

    def listen(_conn: object, _cursor: object, statement: str, *_args: object) -> None:
        statements.append(statement)

    return listen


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
