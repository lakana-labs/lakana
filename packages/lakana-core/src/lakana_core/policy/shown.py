"""How a listing shows a row filter or column mask: its current column names, and `bound`.

A bound policy follows its columns by field id, so the text stored with it may name a column
by a name the table no longer has. A listing shows the names the table has now; the stored text
is untouched. This is display only: a read judges the policy itself
(`field_binding.resolve_expression`).
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from functools import partial
from typing import Generic, TypeVar

from pyiceberg.types import NestedField
from sqlalchemy import select
from sqlalchemy.orm import Session

from lakana_core.access.managed import guard_change
from lakana_core.auth import Action, AuthorizationService, PrincipalRef, Securable
from lakana_core.errors import ValidationError
from lakana_core.identifiers import NamespacePath, TableRef
from lakana_core.identity.named import group_named, principal_named, subject_place_sorts
from lakana_core.models import ColumnMask, RowFilter
from lakana_core.pagination import (
    Page,
    SortField,
    SortKey,
    name_order,
    newest_or_sorted,
    parse_sort,
)
from lakana_core.policy.columns import ColumnSource, PolicyTarget
from lakana_core.policy.field_binding import (
    BOUND_STATES,
    FIELD_IDS,
    PolicySchema,
    resolve_expression,
)
from lakana_core.policy.own import refuse_reading_masked_columns
from lakana_core.policy.table_lock import lock_policy_tables


@dataclass(frozen=True)
class ShownPolicy:
    """A policy as a listing shows it.

    Parameters
    ----------
    expression
        The expression in the table's current column names; as written when the policy is not
        bound, its field is gone, or the table's schema could not be read.
    column
        A mask's column in the table's current name, as written in the same cases; `None` for a
        row filter.
    bound
        Whether the policy follows its columns (a raw table's by name); `False` for one from
        before 0.22 that came back with a restored table, under which every read is refused.
    """

    expression: str
    column: str | None
    bound: bool


def _shown(row: RowFilter | ColumnMask, fields: Sequence[NestedField] | None) -> ShownPolicy:
    """Show one policy.

    Parameters
    ----------
    row
        The policy.
    fields
        The top-level fields of its table's current schema; `None` when they cannot be read.

    Returns
    -------
    ShownPolicy
        The policy in current names when it is bound by field id, every field is there and a
        column was renamed; otherwise as written.
    """
    column = row.column if isinstance(row, ColumnMask) else None
    as_written = ShownPolicy(row.expression, column, row.binding in BOUND_STATES)
    if row.binding != FIELD_IDS or fields is None:
        return as_written
    try:
        resolved = resolve_expression(
            row.expression,
            row.field_ids,
            column=column,
            column_field_id=row.column_field_id if isinstance(row, ColumnMask) else None,
            schema=PolicySchema.of(fields),
        )
    except ValidationError:
        return as_written
    if resolved.gone:
        return as_written
    if all(now.casefold() == written.casefold() for written, now in resolved.names.items()):
        # Nothing was renamed (a case-only difference is the same column): the text as written.
        return as_written
    return ShownPolicy(
        resolved.expression, None if column is None else resolved.names[column], True
    )


def shown_policies(
    rows: Sequence[RowFilter | ColumnMask],
    fields_of: Callable[[uuid.UUID], Sequence[NestedField] | None],
) -> dict[uuid.UUID, ShownPolicy]:
    """Show policies in the current column names of their tables.

    Parameters
    ----------
    rows
        The policies to show.
    fields_of
        A table's current top-level fields, or `None` when they cannot be read; called once
        per table.

    Returns
    -------
    dict
        Each row's id to how it is shown.
    """
    read: dict[uuid.UUID, Sequence[NestedField] | None] = {}
    found: dict[uuid.UUID, ShownPolicy] = {}
    for row in rows:
        fields = None
        if row.binding == FIELD_IDS and row.table_id is not None:
            if row.table_id not in read:
                read[row.table_id] = fields_of(row.table_id)
            fields = read[row.table_id]
        found[row.id] = _shown(row, fields)
    return found


_Policy = TypeVar("_Policy", RowFilter, ColumnMask)

ROW_FILTER_SORTS: dict[str, bool] = {"created": True, "who": False, "on": False}
"""The fields the row filters sort by, each with whether it runs from the largest down by
default: the newest first; whom and where from A."""

COLUMN_MASK_SORTS: dict[str, bool] = {**ROW_FILTER_SORTS, "column": False}
"""The fields the column masks sort by: a row filter's, and the masked column from A."""


class PolicyShowing(Generic[_Policy]):
    """The methods the row filter and column mask services share, written once."""

    _catalog: ColumnSource
    _session: Session
    _authz: AuthorizationService
    _model: type[_Policy]
    _list_kind: str
    _sorts: dict[str, bool]

    def list_page(
        self,
        p: PrincipalRef,
        *,
        principal_name: str | None = None,
        group_name: str | None = None,
        environment: str | None = None,
        namespace: str | None = None,
        table: str | None = None,
        limit: int = 100,
        cursor: str | None = None,
        sort: str | None = None,
        order: str | None = None,
    ) -> Page[_Policy]:
        """List active policies of this kind, newest first, one page at a time.

        Every filter is optional, and they combine with AND. Each matches exactly: `environment`
        alone lists that environment's policies, with `namespace` that namespace's, and with
        `table` that table's.

        Parameters
        ----------
        p
            The acting principal.
        principal_name
            Only policies made to this principal.
        group_name
            Only policies made to this group.
        environment
            Only policies in this environment.
        namespace
            Only policies on tables of this namespace (unit-separator-joined); needs
            `environment`.
        table
            Only policies on this table; needs `namespace`.
        limit
            Most policies returned.
        cursor
            The `next_cursor` of the previous page. Send the same filters and sort with every
            page.
        sort
            What the list is sorted by: ``created`` (the default), ``who`` (the principal's or
            group's name), ``on`` (the environment, then the namespace, then the table) or, for
            column masks, ``column``; the policies of one value newest first.
        order
            ``asc`` or ``desc``; by default ``desc`` for ``created``, ``asc`` for the others.

        Returns
        -------
        Page
            The policies by time created, newest first, equal times by id (or in the sort asked
            for), and the cursor of the next page.

        Raises
        ------
        PermissionDenied
            If the acting principal may not manage policies; asked before any name is looked
            up, so an unknown name is not told apart from a known one.
        ValidationError
            If both `principal_name` and `group_name` are given, `table` without `namespace`,
            `namespace` without `environment`, `limit` is below 1, `sort` or `order` is
            unknown, or `cursor` is not one this server issued for this list in this sort.
        NotFoundError
            If no principal has `principal_name`, or no group has `group_name`.
        """
        self._authz.authorize(p, Action.MANAGE_POLICY, Securable.instance_scope())
        chosen = parse_sort(sort, order, self._sorts, "created")
        if principal_name is not None and group_name is not None:
            raise ValidationError(
                "Pass at most one of `principal_name` and `group_name`: a policy is made to a "
                "principal or to a group, never to both."
            )
        if (table is not None and namespace is None) or (
            namespace is not None and environment is None
        ):
            raise ValidationError(
                "Name the environment with `namespace`, and the namespace with `table`."
            )
        model = self._model
        query = select(model).where(model.revoked_at.is_(None))
        if principal_name is not None:
            query = query.where(
                model.principal_id == principal_named(self._session, principal_name).id
            )
        if group_name is not None:
            query = query.where(model.group_id == group_named(self._session, group_name).id)
        if environment is not None:
            query = query.where(model.environment == environment)
        if namespace is not None:
            query = query.where(model.namespace == namespace)
        if table is not None:
            query = query.where(model.table == table)
        fields = subject_place_sorts(
            self._session,
            newest="created",
            at=model.created_at,
            principal_id=model.principal_id,
            group_id=model.group_id,
            place=(model.environment, model.namespace, model.table),
        )
        if issubclass(model, ColumnMask):
            fields["column"] = SortField(
                (SortKey(name_order(self._session, model.column), str), fields["who"].keys[1]),
                descending=False,
            )
        return newest_or_sorted(
            self._session,
            query,
            kind=self._list_kind,
            sort=chosen,
            fields=fields,
            newest="created",
            at=model.created_at,
            row_id=model.id,
            limit=limit,
            cursor=cursor,
        )

    def _lock_and_check(
        self,
        p: PrincipalRef,
        target: PolicyTarget,
        *,
        environment: str,
        namespace: str,
        table: str,
        principal_id: uuid.UUID | None,
        group_id: uuid.UUID | None,
        kind: str,
        columns: Iterable[str],
    ) -> NamespacePath:
        """Lock a new policy's table, then judge the policy by what is there.

        Parameters
        ----------
        p
            The acting principal, already authorized to manage policies.
        target
            What the policy's own checks found.
        environment
            The environment of the table.
        namespace
            Its namespace, in the joined storage form.
        table
            Its name.
        principal_id
            The principal the policy is for.
        group_id
            The group it is for.
        kind
            ``row filter`` or ``column mask``.
        columns
            The columns its text reads, without a mask's own.

        Returns
        -------
        NamespacePath
            The namespace.
        """
        path = NamespacePath.parse(namespace)
        ref = TableRef(environment=environment, namespace=path, name=table)
        lock_policy_tables(self._session, [(target.environment_id, target.table_id, ref)])
        refuse_reading_masked_columns(
            self._session,
            self._authz,
            p,
            ref,
            target.table_id,
            principal_id=principal_id,
            group_id=group_id,
            kind=kind,
            columns=columns,
            field_ids=target.binding.field_ids,
        )
        return path

    def _guard(self, p: PrincipalRef, environment: str, change: str) -> None:
        """Guard a change of a policy in a scope an access file may manage (#46).

        Parameters
        ----------
        p
            The acting principal, already authorized to manage policies.
        environment
            The policy's environment.
        change
            What is changed.
        """
        guard_change(
            self._session,
            p,
            environment=environment,
            change=change,
            authz=self._authz,
            action=Action.MANAGE_POLICY,
        )

    def shown(
        self, p: PrincipalRef, rows: Sequence[RowFilter] | Sequence[ColumnMask]
    ) -> dict[uuid.UUID, ShownPolicy]:
        """Show policies in the current column names of their tables.

        Parameters
        ----------
        p
            The acting principal, who listed the rows; reading the columns checks `MANAGE_POLICY`
            again.
        rows
            The row filters or the column masks to show.

        Returns
        -------
        dict
            Each row's id to how a listing shows it (`ShownPolicy`).

        Raises
        ------
        PermissionDenied
            If `p` may not manage policies.
        """
        return shown_policies(rows, partial(self._catalog.policy_fields, p))
