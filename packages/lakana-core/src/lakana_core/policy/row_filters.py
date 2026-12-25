"""Row filter creation, listing, and revocation."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from lakana_core.audit.service import AuditService
from lakana_core.auth import AuthorizationService, PrincipalRef, Securable, SecurableKind
from lakana_core.errors import NotFoundError, ValidationError
from lakana_core.identifiers import NamespacePath, TableRef
from lakana_core.identity.named import group_named, principal_named
from lakana_core.models import AuditEventType, Group, Principal, RowFilter
from lakana_core.policy.columns import (
    ColumnSource,
    PolicyTarget,
    authorize_policy_change,
    binding_for,
    list_columns,
    policy_table,
    read_table_description,
    type_checks_apply,
    validate_for_table,
)
from lakana_core.policy.expression_types import (
    check_expression_types,
    refuse_zoned_literal_without_types,
)
from lakana_core.policy.expressions import columns_of
from lakana_core.policy.field_binding import FIELD_IDS, PolicyBinding
from lakana_core.policy.own import refuse_revoking_own_policy
from lakana_core.policy.shown import ROW_FILTER_SORTS, PolicyShowing


def _check_columns_exist(
    catalog: ColumnSource, p: PrincipalRef, ref: TableRef, environment: str, expression: str
) -> tuple[int | None, PolicyBinding]:
    """Refuse a row filter that reads a missing column or mixes types; bind it to the table.

    The comparison ignores letter case, as the database does when the filter runs, so a
    filter accepted here is a filter the query path can apply. Then it checks the filter's types
    against the same columns (`check_expression_types`), unless the table is a CSV or JSON file
    (`type_checks_apply`), so the schema id recorded is the one
    whose types were checked. A filter that reads no column (`TRUE`, `has_group('staff')`) has no
    column to look up and does not read the table; its types are still checked.

    Parameters
    ----------
    catalog
        Where to read the table's current columns from.
    p
        The acting principal, already authorized to manage policies.
    ref
        The table the filter is for.
    environment
        Its environment, named in the message.
    expression
        The filter, already validated: every column in it is a bare name.

    Returns
    -------
    tuple of int or None and PolicyBinding
        The id of the table's current schema as read for this check, so that the filter records
        the schema whose columns were checked (`None` for a filter that reads no column and for
        a table without field ids), and the binding of its columns to the field ids of that same
        read.

    Raises
    ------
    ValidationError
        If the filter reads a column the table does not have; the message names the first such
        column in alphabetical order, so it is the same on every attempt, and lists the table's
        columns; or if the filter compares values of different types or uses a non-boolean as a
        condition (the message names the column, both types and what to write instead).
    """
    wanted = columns_of(expression)
    if not wanted:
        check_expression_types(expression, kind="filter", columns=[])
        return None, PolicyBinding(FIELD_IDS, {}, None)
    description = read_table_description(catalog, p, ref, policy="row filter")
    names = [spec.name for spec in description.columns]
    have = {name.lower() for name in names}
    for column in sorted(wanted, key=str.lower):
        if column.lower() in have:
            continue
        dotted = f"{ref.namespace}.{ref.name}"
        message = (
            f"Table {dotted!r} in environment {environment!r} has no column "
            f"{column!r}, which the row filter reads. {list_columns(names)}"
        )
        if names:
            message += " Check the spelling."
        raise ValidationError(message)
    if type_checks_apply(description):
        check_expression_types(expression, kind="filter", columns=description.columns)
    else:
        refuse_zoned_literal_without_types(
            expression, kind="filter", table=f"{ref.namespace}.{ref.name}"
        )
    return description.schema_id, binding_for(description, wanted)


class RowFilterService(PolicyShowing[RowFilter]):
    """Create, list, and revoke row filters.

    Parameters
    ----------
    session
        Database session. Each mutating method commits internally.
    authz
        Authorization service consulted before every operation, including
        the list methods — matching `GrantService`'s precedent of gating
        list operations the same as mutations.
    catalog
        Where `create` reads a table's current columns from, so a filter on a column the
        table does not have is refused whoever calls it. `CatalogService` is one.
    """

    _model = RowFilter
    _list_kind = "row-filters"
    _sorts = ROW_FILTER_SORTS

    def __init__(
        self, session: Session, authz: AuthorizationService, catalog: ColumnSource
    ) -> None:
        self._session = session
        self._authz = authz
        self._catalog = catalog

    def _subject_name(self, row: RowFilter) -> str:
        """Resolve a row filter's own subject (principal or group) to its name.

        Parameters
        ----------
        row
            The row filter whose `principal_id`/`group_id` to resolve.

        Returns
        -------
        str
            The name of whichever subject the row is bound to.
        """
        if row.principal_id is not None:
            principal = self._session.get(Principal, row.principal_id)
            assert principal is not None  # nosec B101 -- FK guarantees the row still exists
            return principal.name
        group = self._session.get(Group, row.group_id)
        assert group is not None  # nosec B101 -- FK guarantees the row still exists
        return group.name

    def check_target(
        self, p: PrincipalRef, *, environment: str, namespace: str, table: str, expression: str
    ) -> PolicyTarget:
        """Run every check `create` runs on a filter's table and expression, writing nothing.

        `create` calls it after authorizing; an access file plan (#46) calls it after its own
        authorization, so a planned filter is refused exactly as its single route would be.

        Parameters
        ----------
        p
            The acting principal, already authorized to manage policies.
        environment
            The environment the filtered table lives in.
        namespace
            The namespace, in its unit-separator-joined storage form.
        table
            The table name.
        expression
            The restricted-subset predicate.

        Returns
        -------
        PolicyTarget
            The ids, schema and binding `create` stores.

        Raises
        ------
        ValidationError
            If the target is a view, or `expression` is outside the restricted subset, reads a
            column the table does not have, or mixes types.
        ConflictError
            If the filter reads a column and the table's columns cannot be read.
        NotFoundError
            If no such table exists.
        PermissionDenied
            If the filter reads a column and `p` lacks READ_TABLE on the table.
        """
        validate_for_table(
            self._catalog,
            p,
            environment=environment,
            namespace=namespace,
            table=table,
            expression=expression,
            kind="filter",
        )
        environment_id, table_id, ref = policy_table(self._session, environment, namespace, table)
        schema_id, binding = _check_columns_exist(self._catalog, p, ref, environment, expression)
        return PolicyTarget(environment_id, table_id, schema_id, binding)

    def create(
        self,
        p: PrincipalRef,
        *,
        principal: str | None = None,
        group: str | None = None,
        environment: str,
        namespace: str,
        table: str,
        expression: str,
        commit: bool = True,
    ) -> RowFilter:
        """Create a row filter.

        Parameters
        ----------
        p
            The acting principal.
        principal
            Name of the principal this filter applies to. Exactly one of
            `principal`/`group` must be given.
        group
            Name of the group this filter applies to.
        environment
            The environment the filtered table lives in.
        namespace
            The namespace, in its unit-separator-joined storage form.
        table
            The table name.
        expression
            The restricted-subset predicate — validated before the row is
            ever stored.
        commit
            If false, leave the change and its audit event in the session for the caller's commit.

        Returns
        -------
        RowFilter
            The created row.

        Raises
        ------
        ValidationError
            If the target is a view, or subject fields don't satisfy the exactly-one-of rule, or
            `expression` is outside the restricted subset (a qualified column such as
            `t.region` is outside it), or reads a column the table does not have (compared
            without regard to letter case, after authorization), or compares values of different
            types or uses a non-boolean as a condition (checked against the table's current
            schema, after the columns).
        ConflictError
            If the filter reads a column and the table's columns cannot be read.
        NotFoundError
            If `principal`/`group` names a principal or group that doesn't
            exist, or `environment`/`namespace`/`table` names a table that
            doesn't exist.
        PermissionDenied
            If the acting principal may not manage policies, or the filter reads a column
            and the principal lacks READ_TABLE on the table (reading its columns needs it).
        StepUpRequired
            In a browser session whose last passkey touch is older than 15 minutes.
        """
        authorize_policy_change(self._authz, p)
        if (principal is None) == (group is None):
            raise ValidationError("Exactly one of 'principal' or 'group' must be given.")
        principal_id = (
            principal_named(self._session, principal).id if principal is not None else None
        )
        group_id = group_named(self._session, group).id if group is not None else None
        target = self.check_target(
            p, environment=environment, namespace=namespace, table=table, expression=expression
        )
        path = self._lock_and_check(
            p,
            target,
            environment=environment,
            namespace=namespace,
            table=table,
            principal_id=principal_id,
            group_id=group_id,
            kind="row filter",
            columns=columns_of(expression),
        )
        on = f"{environment}.{path}.{table}"
        self._guard(
            p,
            environment,
            f"create a row filter on {on} for {principal or group}",
        )
        row = RowFilter(
            id=uuid.uuid4(),
            principal_id=principal_id,
            group_id=group_id,
            environment=environment,
            namespace=namespace,
            table=table,
            environment_id=target.environment_id,
            table_id=target.table_id,
            expression=expression,
            schema_id=target.schema_id,
            field_ids=target.binding.field_ids,
            binding=target.binding.binding,
            created_by=p.id,
            created_at=datetime.now(UTC),
        )
        self._session.add(row)
        AuditService(self._session).record(
            p.id,
            AuditEventType.ROW_FILTER_CREATED,
            securable=Securable(
                kind=SecurableKind.TABLE,
                environment=environment,
                namespace=NamespacePath.parse(namespace),
                table=table,
            ),
            detail={"id": str(row.id), "subject": principal if principal is not None else group},
        )
        if commit:
            self._session.commit()
        return row

    def revoke(self, p: PrincipalRef, row_filter_id: uuid.UUID, *, commit: bool = True) -> None:
        """Revoke a row filter.

        Idempotent: revoking an already-revoked row filter is a no-op — it
        leaves the existing `revoked_at`/`revoked_by` untouched and records
        no second `ROW_FILTER_REVOKED` event.

        Parameters
        ----------
        p
            The acting principal.
        row_filter_id
            The row filter's id.
        commit
            If false, leave the change and its audit event in the session for the caller's commit.

        Raises
        ------
        NotFoundError
            If no row filter has that id.
        PermissionDenied
            If the acting principal may not manage policies, or the row filter applies to it and
            it is not an instance administrator (`lakana_core.policy.own`).
        StepUpRequired
            In a browser session whose last passkey touch is older than 15 minutes.
        """
        authorize_policy_change(self._authz, p)
        row = self._session.get(RowFilter, row_filter_id)
        if row is None:
            raise NotFoundError(f"No row filter {row_filter_id}.")
        if row.revoked_at is not None:
            return
        securable = Securable(
            kind=SecurableKind.TABLE,
            environment=row.environment,
            namespace=NamespacePath.parse(row.namespace),
            table=row.table,
        )
        refuse_revoking_own_policy(
            self._session, self._authz, p, policy_id=row.id, kind="row filter", securable=securable
        )
        self._guard(
            p,
            row.environment,
            f"revoke row filter {row.id} of {self._subject_name(row)}",
        )
        row.revoked_at = datetime.now(UTC)
        row.revoked_by = p.id
        AuditService(self._session).record(
            p.id,
            AuditEventType.ROW_FILTER_REVOKED,
            securable=securable,
            detail={"id": str(row.id), "subject": self._subject_name(row)},
        )
        if commit:
            self._session.commit()
