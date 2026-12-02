"""Names with a dot inside one part, from before dots were refused, and how to rename each.

A new namespace, table or view name cannot hold a dot (`lakana_core.identifiers`), since the
dotted form names a table everywhere: SQL, the CLI, the SDK and the platform API split it on
every dot. A catalog created before that rule may still hold such a name. No query can name its
table: ``"le.gacy".orders`` is split into ``le``, ``gacy`` and ``orders``, another table.

Such a name is renamed, not read another way. The dotted string stays the internal key of the
query path, the audit log and the API. This module finds what to rename and writes the command
that renames it, for each of the places that tell the operator: the server's log at start-up,
Needs your attention for an administrator (`lakana_core.home.attention`), the refusal of a
query that names such a table (`legacy_reference_refusal`, called by the worker) and the
refusal of its preview (`lakana_core.catalog.preview`).

What to rename is the outermost part with a dot: a namespace whose own last part has one (its
tables and child namespaces move with it), else a table whose own name has one. A namespace or
table below a namespace that is renamed first is not listed until then: its command would
name a path that the first rename changes.
"""

from __future__ import annotations

import shlex
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from lakana_core.auth import Action, AuthorizationService, PrincipalRef, Securable
from lakana_core.errors import UnsupportedTableError
from lakana_core.identifiers import NamespacePath, TableRef, shown
from lakana_core.models import LIVE_ENVIRONMENT, Environment, Namespace, Table

LegacyKind = Literal["namespace", "table"]
"""What is renamed: a namespace (with everything below it) or one table."""

KEEPS = "grants, row filters, column masks and history"
"""What a rename keeps, as every message says it."""


@dataclass(frozen=True)
class LegacyName:
    """A namespace or table to rename, because one of its parts holds a dot.

    Parameters
    ----------
    kind
        ``namespace``: the namespace's last part holds a dot and no part above it does.
        ``table``: the table's name holds a dot and no part of its namespace does.
    environment
        The environment's name.
    namespace
        The namespace renamed, or the table's namespace.
    table
        The table's name; `None` for a namespace.
    """

    kind: LegacyKind
    environment: str
    namespace: NamespacePath
    table: str | None = None

    @property
    def parts(self) -> tuple[str, ...]:
        """The name's parts, outermost first: the namespace's, then a table's own name."""
        if self.table is None:
            return self.namespace.parts
        return (*self.namespace.parts, self.table)

    def dotted(self) -> str:
        """Return the dotted form, as it is shown everywhere else.

        Returns
        -------
        str
            The parts joined by dots.
        """
        return ".".join(self.parts)

    def suggested_name(self) -> str:
        """Propose the new last part: the old one with each dot written as ``_``.

        Returns
        -------
        str
            The proposal. A name that the rules of a new name refuse for another reason is
            refused by the rename itself, with that reason; then choose another one.
        """
        return self.parts[-1].replace(".", "_")

    def command(self) -> str:
        """Write the command that renames it, every argument quoted for a POSIX shell.

        Returns
        -------
        str
            ``lakana ns rename --parts …`` or ``lakana table rename --parts …``: each part is
            its own argument, so a dot inside one is named exactly.
        """
        group = "ns" if self.kind == "namespace" else "table"
        return shlex.join(
            [
                "lakana",
                group,
                "rename",
                "--parts",
                *self.parts,
                "--to",
                self.suggested_name(),
                "--env",
                self.environment,
            ]
        )


def legacy_name_of(environment: str, namespace: NamespacePath, table: str) -> LegacyName | None:
    """Say what must be renamed so that a table can be named in a query.

    Parameters
    ----------
    environment
        The table's environment.
    namespace
        Its namespace.
    table
        Its name.

    Returns
    -------
    LegacyName or None
        The outermost namespace whose last part holds a dot; else the table, if its name holds
        one; else `None`.
    """
    for depth, part in enumerate(namespace.parts, start=1):
        if "." in part:
            return LegacyName("namespace", environment, NamespacePath(namespace.parts[:depth]))
    if "." in table:
        return LegacyName("table", environment, namespace, table)
    return None


def legacy_name_message(dotted: str, legacy: LegacyName) -> str:
    """Say that a table cannot be queried until a name is renamed, and how.

    Parameters
    ----------
    dotted
        The table's dotted name, as the query or the preview named it.
    legacy
        What to rename (`legacy_name_of`).

    Returns
    -------
    str
        The cause, what a rename keeps, who can run it (an administrator of the environment
        holds every right either rename needs) and the command.
    """
    if legacy.kind == "namespace":
        cause = (
            f"{shown(dotted)} is in the namespace {shown(legacy.dotted())}, whose name holds a "
            "dot, so no query can name it. Renaming the namespace keeps its tables' "
            f"{KEEPS}"
        )
    else:
        cause = (
            f"{shown(dotted)} has a dot in its name, so no query can name it. Renaming it keeps "
            f"its {KEEPS}"
        )
    return f"{cause}; an administrator of the environment can run: `{legacy.command()}`"


def find_legacy_names(session: Session) -> list[LegacyName]:
    """List every namespace and table of a live environment that must be renamed.

    Two statements, each reading only the rows whose name holds a dot.

    Parameters
    ----------
    session
        Database session; read only.

    Returns
    -------
    list of LegacyName
        One per name to rename (see the module), by environment and then by parts.
    """
    found: set[LegacyName] = set()
    namespaces = session.execute(
        select(Environment.name, Namespace.path)
        .join(Environment, Environment.id == Namespace.environment_id)
        .where(LIVE_ENVIRONMENT, Namespace.path.contains(".", autoescape=True))
    ).all()
    for environment, path in namespaces:
        legacy = legacy_name_of(environment, NamespacePath.parse(path), "")
        # The path holds a dot, so one of its parts does.
        assert legacy is not None  # nosec B101
        found.add(legacy)
    for environment, path, name in _dotted_tables(session, None):
        legacy = legacy_name_of(environment, NamespacePath.parse(path), name)
        # The name or the path holds a dot, so one of the parts does.
        assert legacy is not None  # nosec B101
        found.add(legacy)
    return sorted(found, key=lambda legacy: (legacy.environment, legacy.parts))


def _dotted_tables(session: Session, environment: str | None) -> Iterable[tuple[str, str, str]]:
    """Read the tables, views and artifacts with a dot in their name or their namespace's.

    Parameters
    ----------
    session
        Database session; read only.
    environment
        Only this environment's; `None` for every live environment.

    Returns
    -------
    iterable of (str, str, str)
        The environment's name, the namespace's stored path and the table's name.
    """
    statement = (
        select(Environment.name, Namespace.path, Table.name)
        .join(Namespace, Namespace.id == Table.namespace_id)
        .join(Environment, Environment.id == Namespace.environment_id)
        .where(
            LIVE_ENVIRONMENT,
            or_(
                Table.name.contains(".", autoescape=True),
                Namespace.path.contains(".", autoescape=True),
            ),
        )
    )
    if environment is not None:
        statement = statement.where(Environment.name == environment)
    return [(env, path, name) for env, path, name in session.execute(statement).all()]


def legacy_tables_by_dotted(
    session: Session, environment: str, dotted_refs: Sequence[str]
) -> Mapping[str, Sequence[TableRef]]:
    """Map the dotted name of each table of an environment that no query can name to the table.

    Read once per query by the worker, before it resolves the tables the query names. The
    dotted name of such a table has at least two dots (a namespace part and the table, one of
    them with a dot inside), so a query whose names have at most one dot each, the usual
    ``namespace.table``, reads nothing. Nothing is cached: an undrop or an environment's
    restore can bring such a name back.

    Parameters
    ----------
    session
        Database session; read only.
    environment
        The environment the query runs against.
    dotted_refs
        The dotted names the query references.

    Returns
    -------
    Mapping of str to sequence of TableRef
        Each dotted name to the tables that have it (``"a.b".c`` and ``a."b.c"`` share one);
        empty, without a statement, when no name has two dots.
    """
    found: dict[str, list[TableRef]] = {}
    if all(dotted.count(".") < 2 for dotted in dotted_refs):
        return found
    for env, path, name in _dotted_tables(session, environment):
        ref = TableRef(env, NamespacePath.parse(path), name)
        found.setdefault(ref.dotted(), []).append(ref)
    return found


def legacy_reference_refusal(
    authz: AuthorizationService,
    p: PrincipalRef,
    dotted: str,
    legacy: Mapping[str, Sequence[TableRef]],
) -> None:
    """Refuse a query's reference that means a table whose name holds a dot in one part.

    The query path splits a dotted name on every dot, so such a table would be read as
    another one, or as none. The refusal names the table and the rename command, and is given
    only to a caller who may read that table (`permits`, which records nothing); anyone else
    gets the ordinary answer for the name as it is split, which tells them nothing about it.

    Parameters
    ----------
    authz
        Authorization service.
    p
        The reader.
    dotted
        A dotted name the query references (`extract_table_refs`).
    legacy
        The environment's tables with a dot in one part (`legacy_tables_by_dotted`).

    Raises
    ------
    UnsupportedTableError
        If a table with a dot in one part has this dotted name and `p` may read it; the text
        is `legacy_name_message`.
    """
    for ref in legacy.get(dotted, ()):
        scope = Securable.table_scope(ref.environment, ref.namespace, ref.name)
        if authz.permits(p, Action.READ_TABLE, scope):
            found = legacy_name_of(ref.environment, ref.namespace, ref.name)
            # Every ref in the map has a dot in one part, so `found` is never `None`.
            assert found is not None  # nosec B101
            raise UnsupportedTableError(legacy_name_message(dotted, found))


def legacy_names_warning(session: Session) -> str | None:
    """Write the start-up warning that names every name to rename, with its command.

    Parameters
    ----------
    session
        Database session; read only.

    Returns
    -------
    str or None
        One warning, a line per name; `None` when there is none.
    """
    found = find_legacy_names(session)
    if not found:
        return None
    lines = [
        f"- {shown(legacy.environment)}: {legacy.kind} {shown(legacy.dotted())}: {legacy.command()}"
        for legacy in found
    ]
    return (
        f"{len(found)} name(s) hold a dot inside one part, so no query can name their tables "
        f"(queries of them are refused; everything else works). Rename each; a rename keeps "
        f"{KEEPS}. An administrator also sees them in Needs your attention on Home.\n"
        + "\n".join(lines)
    )
