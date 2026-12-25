"""Resolving the row filters and column masks that apply to a (principal, table) pair."""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

import sqlglot.expressions as exp
from sqlalchemy import ColumnElement, Select, or_, select
from sqlalchemy.orm import Session

from lakana_core import sql_dialect
from lakana_core.auth import PrincipalRef
from lakana_core.identifiers import TableRef
from lakana_core.models import ColumnMask, Group, GroupMembership, RowFilter
from lakana_core.policy.expressions import HAS_GROUP
from lakana_core.policy.field_binding import (
    BOUND_STATES,
    BY_NAME,
    FIELD_IDS,
    PolicySchema,
    UnreadablePolicyError,
    bound_field_ids,
    resolve_expression,
)
from lakana_core.policy.field_binding import (
    UNREADABLE_POLICY_MESSAGE as UNREADABLE_POLICY_MESSAGE,
)
from lakana_core.sql_syntax import SQL_SYNTAX_ERRORS


@dataclass(frozen=True)
class ResolvedPolicy:
    """The row filters and column masks that apply to one (principal, table) pair.

    Parameters
    ----------
    row_filters
        Every applicable filter's predicate, already substituted for the
        requesting principal — the caller (`query_rewrite.rewrite_query`)
        ANDs them together.
    column_masks
        Column name to its applicable, already-substituted mask expression.
        A column with no entry has no mask.
    typed_masks
        The columns whose applicable masks were all checked against the column's type when they
        were created (`ColumnMask.type_checked`). Only these are cast to the column's type on a
        read, the `NULL` of two masks on one column included; a mask of an earlier release is
        used as written.
    gone
        With a schema: the first (without regard to case) name, as written, of a column a
        bound policy uses whose field the table no longer has; the read is refused. `None`
        when every bound policy resolved, and always without a schema.
    masked_field_ids
        The field id of the column of every applicable mask bound to field ids.
    masked_names
        The casefolded column of every other applicable mask: one on a table without field ids.
    """

    row_filters: list[str] = field(default_factory=list)
    column_masks: dict[str, str] = field(default_factory=dict)
    typed_masks: frozenset[str] = frozenset()
    gone: str | None = None
    masked_field_ids: frozenset[int] = frozenset()
    masked_names: frozenset[str] = frozenset()


def _by_case(name: str) -> tuple[str, str]:
    """Order names without regard to case, ties by the name itself.

    Parameters
    ----------
    name
        A column name.

    Returns
    -------
    tuple of str
        The sort key.
    """
    return name.casefold(), name


def _resolved_text(
    row: RowFilter | ColumnMask, schema: PolicySchema | None
) -> tuple[str, str | None, tuple[str, ...]]:
    """Give a row's expression, and a mask's column, in the names of the schema read.

    Parameters
    ----------
    row
        The stored policy.
    schema
        The schema read; `None` for a caller that only asks whether a policy applies.

    Returns
    -------
    tuple
        The expression, a mask's column (`None` for a row filter), and the written names whose
        field is gone. Without a schema, or for a row not bound to field ids, the text and
        column as written.

    Raises
    ------
    UnreadablePolicyError
        If the binding state is none of `BOUND_STATES`, or the stored binding or expression of
        a bound row cannot be read (fail closed), with or without a schema; with a schema, also
        if the row is bound by name, as an Iceberg table is read by field id and a rename may
        have given the name to another column.
    """
    if row.binding not in BOUND_STATES or (row.binding == BY_NAME and schema is not None):
        raise UnreadablePolicyError
    column = row.column if isinstance(row, ColumnMask) else None
    if row.binding != FIELD_IDS:
        return row.expression, column, ()
    column_field_id = row.column_field_id if isinstance(row, ColumnMask) else None
    if schema is None:
        bound_field_ids(row.field_ids, column=column, column_field_id=column_field_id)
        return row.expression, column, ()
    resolved = resolve_expression(
        row.expression,
        row.field_ids,
        column=column,
        column_field_id=column_field_id,
        schema=schema,
    )
    return (
        resolved.expression,
        resolved.names.get(column, column) if column is not None else None,
        resolved.gone,
    )


def _substitute_context_functions(
    expression: str, *, principal_name: str, member_group_names: set[str], dialect: str = "duckdb"
) -> str:
    """Replace context-function calls in a stored expression with literal values.

    Parameters
    ----------
    expression
        A row-filter/column-mask expression, already validated once at
        write time by `lakana_core.policy.expressions.validate_restricted_expression`
        — trusted here, not re-validated.
    principal_name
        The requesting principal's name, substituted for `current_user()`.
    member_group_names
        Every group the requesting principal directly belongs to,
        substituted for `has_group(name)`.
    dialect
        The SQL dialect to parse and render `expression` as.

    Returns
    -------
    str
        `expression` rendered as SQL text, with every context function
        replaced by a literal — safe to splice directly into generated SQL,
        since `exp.Literal.string`/`exp.true`/`exp.false` render through
        sqlglot's own escaping (a literal embedding a single quote is
        doubled, the SQL-standard escape — never through raw string
        interpolation, which is exactly how an attacker-influenced
        principal name would become a SQL injection).

    Raises
    ------
    UnreadablePolicyError
        If the stored expression no longer parses; the message names none of
        its text (`UNREADABLE_POLICY_MESSAGE`).
    """
    try:
        parsed = sql_dialect.parse_one(expression, dialect=dialect, into=exp.Condition)
    except SQL_SYNTAX_ERRORS as exc:
        raise UnreadablePolicyError from exc
    for node in list(parsed.walk()):
        if isinstance(node, exp.CurrentUser):
            replacement: exp.Expression = exp.Literal.string(principal_name)
        elif isinstance(node, exp.Anonymous):
            # `.name`, not `.this` — for a quoted function name `.this` can
            # be an `exp.Identifier` object rather than a plain string
            # (the policy validator hit the same trap). Any call other than
            # `has_group` is left untouched rather than assumed to be one:
            # this function is what turns a stored policy into the literal
            # text spliced into generated SQL, so it does not trust that an
            # `exp.Anonymous` node it sees was already validated — even
            # though today it always has been, by
            # `validate_restricted_expression` at write time.
            if node.name.lower() != HAS_GROUP:
                continue
            args = node.expressions
            if len(args) != 1 or not isinstance(args[0], exp.Literal) or not args[0].is_string:
                continue
            group_name = args[0].this
            replacement = exp.true() if group_name in member_group_names else exp.false()
        else:
            continue
        # `node.replace(...)` mutates `node`'s parent to point at the
        # replacement — a no-op when `node` IS the tree's own root (a bare
        # `current_user()` or `has_group(...)` expression with nothing
        # around it), since a root has no parent to update. Verified
        # directly against sqlglot 30.18.0: replacing a root-level
        # `exp.Anonymous`/`exp.CurrentUser` left `parsed.sql()` rendering
        # the ORIGINAL, un-substituted text. Reassigning `parsed` itself in
        # that case is what actually fixes it.
        if node is parsed:
            parsed = replacement
        else:
            node.replace(replacement)
    try:
        return sql_dialect.render(parsed, dialect)
    except SQL_SYNTAX_ERRORS as exc:
        raise UnreadablePolicyError from exc


def _applies_to(
    model: type[RowFilter] | type[ColumnMask],
    principal: PrincipalRef,
    group_ids: Sequence[uuid.UUID],
) -> ColumnElement[bool]:
    """Say, as a condition, which policies apply to a principal: the one place that decides it.

    Parameters
    ----------
    model
        The kind of policy.
    principal
        The principal.
    group_ids
        Its groups. A group has no groups of its own, so these are all of them.

    Returns
    -------
    ColumnElement of bool
        True for a policy made for the principal or for one of the groups.
    """
    direct = model.principal_id == principal.id
    return or_(direct, model.group_id.in_(group_ids)) if group_ids else direct


class PolicyResolver:
    """Resolve applicable row filters and column masks for a principal and table.

    Parameters
    ----------
    session
        Database session to query policies and group memberships from.
    """

    def __init__(self, session: Session) -> None:
        self._session = session

    def resolve(
        self,
        principal: PrincipalRef,
        ref: TableRef,
        *,
        table_id: uuid.UUID | None = None,
        schema: PolicySchema | None = None,
    ) -> ResolvedPolicy:
        """Resolve every active policy covering `ref` for `principal`.

        Parameters
        ----------
        principal
            The requesting principal.
        ref
            The table being read.
        table_id
            The id of the table actually being read, if the caller already
            resolved it. When given, this is used directly and `ref` is
            never re-resolved by name. A caller that loaded its table row
            once (for example `lakana_worker.pipeline._resolve_sources`,
            which needs the row before it can even ask for the table's
            type) and then called this a moment later used to re-resolve
            `ref`'s name to an id independently, in a second, unrelated
            statement — a table rename racing between the two reads could
            make that second lookup land on a *different* table than the
            one actually being queried, applying that other table's
            policies (or none) to this read. Passing the id the
            caller already has closes that window; `None` (the default)
            preserves the by-name resolution for callers with no row of
            their own to draw an id from.
        schema
            The fields the read projects and the table's current ones. Given, every policy
            bound to field ids is rewritten to the names of the read, and one whose field is
            gone is named in `ResolvedPolicy.gone`. `None` for a caller that only asks whether
            a policy applies: the text is returned as written.

        Returns
        -------
        ResolvedPolicy
            Row filters (one predicate per applicable filter, direct or via
            any group) and column masks (exactly one applicable mask per
            column; two or more applicable masks on the same column
            collapse to `NULL` — nesting them is neither simple nor
            obviously safer). Empty when
            `table_id` was not given and `ref` does not resolve to an
            existing table — an unresolvable table has no id
            for a policy to be bound to, so it can never have one apply.

        Raises
        ------
        UnreadablePolicyError
            If a stored policy, its binding or its binding state cannot be read
            (`UNREADABLE_POLICY_MESSAGE`).
        """
        if table_id is None:
            # Imported here because `lakana_core.catalog` imports this module at load time, so a
            # module-level import made this module fail as the first import of a process.
            from lakana_core.catalog.identity import resolve_table_id

            table_id = resolve_table_id(
                self._session, ref.environment, ref.namespace.joined(), ref.name
            )
        if table_id is None:
            return ResolvedPolicy()
        group_ids, member_group_names = self._groups_of(principal)
        filter_rows, mask_rows = self._policy_rows(principal, group_ids, [table_id])
        return _resolved(principal, filter_rows, mask_rows, member_group_names, schema)

    def resolve_each(
        self, principal: PrincipalRef, table_ids: Iterable[uuid.UUID]
    ) -> dict[uuid.UUID, ResolvedPolicy | UnreadablePolicyError]:
        """Resolve the policies of many tables for one principal, as `resolve` would, at once.

        Four statements however many tables: the principal's groups, their names, and the row
        filters and column masks of every table. Each table is then resolved exactly as
        `resolve` resolves it without a schema.

        Parameters
        ----------
        principal
            The requesting principal.
        table_ids
            The tables' ids.

        Returns
        -------
        dict
            Each table's id to what `resolve(principal, ref, table_id=...)` returns, or to the
            `UnreadablePolicyError` it raises.
        """
        wanted = list(dict.fromkeys(table_ids))
        if not wanted:
            return {}
        group_ids, member_group_names = self._groups_of(principal)
        filter_rows, mask_rows = self._policy_rows(principal, group_ids, wanted)
        filters_of: defaultdict[uuid.UUID | None, list[RowFilter]] = defaultdict(list)
        masks_of: defaultdict[uuid.UUID | None, list[ColumnMask]] = defaultdict(list)
        for row in filter_rows:
            filters_of[row.table_id].append(row)
        for row in mask_rows:
            masks_of[row.table_id].append(row)
        resolved: dict[uuid.UUID, ResolvedPolicy | UnreadablePolicyError] = {}
        for table_id in wanted:
            try:
                resolved[table_id] = _resolved(
                    principal,
                    filters_of[table_id],
                    masks_of[table_id],
                    member_group_names,
                    None,
                )
            except UnreadablePolicyError as exc:
                resolved[table_id] = exc
        return resolved

    def any_applies(
        self,
        principal: PrincipalRef,
        *,
        policy_id: uuid.UUID | None = None,
        table_id: uuid.UUID | Select[uuid.UUID] | None = None,
        environment_id: uuid.UUID | None = None,
    ) -> bool:
        """Say whether an active policy applies to a principal, by whom the policy names.

        The policy's text and binding are not looked at, so one that cannot be read any more
        still counts.

        Parameters
        ----------
        principal
            The principal.
        policy_id
            Only the policy with this id.
        table_id
            Only policies on this table, or on the tables a query selects.
        environment_id
            Only policies on tables of this environment.

        Returns
        -------
        bool
            Whether a row filter or column mask within every given limit applies.
        """
        group_ids, _ = self._groups_of(principal)
        for model in (RowFilter, ColumnMask):
            query = select(model.id).where(
                model.revoked_at.is_(None), _applies_to(model, principal, group_ids)
            )
            if policy_id is not None:
                query = query.where(model.id == policy_id)
            if table_id is not None:
                query = query.where(
                    model.table_id.in_(table_id)
                    if isinstance(table_id, Select)
                    else model.table_id == table_id
                )
            if environment_id is not None:
                query = query.where(model.environment_id == environment_id)
            if self._session.execute(query.limit(1)).first() is not None:
                return True
        return False

    def any_names(
        self,
        principal: PrincipalRef,
        subjects: Iterable[tuple[uuid.UUID | None, uuid.UUID | None]],
    ) -> bool:
        """Say whether a policy for one of these subjects would apply to a principal.

        Parameters
        ----------
        principal
            The principal.
        subjects
            Whom each policy is for: the id of a principal and `None`, or `None` and the id of
            a group.

        Returns
        -------
        bool
            Whether one of the subjects is the principal or one of its groups.
        """
        named = list(subjects)
        if any(principal_id == principal.id for principal_id, _ in named):
            return True
        groups = {group_id for _, group_id in named if group_id is not None}
        return bool(groups) and not groups.isdisjoint(self._groups_of(principal)[0])

    def _groups_of(self, principal: PrincipalRef) -> tuple[list[uuid.UUID], set[str]]:
        """Read the principal's groups.

        Parameters
        ----------
        principal
            The requesting principal.

        Returns
        -------
        tuple
            The ids of its groups and their names.
        """
        group_ids = list(
            self._session.execute(
                select(GroupMembership.group_id).where(GroupMembership.principal_id == principal.id)
            )
            .scalars()
            .all()
        )
        member_group_names = (
            set(
                self._session.execute(select(Group.name).where(Group.id.in_(group_ids)))
                .scalars()
                .all()
            )
            if group_ids
            else set()
        )
        return group_ids, member_group_names

    def _policy_rows(
        self, principal: PrincipalRef, group_ids: list[uuid.UUID], table_ids: list[uuid.UUID]
    ) -> tuple[Sequence[RowFilter], Sequence[ColumnMask]]:
        """Read the active row filters and column masks of some tables that apply to a principal.

        Parameters
        ----------
        principal
            The requesting principal.
        group_ids
            Its groups.
        table_ids
            The tables.

        Returns
        -------
        tuple
            The row filters and the column masks, directly or through a group.
        """
        filter_rows = (
            self._session.execute(
                select(RowFilter).where(
                    RowFilter.table_id.in_(table_ids),
                    RowFilter.revoked_at.is_(None),
                    _applies_to(RowFilter, principal, group_ids),
                )
            )
            .scalars()
            .all()
        )
        mask_rows = (
            self._session.execute(
                select(ColumnMask).where(
                    ColumnMask.table_id.in_(table_ids),
                    ColumnMask.revoked_at.is_(None),
                    _applies_to(ColumnMask, principal, group_ids),
                )
            )
            .scalars()
            .all()
        )
        return filter_rows, mask_rows


def _resolved(
    principal: PrincipalRef,
    filter_rows: Sequence[RowFilter],
    mask_rows: Sequence[ColumnMask],
    member_group_names: set[str],
    schema: PolicySchema | None,
) -> ResolvedPolicy:
    """Resolve one table's policy rows for a principal.

    Parameters
    ----------
    principal
        The requesting principal.
    filter_rows
        The table's row filters that apply to the principal.
    mask_rows
        Its column masks that apply to the principal.
    member_group_names
        The names of the principal's groups.
    schema
        As `PolicyResolver.resolve` takes it.

    Returns
    -------
    ResolvedPolicy
        As `PolicyResolver.resolve` returns it.

    Raises
    ------
    UnreadablePolicyError
        If a stored policy, its binding or its binding state cannot be read.
    """
    gone: list[str] = []
    row_filters: list[str] = []
    for row in filter_rows:
        text, _, row_gone = _resolved_text(row, schema)
        gone.extend(row_gone)
        if not row_gone:
            row_filters.append(
                _substitute_context_functions(
                    text, principal_name=principal.name, member_group_names=member_group_names
                )
            )
    # Masks are grouped by their column without regard to case, as the database matches
    # it: two masks on the same column, spelled two ways, are two masks
    # on it. The first row's spelling (by id, so it never changes) is the key.
    by_column: dict[str, tuple[str, list[tuple[ColumnMask, str]]]] = {}
    for row in sorted(mask_rows, key=lambda each: str(each.id)):
        text, key, row_gone = _resolved_text(row, schema)
        gone.extend(row_gone)
        if not row_gone and key is not None:
            by_column.setdefault(key.lower(), (key, []))[1].append((row, text))
    column_masks = {
        key: (
            _substitute_context_functions(
                rows[0][1],
                principal_name=principal.name,
                member_group_names=member_group_names,
            )
            if len(rows) == 1
            else "NULL"
        )
        for key, rows in by_column.values()
    }
    typed_masks = frozenset(
        key for key, rows in by_column.values() if all(row.type_checked for row, _ in rows)
    )
    masked_field_ids = frozenset(
        row.column_field_id
        for row in mask_rows
        if row.binding == FIELD_IDS and row.column_field_id is not None
    )
    masked_names = frozenset(row.column.casefold() for row in mask_rows if row.binding != FIELD_IDS)
    return ResolvedPolicy(
        row_filters=row_filters,
        column_masks=column_masks,
        typed_masks=typed_masks,
        gone=min(gone, key=_by_case) if gone else None,
        masked_field_ids=masked_field_ids,
        masked_names=masked_names,
    )
