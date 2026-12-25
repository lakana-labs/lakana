"""Grant creation, listing, revocation, and the admin-lockout guard."""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import ColumnElement, String, cast, exists, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from lakana_core.access.managed import guard_change
from lakana_core.audit.service import ACCESS_APPLY_KEY, AuditService
from lakana_core.auth import (
    Action,
    AuthorizationService,
    PrincipalRef,
    Securable,
    SecurableKind,
    permits_each,
)
from lakana_core.catalog.identity import namespace_exists, resolve_environment_id, resolve_table_id
from lakana_core.errors import AlreadyExistsError, ConflictError, NotFoundError, ValidationError
from lakana_core.grants import duplicates
from lakana_core.grants.admin import (
    ADMIN_ONLY_ACTIONS,
    authorize_admin_only,
    credential_acts_as_admin,
)
from lakana_core.grants.admin_lock import lock_admin_count
from lakana_core.grants.break_glass import LAST_UNLINKED_ADMIN_MESSAGE, breaks
from lakana_core.grants.explain import PermissionReport, explain_permissions, grant_scope
from lakana_core.grants.roles import ROLE_ACTIONS, Role
from lakana_core.identifiers import NamespacePath
from lakana_core.identity.named import group_named, principal_named, subject_place_sorts
from lakana_core.identity.sessions import require_step_up
from lakana_core.models import (
    LIVE_ENVIRONMENT,
    AuditEventType,
    Environment,
    Grant,
    Group,
    GroupMembership,
    Principal,
    SignInLink,
)
from lakana_core.pagination import (
    Page,
    SortField,
    SortKey,
    name_order,
    newest_or_sorted,
    parse_sort,
)

LAST_ADMIN_MESSAGE = (
    "This would leave the instance without an active administrator. Give another person the "
    "ADMIN role on the instance first, then try again."
)
"""The refusal of a change that would leave no active administrator, with its next step."""

GRANT_SORTS: dict[str, bool] = {"granted": True, "who": False, "what": False, "on": False}
"""The fields the grants list sorts by, each with whether it runs from the largest down by
default: the newest first; whom, what and where from A."""

_EXPECTED_FIELDS: dict[SecurableKind, frozenset[str]] = {
    SecurableKind.INSTANCE: frozenset(),
    SecurableKind.ENVIRONMENT: frozenset({"environment"}),
    SecurableKind.NAMESPACE: frozenset({"environment", "namespace"}),
    SecurableKind.TABLE: frozenset({"environment", "namespace", "table"}),
}
"""Which of environment/namespace/table a securable of each kind must set."""


@dataclass(frozen=True)
class HeldGrant:
    """One live grant a principal holds, directly or through a group.

    Parameters
    ----------
    grant
        The grant row.
    group
        The name of the group the grant is held through, or `None` for a direct grant.
    """

    grant: Grant
    group: str | None


def _validate_securable_fields(
    kind: SecurableKind, environment: str | None, namespace: str | None, table: str | None
) -> None:
    """Raise if the given fields don't match what `kind` expects.

    Parameters
    ----------
    kind
        The securable kind a grant is being created for.
    environment
        The environment field as given.
    namespace
        The namespace field as given.
    table
        The table field as given.

    Raises
    ------
    ValidationError
        If a field is set that `kind` doesn't expect, or a field `kind`
        requires is missing. Explicit, rather than inferring `kind` from
        which fields are set, so a caller who forgets `environment` on an
        environment-scoped grant gets refused instead of silently getting
        an instance-wide one.
    """
    expected = _EXPECTED_FIELDS[kind]
    given = {"environment": environment, "namespace": namespace, "table": table}
    for field, value in given.items():
        if (value is not None) != (field in expected):
            raise ValidationError(
                f"A {kind.value} grant must set exactly {sorted(expected) or '(nothing)'}; "
                f"got environment={environment!r}, namespace={namespace!r}, table={table!r}."
            )


def scope_filter(
    environment: str | None, namespace: str | None, table: str | None
) -> Securable | None:
    """Read the object a grants listing or an explanation is about from its three names.

    The kind follows from the names given: `table` makes a table, else `namespace` a
    namespace, else `environment` an environment.

    Parameters
    ----------
    environment
        The environment's name, or `None`.
    namespace
        The namespace, dot-joined (``gold.sales``), or `None`.
    table
        The table's name, or `None`.

    Returns
    -------
    Securable or None
        The object, or `None` when no name is given (the instance, for an explanation; no
        filter, for a listing).

    Raises
    ------
    ValidationError
        If a namespace is given without its environment, a table without its namespace, or a
        namespace is not a valid path.
    """
    if namespace is not None and environment is None:
        raise ValidationError(
            "A namespace needs its environment: pass `environment` too (`--env` on the "
            "command line)."
        )
    if table is not None and namespace is None:
        raise ValidationError(
            "A table needs its namespace and environment: pass `namespace` and `environment` "
            "too (`--namespace` and `--env` on the command line)."
        )
    if environment is None:
        return None
    if namespace is None:
        return Securable.environment_scope(environment)
    path = NamespacePath.from_parts(namespace.split("."))
    if table is None:
        return Securable.namespace_scope(environment, path)
    return Securable.table_scope(environment, path, table)


class GrantService:
    """Create, list, and revoke grants, and explain a principal's access.

    Parameters
    ----------
    session
        Database session. Each mutating method commits internally.
    authz
        Authorization service consulted before every operation, the listing
        included — matching `GroupService`/`PrincipalService`'s precedent of
        gating list operations the same as mutations.

    Notes
    -----
    Every operation needs the `ADMIN` role on the instance, through
    `authorize_admin_only`, except a principal explaining its own access.
    """

    def __init__(self, session: Session, authz: AuthorizationService) -> None:
        self._session = session
        self._authz = authz

    def _resolve_securable_ids(
        self, kind: SecurableKind, environment: str | None, namespace: str | None, table: str | None
    ) -> tuple[uuid.UUID | None, uuid.UUID | None]:
        """Resolve a grant's target names to the ids that will bind it.

        Parameters
        ----------
        kind
            Which tier of the securable hierarchy the grant applies to.
        environment
            The environment field as given to `grant`, already validated by
            `_validate_securable_fields` against `kind`.
        namespace
            The namespace field as given to `grant`.
        table
            The table field as given to `grant`.

        Returns
        -------
        tuple of (uuid.UUID or None, uuid.UUID or None)
            `(environment_id, table_id)`. Both are `None` for an
            `INSTANCE`-kind grant. `table_id` is `None` unless `kind` is
            `TABLE`.

        Raises
        ------
        NotFoundError
            If `kind` is not `INSTANCE` and no environment named
            `environment` exists; or `kind` is `NAMESPACE` and no namespace
            matching `environment`/`namespace` exists; or `kind` is `TABLE`
            and no table matching `environment`/`namespace`/`table` exists.
        """
        if kind == SecurableKind.INSTANCE:
            return None, None
        assert environment is not None  # nosec B101 -- guaranteed by _validate_securable_fields
        environment_id = resolve_environment_id(self._session, environment)
        if environment_id is None:
            raise NotFoundError(f"No environment named {environment!r}.")
        if kind == SecurableKind.NAMESPACE:
            assert namespace is not None  # nosec B101 -- see above
            if not namespace_exists(self._session, environment, namespace):
                raise NotFoundError(
                    f"No namespace {NamespacePath.parse(namespace)} in {environment!r}."
                )
            return environment_id, None
        if kind != SecurableKind.TABLE:
            return environment_id, None
        assert namespace is not None and table is not None  # nosec B101 -- see above
        table_id = resolve_table_id(self._session, environment, namespace, table)
        if table_id is None:
            raise NotFoundError(
                f"No table {table!r} in {environment!r}/{NamespacePath.parse(namespace)}."
            )
        return environment_id, table_id

    def check_target(
        self,
        *,
        role: Role | None,
        action: Action | None,
        kind: SecurableKind,
        environment: str | None,
        namespace: str | None,
        table: str | None,
    ) -> tuple[uuid.UUID | None, uuid.UUID | None]:
        """Run every check `grant` runs on what is granted and where, writing nothing.

        `grant` calls it after authorizing; an access file plan (#46) calls it after its own
        authorization, so a planned grant is refused exactly as its single route would be.

        Parameters
        ----------
        role
            A role template, or `None` when `action` is given.
        action
            A raw action, or `None` when `role` is given.
        kind
            Which tier of the securable hierarchy the grant applies to.
        environment
            The environment, or `None` for the instance.
        namespace
            The namespace in its joined storage form, or `None`.
        table
            The table, or `None`.

        Returns
        -------
        tuple of (uuid.UUID or None, uuid.UUID or None)
            `(environment_id, table_id)`, as `_resolve_securable_ids` gives them.

        Raises
        ------
        ValidationError
            If not exactly one of `role`/`action` is given, `action` comes only with the
            `ADMIN` role, `READ_QUERY_TEXT` is not on the instance, or the fields do not match
            `kind`.
        NotFoundError
            If the environment, namespace or table does not exist.
        """
        if (role is None) == (action is None):
            raise ValidationError("Exactly one of 'role' or 'action' must be given.")
        if action in ADMIN_ONLY_ACTIONS:
            raise ValidationError(
                f"{action.value} comes only with the ADMIN role on the instance; grant that "
                "role instead, or nothing."
            )
        if action is Action.READ_QUERY_TEXT and kind is not SecurableKind.INSTANCE:
            raise ValidationError(
                "READ_QUERY_TEXT is granted on the instance only, like the audit log it opens: "
                "lakana grant create --kind INSTANCE --principal NAME --action READ_QUERY_TEXT"
            )
        _validate_securable_fields(kind, environment, namespace, table)
        return self._resolve_securable_ids(kind, environment, namespace, table)

    def grant(
        self,
        p: PrincipalRef,
        *,
        principal: str | None = None,
        group: str | None = None,
        role: Role | None = None,
        action: Action | None = None,
        kind: SecurableKind,
        environment: str | None = None,
        namespace: str | None = None,
        table: str | None = None,
        commit: bool = True,
    ) -> Grant:
        """Create a grant.

        Parameters
        ----------
        p
            The acting principal.
        principal
            Name of the principal to grant to. Exactly one of `principal`/
            `group` must be given.
        group
            Name of the group to grant to.
        role
            A role template to grant. Exactly one of `role`/`action` must
            be given.
        action
            A raw action to grant.
        kind
            Which tier of the securable hierarchy this grant applies to.
        environment
            The environment, required for an ENVIRONMENT/NAMESPACE/
            TABLE-scoped grant, `None` otherwise.
        namespace
            The namespace, in its unit-separator-joined storage form,
            required for a NAMESPACE/TABLE-scoped grant, `None` otherwise.
        table
            The table name, required for a TABLE-scoped grant, `None`
            otherwise.
        commit
            If `False`, add the row and its audit event to the session
            without committing — for a caller (`lakana_core.bootstrap`)
            that folds this grant into a larger, single-commit
            transaction. Every other caller keeps the default, one grant
            per commit.

        Returns
        -------
        Grant
            The created row, added to the session — and committed, unless
            `commit` is `False`.

        Raises
        ------
        ValidationError
            If subject/grant/securable fields don't satisfy the
            exactly-one-of rules, `action` is `MANAGE_GRANT`,
            `MANAGE_GROUP` or `MANAGE_TOKEN`, which come only with the
            `ADMIN` role, or `action` is `READ_QUERY_TEXT` on anything but
            the instance.
        NotFoundError
            If `principal`/`group` names a principal or group that doesn't
            exist, or `kind` names an environment, namespace, or table that
            doesn't exist.
        AlreadyExistsError
            If the subject already holds a live grant of the same role or action, kind and
            target (`lakana_core.grants.duplicates`); the sentence names that grant's id.
        ConflictError
            For instance ADMIN that would leave only administrators linked to the identity
            provider (`assert_break_glass_on_raise`).
        IntegrityError
            If the database refuses the row for another reason than a twin; with `commit`
            false, also a twin written since the check, at the caller's flush.
        PermissionDenied
            If the acting principal does not hold the `ADMIN` role on the instance
            (`MANAGE_GRANT` works only with it).
        StepUpRequired
            In a browser session whose last passkey touch is older than 15 minutes.
        """
        authorize_admin_only(self._session, self._authz, p, Action.MANAGE_GRANT)
        require_step_up(p)
        if (principal is None) == (group is None):
            raise ValidationError("Exactly one of 'principal' or 'group' must be given.")
        guard_change(
            self._session,
            p,
            environment=environment if kind is not SecurableKind.INSTANCE else None,
            change=f"grant {role or action} to {principal or group}",
        )
        environment_id, table_id = self.check_target(
            role=role,
            action=action,
            kind=kind,
            environment=environment,
            namespace=namespace,
            table=table,
        )
        principal_id = (
            principal_named(self._session, principal).id if principal is not None else None
        )
        group_id = group_named(self._session, group).id if group is not None else None
        row = Grant(
            id=uuid.uuid4(),
            principal_id=principal_id,
            group_id=group_id,
            role=role,
            action=action,
            kind=kind,
            environment=environment,
            namespace=namespace,
            table=table,
            environment_id=environment_id,
            table_id=table_id,
            granted_by=p.id,
            granted_at=datetime.now(UTC),
        )
        subject = f"Principal {principal!r}" if principal is not None else f"Group {group!r}"
        twin = duplicates.live_twin(self._session, row)
        if twin is not None:
            raise AlreadyExistsError(duplicates.twin_message(subject, twin))
        if role == Role.ADMIN and kind == SecurableKind.INSTANCE:
            assert_break_glass_on_raise(self._session, principal_id=principal_id, group_id=group_id)
        self._session.add(row)
        if not commit:
            self._record_created(p, row, principal=principal, group=group)
            return row
        try:
            self._record_created(p, row, principal=principal, group=group)
            self._session.commit()
        except IntegrityError as exc:
            self._session.rollback()
            # Another request wrote the same grant since the look above, and the unique index
            # of live grants refused this one.
            twin = duplicates.live_twin(self._session, row)
            if twin is None:
                raise
            raise AlreadyExistsError(duplicates.twin_message(subject, twin)) from exc
        return row

    def _record_created(
        self, p: PrincipalRef, row: Grant, *, principal: str | None, group: str | None
    ) -> None:
        """Audit a new grant and, for instance ADMIN, mark its holders; uncommitted.

        Parameters
        ----------
        p
            The acting principal.
        row
            The new grant, added to the session.
        principal
            The person's name as given, or `None`.
        group
            The group's name as given, or `None`.
        """
        AuditService(self._session).record(
            p.id,
            AuditEventType.GRANT_CREATED,
            securable=Securable(
                kind=row.kind,
                environment=row.environment,
                namespace=NamespacePath.parse(row.namespace) if row.namespace is not None else None,
                table=row.table,
            ),
            detail={
                "grant_id": str(row.id),
                "principal": principal,
                "group": group,
                "role": row.role.value if row.role is not None else None,
                "action": row.action.value if row.action is not None else None,
            },
        )
        if row.role is Role.ADMIN and row.kind is SecurableKind.INSTANCE:
            mark_admin_holders(self._session)

    def list_grants(
        self,
        p: PrincipalRef,
        *,
        principal_name: str | None = None,
        group_name: str | None = None,
        action: Action | None = None,
        role: Role | None = None,
        scope: Securable | None = None,
        kind: SecurableKind | None = None,
        limit: int = 100,
        cursor: str | None = None,
        sort: str | None = None,
        order: str | None = None,
    ) -> Page[Grant]:
        """List active grants, newest first, one page at a time; every filter is optional.

        Literal rows, not expanded: a principal's filter does not add its groups' grants, and a
        scope's filter does not add grants on an ancestor of it — `explain` answers what a
        principal may do. Filters combine with AND.

        Parameters
        ----------
        p
            The acting principal.
        principal_name
            Only grants made to this principal.
        group_name
            Only grants made to this group.
        action
            Only grants that give this action: the action itself, or a role that carries it.
        role
            Only grants of exactly this role. Excludes `action`.
        scope
            Only grants on exactly this object.
        kind
            Only grants on objects of this kind: `SecurableKind.INSTANCE` lists the grants on the
            whole instance, which apply to everything in it. With `scope`, it must be the
            scope's own kind.
        limit
            Most grants returned.
        cursor
            The `next_cursor` of the previous page. Send the same filters and sort with every
            page.
        sort
            What the list is sorted by: ``granted`` (the default), ``who`` (the principal's or
            group's name), ``what`` (the role or action) or ``on`` (the environment, then the
            namespace, then the table; a grant on the whole instance first); the grants of one
            value newest first.
        order
            ``asc`` or ``desc``; by default ``desc`` for ``granted``, ``asc`` for the others.

        Returns
        -------
        Page of Grant
            The grants by time granted, newest first, equal times by id (or in the sort asked
            for), and the cursor of the next page.

        Raises
        ------
        ValidationError
            If both `principal_name` and `group_name` are given, both `role` and `action`,
            `kind` is not `scope`'s kind, `limit` is below 1, `sort` or `order` is unknown, or
            `cursor` is not one this server issued for the grants list in this sort.
        NotFoundError
            If no principal has `principal_name`, or no group has `group_name`.
        PermissionDenied
            If the acting principal does not hold the `ADMIN` role on the instance
            (`MANAGE_GRANT` works only with it).
        """
        authorize_admin_only(self._session, self._authz, p, Action.MANAGE_GRANT)
        chosen = parse_sort(sort, order, GRANT_SORTS, "granted")
        if principal_name is not None and group_name is not None:
            raise ValidationError(
                "Pass at most one of `principal_name` and `group_name`: a grant is made to a "
                "principal or to a group, never to both."
            )
        if role is not None and action is not None:
            raise ValidationError("Give role or action, not both.")
        if kind is not None and scope is not None and kind != scope.kind:
            raise ValidationError(
                f"`kind` asks for the grants on the {kind.value.lower()} level, but the object "
                f"given (`environment`, `namespace`, `table`) is on the {scope.kind.value.lower()} "
                "level. Leave out `kind`, or the object."
            )
        query = select(Grant).where(Grant.revoked_at.is_(None))
        if principal_name is not None:
            query = query.where(
                Grant.principal_id == principal_named(self._session, principal_name).id
            )
        if group_name is not None:
            query = query.where(Grant.group_id == group_named(self._session, group_name).id)
        if action is not None:
            roles = [role for role, actions in ROLE_ACTIONS.items() if action in actions]
            query = query.where(or_(Grant.action == action, Grant.role.in_(roles)))
        if role is not None:
            query = query.where(Grant.role == role)
        if scope is not None:
            query = query.where(
                Grant.kind == scope.kind,
                Grant.environment == scope.environment,
                Grant.namespace
                == (scope.namespace.joined() if scope.namespace is not None else None),
                Grant.table == scope.table,
            )
        if kind is not None:
            query = query.where(Grant.kind == kind)
        fields = subject_place_sorts(
            self._session,
            newest="granted",
            at=Grant.granted_at,
            principal_id=Grant.principal_id,
            group_id=Grant.group_id,
            place=(Grant.environment, Grant.namespace, Grant.table),
        )
        what: ColumnElement[str] = func.coalesce(
            cast(Grant.role, String), cast(Grant.action, String), type_=String
        )
        fields["what"] = SortField(
            (SortKey(name_order(self._session, what), str), fields["who"].keys[1]),
            descending=False,
        )
        return newest_or_sorted(
            self._session,
            query,
            kind="grants",
            sort=chosen,
            fields=fields,
            newest="granted",
            at=Grant.granted_at,
            row_id=Grant.id,
            limit=limit,
            cursor=cursor,
        )

    def is_admin(self, p: PrincipalRef) -> bool:
        """Say whether the caller acts as the instance administrator with this credential.

        About the caller only, so it needs no authorization; asked with `permits`, so it records
        nothing. It follows the credential's scope, as `may_deploy_somewhere` does: a task or CI
        token is never an administrator, whoever its principal is, since it may use no
        administrator route (#542).

        Parameters
        ----------
        p
            The caller.

        Returns
        -------
        bool
            Whether the caller holds the `ADMIN` role on the instance
            and its credential passes the administrator routes' own check
            (`lakana_core.grants.admin.credential_acts_as_admin`, which asks the role once); a
            personal token and a browser session do, a task or CI token does not.
        """
        return credential_acts_as_admin(self._session, self._authz, p)

    def has_any_grant(self, p: PrincipalRef) -> bool:
        """Say whether the caller has any right at all, so the interface can tell a new person.

        About the caller only, so it needs no authorization and tells nothing about anyone else.

        Parameters
        ----------
        p
            The caller.

        Returns
        -------
        bool
            `True` for an active principal with at least one unrevoked grant, of any role or
            action and at any scope (instance, environment, namespace or table), held directly
            or through a group it belongs to; one `EXISTS` query.
        """
        groups = select(GroupMembership.group_id).where(GroupMembership.principal_id == p.id)
        query = select(
            exists().where(
                exists().where(Principal.id == p.id, Principal.is_active.is_(True)),
                Grant.revoked_at.is_(None),
                or_(Grant.principal_id == p.id, Grant.group_id.in_(groups)),
            )
        )
        return bool(self._session.execute(query).scalar())

    def may_deploy_somewhere(self, p: PrincipalRef) -> bool:
        """Say whether the caller may deploy in at least one environment.

        About the caller only, so it needs no authorization; asked with `permits`, so it records
        nothing. The web interface shows the deploy steps and Your work from it.

        Parameters
        ----------
        p
            The caller.

        Returns
        -------
        bool
            Whether `permits(DEPLOY)` holds on any environment that is not deleted; `False`
            without one.
        """
        names = self._session.execute(select(Environment.name).where(LIVE_ENVIRONMENT)).scalars()
        questions = [(Action.DEPLOY, Securable.environment_scope(name)) for name in names]
        return any(permits_each(self._authz, p, questions))

    def reads_some_environment(self, p: PrincipalRef) -> bool:
        """Say whether the caller may read at least one environment with this credential.

        About the caller only, so it needs no authorization; asked with `permits`, so it records
        nothing. It is the repository service's read rule without its `MANAGE_REPOSITORY`
        shortcut: `READ_ENVIRONMENT` on the instance, or on any live environment. The web
        interface lists Settings, Repositories from it.

        Parameters
        ----------
        p
            The caller.

        Returns
        -------
        bool
            Whether `permits(READ_ENVIRONMENT)` holds on the instance or on any environment that
            is not deleted, asked in one batch.
        """
        names = self._session.execute(select(Environment.name).where(LIVE_ENVIRONMENT)).scalars()
        questions = [(Action.READ_ENVIRONMENT, Securable.instance_scope())]
        questions += [(Action.READ_ENVIRONMENT, Securable.environment_scope(n)) for n in names]
        return any(permits_each(self._authz, p, questions))

    def instance_actions(self, p: PrincipalRef) -> list[str]:
        """Name the actions the caller may take on the instance with this credential.

        About the caller only, so it needs no authorization; asked with `permits`, so it records
        nothing. It follows the credential's scope, as `may_deploy_somewhere` does: a task or CI
        token names none. The web interface offers the instance-wide actions of Settings from it,
        such as connecting a repository.

        Parameters
        ----------
        p
            The caller.

        Returns
        -------
        list of str
            The `Action` values for which `permits` holds on the instance, in `Action` order,
            asked in one batch; empty without one.
        """
        actions = list(Action)
        questions = [(action, Securable.instance_scope()) for action in actions]
        allowed = permits_each(self._authz, p, questions)
        return [action.value for action, yes in zip(actions, allowed, strict=True) if yes]

    def secret_environments(self, p: PrincipalRef) -> list[str]:
        """Name the environments where the caller may manage secrets with this credential.

        About the caller only, so it needs no authorization; asked with `permits`, so it records
        nothing. It follows the credential's scope, as `may_deploy_somewhere` does: a task or CI
        token names none. The web interface offers its Secrets page from it.

        Parameters
        ----------
        p
            The caller.

        Returns
        -------
        list of str
            The names of the environments that are not deleted where `permits(MANAGE_SECRET)`
            holds, sorted, asked in one batch; empty without one.
        """
        names = list(
            self._session.execute(
                select(Environment.name).where(LIVE_ENVIRONMENT).order_by(Environment.name)
            ).scalars()
        )
        questions = [(Action.MANAGE_SECRET, Securable.environment_scope(name)) for name in names]
        allowed = permits_each(self._authz, p, questions)
        return [name for name, yes in zip(names, allowed, strict=True) if yes]

    def managed_environments(self, p: PrincipalRef) -> list[str]:
        """Name the environments the caller may manage with this credential.

        About the caller only, so it needs no authorization; asked with `permits`, so it records
        nothing. It follows the credential's scope, as `secret_environments` does: a task or CI
        token names none. A deleted environment counts while its row is kept (until the sweep
        has deleted its files), as `GET /api/v1/environments?deleted=true` lists it, since
        restoring it or deleting its files needs the same right. The web interface offers the
        usage, retention, deletion and restore of Settings, Environments from it.

        Parameters
        ----------
        p
            The caller.

        Returns
        -------
        list of str
            The names of the environments, live or deleted with a `purge_after`, where
            `permits(MANAGE_ENVIRONMENT)` holds, sorted, asked in one batch; empty without one.
        """
        names = list(
            self._session.execute(
                select(Environment.name)
                .where(or_(LIVE_ENVIRONMENT, Environment.purge_after.is_not(None)))
                .order_by(Environment.name)
            ).scalars()
        )
        questions = [
            (Action.MANAGE_ENVIRONMENT, Securable.environment_scope(name)) for name in names
        ]
        allowed = permits_each(self._authz, p, questions)
        return [name for name, yes in zip(names, allowed, strict=True) if yes]

    def may_manage_policies(self, p: PrincipalRef) -> bool:
        """Say whether the caller may manage row filters and column masks with this credential.

        About the caller only, so it needs no authorization; asked with `permits`, so it records
        nothing. It follows the credential's scope, as `may_deploy_somewhere` does: a task or CI
        token manages none. The web interface offers Row filters & masks from it.

        Parameters
        ----------
        p
            The caller.

        Returns
        -------
        bool
            Whether `permits(MANAGE_POLICY)` holds on the instance, where the policy routes ask
            for it.
        """
        return self._authz.permits(p, Action.MANAGE_POLICY, Securable.instance_scope())

    def explain(self, p: PrincipalRef, principal_name: str, scope: Securable) -> PermissionReport:
        """Say what a principal may do on an object, and through which grant or group.

        Parameters
        ----------
        p
            The acting principal. It may ask about itself with no right at all (not through a
            task token); about anyone else it needs what listing grants needs.
        principal_name
            The principal asked about.
        scope
            The object.

        Returns
        -------
        PermissionReport
            The answer of the authorizer the routes use, action by action.

        Raises
        ------
        PermissionDenied
            If `p` asks about another principal, or through a task or CI token, without the `ADMIN`
            role on the instance; before anything is looked up, so the refusal says nothing
            about whether the principal exists.
        NotFoundError
            If an administrator asks about a principal, environment, namespace or table that
            does not exist. Asking about oneself, an object that does not exist is answered
            like one no grant names, so the answer never tells whether it exists.
        """
        own = p.task_scope is None and p.ci_scope is None and principal_name == p.name
        if not own:
            authorize_admin_only(self._session, self._authz, p, Action.MANAGE_GRANT)
        target = principal_named(self._session, principal_name)
        if not own:
            self._resolve_securable_ids(
                scope.kind,
                scope.environment,
                scope.namespace.joined() if scope.namespace is not None else None,
                scope.table,
            )
        return explain_permissions(self._session, target, scope)

    def held_grants(self, p: PrincipalRef, principal_name: str) -> list[HeldGrant]:
        """List the live grants a principal holds, directly and through its groups.

        Parameters
        ----------
        p
            The acting principal. It may ask about itself with no right at all (not through a
            task or CI token); about anyone else it needs the `ADMIN` role on the instance.
        principal_name
            The principal asked about.

        Returns
        -------
        list of HeldGrant
            The unrevoked grants naming the principal, or a group it belongs to now, newest
            first.

        Raises
        ------
        PermissionDenied
            If `p` asks about another principal, or through a task or CI token, without the
            `ADMIN` role on the instance; before anything is looked up, so the refusal says
            nothing about whether the principal exists.
        NotFoundError
            If an administrator asks about a principal that does not exist.
        """
        own = p.task_scope is None and p.ci_scope is None and principal_name == p.name
        if not own:
            authorize_admin_only(self._session, self._authz, p, Action.MANAGE_GRANT)
        target = principal_named(self._session, principal_name)
        member_of = select(GroupMembership.group_id).where(
            GroupMembership.principal_id == target.id
        )
        rows = self._session.execute(
            select(Grant, Group.name)
            .outerjoin(Group, Group.id == Grant.group_id)
            .where(
                Grant.revoked_at.is_(None),
                or_(Grant.principal_id == target.id, Grant.group_id.in_(member_of)),
            )
            .order_by(Grant.granted_at.desc(), Grant.id.desc())
        )
        return [HeldGrant(grant=grant, group=group) for grant, group in rows]

    def _holder(self, grant: Grant) -> str:
        """Name the principal or group a grant is held by.

        Parameters
        ----------
        grant
            The grant.

        Returns
        -------
        str
            The name.
        """
        if grant.principal_id is not None:
            return self._session.get_one(Principal, grant.principal_id).name
        return self._session.get_one(Group, grant.group_id).name

    def revoke(self, p: PrincipalRef, grant_id: uuid.UUID, *, commit: bool = True) -> None:
        """Revoke a grant.

        Revoking an instance ADMIN grant withdraws the open invites and recovery links of
        everyone it leaves without ADMIN (`withdraw_links_of_lapsed_issuers`).

        Idempotent: revoking an already-revoked grant is a no-op — it
        leaves the existing `revoked_at`/`revoked_by` untouched and records
        no second `GRANT_REVOKED` event, matching PATs, task tokens, row
        filters, and column masks.

        Parameters
        ----------
        p
            The acting principal.
        grant_id
            The grant's id.
        commit
            If false, leave the change and its audit event in the session for the caller's commit.

        Raises
        ------
        NotFoundError
            If no grant has that id.
        ConflictError
            If revoking this grant would leave zero active instance admins.
        PermissionDenied
            If the acting principal does not hold the `ADMIN` role on the instance
            (`MANAGE_GRANT` works only with it).
        StepUpRequired
            In a browser session whose last passkey touch is older than 15 minutes.
        """
        authorize_admin_only(self._session, self._authz, p, Action.MANAGE_GRANT)
        require_step_up(p)
        grant = self._session.get(Grant, grant_id)
        if grant is None:
            raise NotFoundError(f"No grant {grant_id}.")
        if grant.revoked_at is not None:
            return
        guard_change(
            self._session,
            p,
            environment=grant.environment if grant.kind is not SecurableKind.INSTANCE else None,
            change=f"revoke {grant.role or grant.action} from {self._holder(grant)}",
        )
        if grant.role == Role.ADMIN and grant.kind == SecurableKind.INSTANCE:
            assert_admin_headroom(self._session, excluding_grant_id=grant.id)
        AuditService(self._session).record(
            p.id,
            AuditEventType.GRANT_REVOKED,
            securable=grant_scope(grant),
            detail={
                "grant_id": str(grant.id),
                "principal_id": str(grant.principal_id) if grant.principal_id is not None else None,
                "group_id": str(grant.group_id) if grant.group_id is not None else None,
                "role": grant.role.value if grant.role is not None else None,
                "action": grant.action.value if grant.action is not None else None,
            },
        )
        grant.revoked_at = datetime.now(UTC)
        grant.revoked_by = p.id
        if grant.role == Role.ADMIN and grant.kind == SecurableKind.INSTANCE:
            withdraw_links_of_lapsed_issuers(self._session, actor_id=p.id)
        if commit:
            self._session.commit()


def _admin_covered_ids(
    session: Session,
    *,
    exclude_grant_id: uuid.UUID | None = None,
    exclude_membership: tuple[uuid.UUID, uuid.UUID] | None = None,
) -> set[uuid.UUID]:
    """Collect every principal an unrevoked instance ADMIN grant covers, active or not.

    Parameters
    ----------
    session
        Database session.
    exclude_grant_id
        A grant to leave out (`active_instance_admin_ids`).
    exclude_membership
        A ``(group_id, principal_id)`` path to leave out (`active_instance_admin_ids`).

    Returns
    -------
    set of uuid.UUID
        The principals covered directly or through a group, whatever their `is_active`.
    """
    admin_grants = (
        session.execute(
            select(Grant).where(
                Grant.role == Role.ADMIN,
                Grant.kind == SecurableKind.INSTANCE,
                Grant.revoked_at.is_(None),
            )
        )
        .scalars()
        .all()
    )
    ids: set[uuid.UUID] = set()
    for admin_grant in admin_grants:
        if admin_grant.id == exclude_grant_id:
            continue
        if admin_grant.principal_id is not None:
            ids.add(admin_grant.principal_id)
        else:
            member_ids = (
                session.execute(
                    select(GroupMembership.principal_id).where(
                        GroupMembership.group_id == admin_grant.group_id
                    )
                )
                .scalars()
                .all()
            )
            ids.update(
                member_id
                for member_id in member_ids
                if exclude_membership != (admin_grant.group_id, member_id)
            )
    return ids


def mark_admin_holders(session: Session) -> None:
    """Mark everyone ADMIN now covers as having held it (`Principal.held_admin`), for good.

    Called wherever ADMIN can become someone's: a new grant (`GrantService.grant`, which also
    covers a group's members) and a new group membership (`GroupService.add_member`). The mark
    is never cleared, so an administrator who first loses ADMIN is still recovered only by the
    server operator (`lakana_core.identity.links.LinkService.issue_recovery`). A deactivated
    principal is marked too: reactivating them would make ADMIN effective again.

    Parameters
    ----------
    session
        Database session; flushed first so the change being made counts. The caller commits.
    """
    session.flush()
    ids = _admin_covered_ids(session)
    if ids:
        session.execute(
            update(Principal)
            .where(Principal.id.in_(ids), Principal.held_admin.is_(False))
            .values(held_admin=True)
            .execution_options(synchronize_session="fetch")
        )


def held_admin_ids(session: Session, rows: Iterable[Principal]) -> set[uuid.UUID]:
    """Say which of these principals hold instance ADMIN now or have ever held it.

    `Principal.held_admin`, or ADMIN covering them now (directly or through a group): a grant
    made before the mark existed is backfilled by migration 0070, and this is the second net.
    The one rule for who only the server operator may recover
    (`lakana_core.identity.links.LinkService.issue_recovery`) and for what the principal read
    routes show.

    Parameters
    ----------
    session
        Database session.
    rows
        The principals.

    Returns
    -------
    set of uuid.UUID
        The ids of those that hold or held ADMIN.
    """
    found = list(rows)
    unmarked = [row.id for row in found if not row.held_admin]
    current = active_instance_admin_ids(session) if unmarked else set()
    return {row.id for row in found if row.held_admin or row.id in current}


def active_instance_admin_ids(
    session: Session,
    *,
    exclude_grant_id: uuid.UUID | None = None,
    exclude_membership: tuple[uuid.UUID, uuid.UUID] | None = None,
) -> set[uuid.UUID]:
    """Collect the active principals holding an active instance ADMIN grant.

    Shared by `assert_admin_headroom` below (which calls this once with no
    exclusions to establish the current baseline, and once more with the
    exclusion under consideration) and `lakana_core.bootstrap.admin_exists`
    (which calls this with no exclusions and only checks the result is
    nonempty).

    Parameters
    ----------
    session
        Database session.
    exclude_grant_id
        A grant to treat as already revoked regardless of its stored
        `revoked_at`, for a revocation that hasn't been committed yet.
    exclude_membership
        A ``(group_id, principal_id)`` pair to treat as already removed, for a
        group-membership removal that hasn't been committed yet. Only that one
        path is taken away; the principal still counts through a direct grant
        or another group.

    Returns
    -------
    set of uuid.UUID
        Every principal, covered directly or through a group by some
        active, unrevoked, instance-scoped ADMIN grant not excluded
        above, whose own `Principal.is_active` is true.

    Notes
    -----
    `lakana_core.grants.admin.holds_instance_admin` asks the same question for
    one principal; a test asserts the two agree, so change them together.
    """
    ids = _admin_covered_ids(
        session, exclude_grant_id=exclude_grant_id, exclude_membership=exclude_membership
    )
    if not ids:
        return set()
    return set(
        session.execute(
            select(Principal.id).where(Principal.id.in_(ids), Principal.is_active.is_(True))
        )
        .scalars()
        .all()
    )


ISSUED_BY_ADMINS = ("invite", "recovery")
"""The kinds of sign-in link only an administrator issues, and only while one."""


def lapsed_issuer_reason(issuer: Principal | None, *, is_admin: bool) -> str | None:
    """Say why the issuer of an invite or recovery link may no longer stand behind it.

    Parameters
    ----------
    issuer
        The link's issuer (`SignInLink.issued_by`); `None` once that principal is gone.
    is_admin
        Whether the issuer holds instance ADMIN now (active, directly or through a group).

    Returns
    -------
    str or None
        ``issuer_gone``, ``issuer_deactivated`` or ``issuer_not_admin``; `None` while the
        issuer still holds the right the link needed (``ADMIN`` on the instance).
    """
    if issuer is None:
        return "issuer_gone"
    if not issuer.is_active:
        return "issuer_deactivated"
    if not is_admin:
        return "issuer_not_admin"
    return None


def withdraw_links_of_lapsed_issuers(session: Session, *, actor_id: uuid.UUID | None) -> int:
    """Withdraw the open invites and recovery links whose issuer lost the right to issue them.

    Called where an issuer can lose it: deactivation
    (`lakana_core.identity.principals.PrincipalService.deactivate_principal`), revoking an
    instance ADMIN grant (`GrantService.revoke`, also a group's, which a group's deletion
    needs first) and leaving a group that holds one (`GroupService.remove_member`). Using a
    link checks its issuer again (`lakana_core.identity.links.LinkService.redeem`), so this is
    the early half: the link is shown as withdrawn at once. An unused link past its expiry is
    withdrawn too; it was unusable already. Each withdrawal is one
    `SIGN_IN_LINK_WITHDRAWN` event with the reason `lapsed_issuer_reason` gives.

    Parameters
    ----------
    session
        Database session; flushed first so the change being made counts. The caller commits.
    actor_id
        Who made the change, for the audit events.

    Returns
    -------
    int
        How many links this call withdrew.
    """
    session.flush()
    rows = session.execute(
        select(SignInLink.id, SignInLink.kind, SignInLink.issued_by)
        .where(
            SignInLink.kind.in_(ISSUED_BY_ADMINS),
            SignInLink.used_at.is_(None),
            SignInLink.withdrawn_at.is_(None),
        )
        .order_by(SignInLink.created_at, SignInLink.id)
    ).all()
    if not rows:
        return 0
    admins = active_instance_admin_ids(session)
    now = datetime.now(UTC)
    audit = AuditService(session)
    count = 0
    for link_id, kind, issued_by in rows:
        issuer = session.get(Principal, issued_by) if issued_by is not None else None
        reason = lapsed_issuer_reason(issuer, is_admin=issued_by in admins)
        if reason is None:
            continue
        session.execute(
            update(SignInLink)
            .where(SignInLink.id == link_id, SignInLink.used_at.is_(None))
            .values(withdrawn_at=now, reserved_name=None)
            .execution_options(synchronize_session="fetch")
        )
        audit.record(
            actor_id,
            AuditEventType.SIGN_IN_LINK_WITHDRAWN,
            detail={
                "kind": kind,
                "link_id": str(link_id),
                "issuer": issuer.name if issuer is not None else None,
                "reason": reason,
            },
        )
        count += 1
    return count


def assert_admin_headroom(
    session: Session,
    *,
    excluding_principal_id: uuid.UUID | None = None,
    excluding_grant_id: uuid.UUID | None = None,
    excluding_membership: tuple[uuid.UUID, uuid.UUID] | None = None,
) -> None:
    """Refuse if the given exclusion would leave zero active instance admins.

    Shared by `GrantService.revoke` (excluding the grant being revoked) and
    `lakana_core.identity.principals.PrincipalService.deactivate_principal`/
    `lakana_core.identity.groups.GroupService.remove_member` (excluding the
    principal being deactivated, or only the membership being removed) — all reduce to the
    same question: after this change, does at least one active principal
    still hold an active `admin` grant at instance scope, directly or
    through a group? It takes `lock_admin_count` before it counts, so two
    such changes at once take turns and the second sees what the first left.
    `GroupService.delete_group` does not call this: it refuses outright while
    the group holds any active grant at all, so it can never reach a group
    that still holds a live admin grant for this to protect against.

    The same lock covers the break-glass count (`lakana_core.grants.break_glass`): while an
    administrator signs in through the identity provider, the change must leave at least one
    administrator who can sign in with a passkey.

    Parameters
    ----------
    session
        Database session.
    excluding_principal_id
        A principal to treat as inactive regardless of its stored
        `is_active`, for a deactivation or group-membership removal that
        hasn't been committed yet.
    excluding_grant_id
        A grant to treat as already revoked regardless of its stored
        `revoked_at`, for a revocation that hasn't been committed yet.
    excluding_membership
        A ``(group_id, principal_id)`` pair to treat as already removed, for a
        group-membership removal that hasn't been committed yet. Unlike
        `excluding_principal_id`, it takes away only that membership: a direct
        grant or another admin group still counts the principal.

    Raises
    ------
    ConflictError
        If no active principal would hold an active instance-scoped
        `admin` grant after the exclusion (`LAST_ADMIN_MESSAGE`), or the change would take the
        last unlinked administrator while a linked one remains (`LAST_UNLINKED_ADMIN_MESSAGE`).
    """
    lock_admin_count(session)
    # Only refuse when *this* exclusion is what would empty the set. An
    # instance that already has zero active admins (for example, before any
    # admin grant has ever been made) is a pre-existing condition this guard
    # does not need to protect — and must not block unrelated principal
    # changes over, or every deactivate/revoke call would fail forever.
    current_ids = active_instance_admin_ids(session)
    if not current_ids:
        return
    remaining_ids = active_instance_admin_ids(
        session,
        exclude_grant_id=excluding_grant_id,
        exclude_membership=excluding_membership,
    )
    remaining_ids.discard(excluding_principal_id)
    if not remaining_ids:
        raise ConflictError(LAST_ADMIN_MESSAGE)
    # An access apply checks the break-glass rule once, on the state it leaves.
    if ACCESS_APPLY_KEY not in session.info and breaks(
        session, before=current_ids, after=remaining_ids
    ):
        raise ConflictError(LAST_UNLINKED_ADMIN_MESSAGE)


def assert_break_glass_on_raise(
    session: Session,
    *,
    principal_id: uuid.UUID | None = None,
    group_id: uuid.UUID | None = None,
) -> None:
    """Refuse making people instance administrators when that breaks the break-glass rule.

    The raising side of `lakana_core.grants.break_glass`: a grant of instance ADMIN (to a person,
    or to a group and so to its members) or a new member of a group that holds it may make a
    linked person an administrator while no unlinked administrator remains. Takes
    `lock_admin_count` first, after the access lock the change took, and reads a group's members
    only then: a member added at the same moment either committed before (and counts) or waits
    for this change and then asks itself (review of #780). A concurrent removal of the last
    unlinked administrator takes turns with it the same way. Inside an access apply it does
    nothing: the apply checks the rule once, at its end.

    Parameters
    ----------
    session
        Database session.
    principal_id
        The person the change makes an administrator.
    group_id
        The group whose members the change makes administrators.

    Raises
    ------
    ConflictError
        With `LAST_UNLINKED_ADMIN_MESSAGE`, if the rule held and would not after the change.
    """
    if ACCESS_APPLY_KEY in session.info:
        return
    lock_admin_count(session)
    ids: set[uuid.UUID] = set()
    if principal_id is not None:
        ids.add(principal_id)
    if group_id is not None:
        ids.update(
            session.execute(
                select(GroupMembership.principal_id).where(GroupMembership.group_id == group_id)
            ).scalars()
        )
    before = active_instance_admin_ids(session)
    ids -= before
    if not ids:
        return
    joining = set(
        session.execute(
            select(Principal.id).where(Principal.id.in_(ids), Principal.is_active.is_(True))
        ).scalars()
    )
    if breaks(session, before=before, after=before | joining):
        raise ConflictError(LAST_UNLINKED_ADMIN_MESSAGE)
