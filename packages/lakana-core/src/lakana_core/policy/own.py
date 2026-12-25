"""The changes to a policy that need the `ADMIN` role because the policy applies to the caller.

Whoever manages policies may restrict everyone, themselves included, but may not lift a
restriction from themselves. A policy goes away when it is revoked, when its table is dropped or
rebuilt, and when its environment is deleted; each of them asks here first. So does a retention
that lets the table go earlier, since it drops the table later, and the end of a protection that
holds such a retention back. A drop asks twice:
before it changes anything, and again before it commits, with the policies it really revoked, so
that a policy created in between counts. A policy has no edit: it is replaced by a new one and a
revocation. An access file and the membership of a group are changed by administrators only, so
neither asks.

Nobody has a policy of their own making that reads a column masked for them. That is asked in both
orders: of the new policy when the mask is there, and of the new mask when the policy is there.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence

from sqlalchemy import Select, select
from sqlalchemy.orm import Session

from lakana_core.auth import Action, AuthorizationService, PrincipalRef, Securable, SecurableKind
from lakana_core.errors import ConflictError
from lakana_core.grants.admin import (
    has_admin_role,
    holds_instance_admin,
    refuse_without_admin_role,
    require_admin_role,
)
from lakana_core.grants.revocation import RevokedPolicy
from lakana_core.identifiers import TableRef
from lakana_core.models import ColumnMask, Principal, RowFilter
from lakana_core.policy.expressions import columns_of
from lakana_core.policy.field_binding import FIELD_IDS, PolicyBinding, UnreadablePolicyError
from lakana_core.policy.resolver import PolicyResolver
from lakana_core.sql_syntax import SQL_SYNTAX_ERRORS

APPLIES_TO_YOU_CODE = "policy_applies_to_you"
"""The code of a refusal to take away a policy that applies to the caller."""

READS_MASKED_COLUMN_CODE = "policy_reads_masked_column"
"""The code of a refusal to create a policy that reads a column masked for its maker."""

REVOKE_OWN_POLICY = (
    "This {kind} applies to you, so only an administrator may revoke it. Ask someone with the "
    "ADMIN role on the instance."
)
"""The refusal of a revocation (`{kind}`: ``row filter`` or ``column mask``)."""

DROP_WITH_OWN_POLICY = (
    "A row filter or column mask on this table applies to you, and {what} the table takes it "
    "away, so only an administrator may do that. Ask someone with the ADMIN role on the instance."
)
"""The refusal of a drop or a rebuild (`{what}`: ``dropping`` or ``rebuilding``)."""

DELETE_WITH_OWN_POLICY = (
    "A row filter or column mask in this environment applies to you, and deleting the "
    "environment takes it away, so only an administrator may do that. Ask someone with the ADMIN "
    "role on the instance."
)
"""The refusal of an environment's deletion."""

RETENTION_WITH_OWN_POLICY = (
    "A row filter or column mask on {where} applies to you, and a retention that lets the table "
    "go earlier takes it away, so only an administrator may set or shorten one. Ask someone with "
    "the ADMIN role on the instance."
)
"""The refusal of a retention (`{where}`: the table, or a table of the environment)."""

UNPROTECT_WITH_OWN_POLICY = (
    "A row filter or column mask on a table of this environment applies to you, and a retention "
    "there takes it away with the table once the protection ends, so only an administrator may end "
    "the protection. Turn that retention off first, or ask someone with the ADMIN role on the "
    "instance."
)
"""The refusal to end an environment's protection."""

READS_MASKED_COLUMN = (
    "This {kind} applies to you and reads a column that is masked for you, so only an "
    "administrator may create it. Ask someone with the ADMIN role on the instance."
)
"""The refusal of a new policy (`{kind}`: ``row filter`` or ``column mask``)."""


READ_BY_POLICY_CODE = "mask_read_by_policy"
"""The code of a refusal to mask a column that a policy of someone it is masked for reads."""

READ_BY_POLICY = (
    "The {kind} {id} on this table reads {column!r}, and it applies to {maker!r}, who made it and "
    "for whom this mask would hide the column. If the {kind} is still needed, an administrator "
    "first creates the same one again; then revoke {id}, and then create the mask."
)
"""The refusal of a new mask (`{kind}` and `{id}`: the policy that stands in its way)."""


def refuse_revoking_own_policy(
    session: Session,
    authz: AuthorizationService,
    p: PrincipalRef,
    *,
    policy_id: uuid.UUID,
    kind: str,
    securable: Securable,
) -> None:
    """Refuse to revoke a policy that applies to the caller, unless they are an administrator.

    Parameters
    ----------
    session
        Database session, without a change in it.
    authz
        The calling service's authorization.
    p
        The acting principal, already authorized to manage policies.
    policy_id
        The policy, not revoked yet.
    kind
        ``row filter`` or ``column mask``.
    securable
        The policy's table.

    Raises
    ------
    PermissionDenied
        With `APPLIES_TO_YOU_CODE`.
    """
    if PolicyResolver(session).any_applies(p, policy_id=policy_id):
        require_admin_role(
            session,
            authz,
            p,
            action=Action.MANAGE_POLICY,
            securable=securable,
            code=APPLIES_TO_YOU_CODE,
            message=REVOKE_OWN_POLICY.format(kind=kind),
        )


def _refuse_lifting(
    session: Session,
    authz: AuthorizationService,
    p: PrincipalRef,
    of: uuid.UUID | Sequence[RevokedPolicy],
    *,
    action: Action,
    securable: Securable,
    message: str,
) -> None:
    """Refuse a drop that takes away a policy of the caller's, unless an administrator.

    Parameters
    ----------
    session
        Database session; without a change in it when `of` is an id. For policies already
        revoked, a refusal rolls it back, so that the refusal's audit row is all that is
        committed.
    authz
        The calling service's authorization.
    p
        The acting principal.
    of
        The id of what is dropped (a table, or the environment `securable` names), or what the
        drop has revoked.
    action
        The action that allowed the drop.
    securable
        What is dropped.
    message
        The refusal.

    Raises
    ------
    PermissionDenied
        With `APPLIES_TO_YOU_CODE`.
    """
    resolver = PolicyResolver(session)
    if isinstance(of, uuid.UUID):
        whole = securable.kind is SecurableKind.ENVIRONMENT
        limit = {"environment_id" if whole else "table_id": of}
        if resolver.any_applies(p, **limit):
            require_admin_role(
                session,
                authz,
                p,
                action=action,
                securable=securable,
                code=APPLIES_TO_YOU_CODE,
                message=message,
            )
        return
    subjects = [(row.principal_id, row.group_id) for row in of if row.kind != "grant"]
    if resolver.any_names(p, subjects) and not has_admin_role(session, authz, p):
        session.rollback()
        refuse_without_admin_role(
            authz, p, action=action, securable=securable, code=APPLIES_TO_YOU_CODE, message=message
        )


def refuse_dropping_own_policy(
    session: Session,
    authz: AuthorizationService,
    p: PrincipalRef,
    ref: TableRef,
    of: uuid.UUID | Sequence[RevokedPolicy],
    *,
    what: str = "dropping",
) -> None:
    """Refuse to drop a table with a policy that applies to the caller, unless an administrator.

    Parameters
    ----------
    session
        Database session; without a change in it when `of` is an id.
    authz
        The calling service's authorization.
    p
        The acting principal, already authorized to drop the table.
    ref
        The table.
    of
        The table's id before the drop, or what the drop has revoked. With the latter a refusal
        rolls the drop back first.
    what
        ``dropping`` or ``rebuilding``.

    Raises
    ------
    PermissionDenied
        With `APPLIES_TO_YOU_CODE`.
    """
    _refuse_lifting(
        session,
        authz,
        p,
        of,
        action=Action.DROP_TABLE,
        securable=Securable.table_scope(ref.environment, ref.namespace, ref.name),
        message=DROP_WITH_OWN_POLICY.format(what=what),
    )


def refuse_deleting_own_policies(
    session: Session,
    authz: AuthorizationService,
    p: PrincipalRef,
    name: str,
    of: uuid.UUID | Sequence[RevokedPolicy],
) -> None:
    """Refuse to delete an environment with a policy that applies to the caller.

    Parameters
    ----------
    session
        Database session; without a change in it when `of` is an id.
    authz
        The calling service's authorization.
    p
        The acting principal, already authorized to manage the environment.
    name
        The environment's name.
    of
        The environment's id before the deletion, or what the deletion has revoked. With the
        latter a refusal rolls the deletion back first.

    Raises
    ------
    PermissionDenied
        With `APPLIES_TO_YOU_CODE`, unless `p` is an administrator.
    """
    _refuse_lifting(
        session,
        authz,
        p,
        of,
        action=Action.MANAGE_ENVIRONMENT,
        securable=Securable.environment_scope(name),
        message=DELETE_WITH_OWN_POLICY,
    )


def refuse_letting_go_of_own_policies(
    session: Session,
    authz: AuthorizationService,
    p: PrincipalRef,
    securable: Securable,
    action: Action,
    tables: uuid.UUID | Select[uuid.UUID],
    *,
    message: str | None = None,
) -> None:
    """Refuse a retention that lets a table with a policy of the caller's go earlier.

    The end of an environment's protection is one too: until then its retentions wait.

    Parameters
    ----------
    session
        Database session, without a change in it, that holds the lock of the table's or the
        environment's row, so that a policy is created before this look or after the change.
    authz
        The calling service's authorization.
    p
        The acting principal, already authorized to change the retention.
    securable
        The table, or the environment, whose retention changes.
    action
        The action that allowed the change.
    tables
        The table, or the query of the tables that a retention lets go.
    message
        The refusal, when it is not the one of a change of a retention.

    Raises
    ------
    PermissionDenied
        With `APPLIES_TO_YOU_CODE`, unless `p` is an administrator.
    """
    whole = securable.kind is SecurableKind.ENVIRONMENT
    if PolicyResolver(session).any_applies(p, table_id=tables):
        require_admin_role(
            session,
            authz,
            p,
            action=action,
            securable=securable,
            code=APPLIES_TO_YOU_CODE,
            message=message
            or RETENTION_WITH_OWN_POLICY.format(
                where="a table of this environment" if whole else "this table"
            ),
        )


def refuse_reading_masked_columns(
    session: Session,
    authz: AuthorizationService,
    p: PrincipalRef,
    ref: TableRef,
    table_id: uuid.UUID,
    *,
    principal_id: uuid.UUID | None,
    group_id: uuid.UUID | None,
    kind: str,
    columns: Iterable[str],
    field_ids: dict[str, int] | None,
) -> None:
    """Refuse a new policy for its maker that reads a column masked for them.

    What is masked for someone is theirs to restrict further, not to use in a policy of their own.

    Parameters
    ----------
    session
        Database session, without a change in it.
    authz
        The calling service's authorization.
    p
        The acting principal, already authorized to manage policies.
    ref
        The policy's table.
    table_id
        Its id.
    principal_id
        The principal the new policy is for.
    group_id
        The group it is for.
    kind
        ``row filter`` or ``column mask``.
    columns
        The columns its text reads, without a mask's own column: a second mask on a column
        hides all of it.
    field_ids
        The field id of each of them, by name; `None` for a policy bound by name.

    Raises
    ------
    PermissionDenied
        With `READS_MASKED_COLUMN_CODE`, unless `p` is an administrator. Also when the policies
        in force on the table cannot be read.
    """
    read = list(columns)
    resolver = PolicyResolver(session)
    if not read or not resolver.any_names(p, [(principal_id, group_id)]):
        return
    try:
        now = resolver.resolve(p, ref, table_id=table_id)
    except UnreadablePolicyError:
        now = None
    if now is not None and not any(
        name.casefold() in now.masked_names
        or (field_ids is not None and field_ids.get(name) in now.masked_field_ids)
        for name in read
    ):
        return
    require_admin_role(
        session,
        authz,
        p,
        action=Action.MANAGE_POLICY,
        securable=Securable.table_scope(ref.environment, ref.namespace, ref.name),
        code=READS_MASKED_COLUMN_CODE,
        message=READS_MASKED_COLUMN.format(kind=kind),
    )


def refuse_masking_a_read_column(
    session: Session,
    column: str,
    *,
    table_id: uuid.UUID,
    binding: PolicyBinding,
    principal_id: uuid.UUID | None,
    group_id: uuid.UUID | None,
) -> None:
    """Refuse a new mask while a policy of someone it is for reads the column it masks.

    The other order of `refuse_reading_masked_columns`: a policy counts when it applies to its
    own maker and the mask would too. One that somebody else made for them, or an administrator
    for themselves, may read a masked column, so it does not stand in the way. The refusal names the
    policy: whoever creates a mask manages policies, and so may list every one of them.

    Parameters
    ----------
    session
        Database session.
    column
        The column to mask.
    table_id
        The table's id.
    binding
        The mask's binding.
    principal_id
        The principal the mask is for; `None` for a group's.
    group_id
        The group it is for; `None` for a principal's.

    Raises
    ------
    ConflictError
        With `READ_BY_POLICY_CODE`, naming the first such policy, oldest first.
    """
    resolver = PolicyResolver(session)
    for model, kind in ((RowFilter, "row filter"), (ColumnMask, "column mask")):
        found = session.execute(
            select(model, Principal)
            .join(Principal, Principal.id == model.created_by)
            .where(model.table_id == table_id, model.revoked_at.is_(None))
            .order_by(model.created_at, model.id)
        ).all()
        for policy, maker in found:
            ref = PrincipalRef(id=maker.id, name=maker.name, type=maker.type)
            if (
                _reads(policy, column, binding)
                and resolver.any_names(ref, [(policy.principal_id, policy.group_id)])
                and resolver.any_names(ref, [(principal_id, group_id)])
                and not holds_instance_admin(session, maker.id)
            ):
                raise ConflictError(
                    READ_BY_POLICY.format(kind=kind, id=policy.id, column=column, maker=maker.name),
                    code=READ_BY_POLICY_CODE,
                )


def _reads(policy: RowFilter | ColumnMask, column: str, binding: PolicyBinding) -> bool:
    """Say whether a stored policy reads a column, other than the one it masks itself.

    Parameters
    ----------
    policy
        The policy.
    column
        The column's current name.
    binding
        The binding of a mask on that column.

    Returns
    -------
    bool
        Whether its text reads the column, by field id where both are bound to field ids. `True`
        for a text that cannot be read any more.
    """
    try:
        names = columns_of(policy.expression)
    except SQL_SYNTAX_ERRORS:
        return True
    if isinstance(policy, ColumnMask):
        names = {name for name in names if name.casefold() != policy.column.casefold()}
    if policy.binding == FIELD_IDS and binding.column_field_id is not None:
        return binding.column_field_id in {(policy.field_ids or {}).get(name) for name in names}
    return column.casefold() in {name.casefold() for name in names}
