"""Principal management: create, deactivate, look up, list."""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from datetime import datetime

from sqlalchemy import case, select
from sqlalchemy.orm import Session

from lakana_core.access.managed import guard_change, lock_access
from lakana_core.audit.service import ACCESS_APPLY_KEY, AuditService
from lakana_core.auth import Action, AuthorizationService, PrincipalRef, Securable
from lakana_core.errors import AlreadyExistsError, NotFoundError, PermissionDenied, ValidationError
from lakana_core.grants.admin import (
    acts_as_instance_admin,
    holds_instance_admin,
    require_admin_role,
)
from lakana_core.grants.admin_lock import lock_admin_count
from lakana_core.grants.service import (
    assert_admin_headroom,
    held_admin_ids,
    withdraw_links_of_lapsed_issuers,
)
from lakana_core.identifiers import refuse_outer_whitespace
from lakana_core.identity.links import (
    invisible_character_problem,
    name_length_problem,
    name_unavailable,
    withdraw_open_links,
)
from lakana_core.identity.oidc_links import ProviderLink, provider_link_of
from lakana_core.identity.sessions import (
    SessionService,
    require_step_up,
    token_window_days,
    token_window_ends_at,
    utc_now,
)
from lakana_core.languages import canonical_language, language_problem
from lakana_core.models import AuditEventType, Principal, PrincipalType
from lakana_core.pagination import (
    SMALLINT_KEY,
    Page,
    SortField,
    SortKey,
    name_contains,
    name_order,
    newest_first,
    parse_sort,
    sorted_page,
)

ADMIN_DEACTIVATION_CODE = "admin_deactivation_needs_admin"
"""The code of a refusal to deactivate an administrator."""

ADMIN_DEACTIVATION = (
    "Only an administrator may deactivate {name!r}. Ask someone with the ADMIN role on the "
    "instance."
)
"""The refusal of a deactivation (`{name}`)."""

PRINCIPAL_SORTS: dict[str, bool] = {"created": True, "name": False, "status": False}
"""The fields the principals list sorts by, each with whether it runs from the largest down by
default: the newest first, names from A, the active first."""


class PrincipalService:
    """Create, deactivate, and look up principals.

    Parameters
    ----------
    session
        Database session. Each method commits internally on success, the
        same contract `CatalogService` uses.
    authz
        Authorization service consulted before every mutating operation.
    """

    def __init__(self, session: Session, authz: AuthorizationService) -> None:
        self._session = session
        self._authz = authz

    def create_principal(
        self, p: PrincipalRef, *, name: str, type: PrincipalType, commit: bool = True
    ) -> Principal:
        """Create a new principal.

        Parameters
        ----------
        p
            The acting principal.
        name
            Unique name for the new principal.
        type
            Whether this is a human user or a service account. Today,
            both authenticate identically, via PAT — `type` is a label for
            display and audit until M7 gives `USER` a second, distinct
            authentication path.
        commit
            If false, leave the change and its audit event in the session for the caller's commit.

        Returns
        -------
        Principal
            The created row, active by default.

        Raises
        ------
        AlreadyExistsError
            If a principal with that name already exists, one whose name differs only in
            letter case (active or deactivated), or an open invite reserves the name
            (`lakana_core.identity.links.name_unavailable`).
        ValidationError
            If the name or its normalised form is over 255 characters
            (`lakana_core.identity.links.name_length_problem`), or it holds a control or format
            character or a line separator, or starts with a combining mark
            (`lakana_core.identity.links.invisible_character_problem`), or it starts or ends with
            a space (`lakana_core.identifiers.refuse_outer_whitespace`).
        PermissionDenied
            If the acting principal may not manage principals.
        StepUpRequired
            In a browser session whose last passkey touch is older than 15 minutes.
        """
        self._authz.authorize(p, Action.MANAGE_PRINCIPAL, Securable.instance_scope())
        require_step_up(p)
        existing = self._session.execute(
            select(Principal).where(Principal.name == name)
        ).scalar_one_or_none()
        if existing is not None:
            raise AlreadyExistsError(f"Principal {name!r} already exists.")
        problem = name_length_problem(name) or invisible_character_problem(name)
        if problem is not None:
            raise ValidationError(problem)
        refuse_outer_whitespace(name, what="Principal name")
        problem = name_unavailable(self._session, name, now=utc_now())
        if problem is not None:
            raise AlreadyExistsError(problem)
        self._guard(p, type, f"create service account {name}")
        principal = Principal(id=uuid.uuid4(), type=type, name=name, is_active=True)
        self._session.add(principal)
        AuditService(self._session).record(
            p.id,
            AuditEventType.PRINCIPAL_CREATED,
            detail={"principal": name, "type": type.value},
        )
        if commit:
            self._session.commit()
        return principal

    def _guard(self, p: PrincipalRef, type: PrincipalType, change: str) -> None:
        """Pass a service account's change through the guard of the managed `instance` scope.

        People are never in an access file, so only service accounts are guarded, and an
        override asked for on a person is refused as a stale flag (as in a scope no file
        manages).

        Parameters
        ----------
        p
            The acting principal, already authorized.
        type
            The type of the principal changed.
        change
            What is changed, for a service account.

        Raises
        ------
        ValidationError
            If `p` asks for an override and the principal is a person.
        """
        if type is not PrincipalType.SERVICE_ACCOUNT:
            if p.managed_override_reason is not None:
                raise ValidationError(
                    "people are not managed by an access file; repeat without `--override-managed`"
                )
            return
        guard_change(
            self._session,
            p,
            environment=None,
            change=change,
            authz=self._authz,
            action=Action.MANAGE_PRINCIPAL,
        )

    def deactivate_principal(self, p: PrincipalRef, name: str, *, commit: bool = True) -> None:
        """Deactivate a principal, revoking its access without deleting it.

        Every open browser session of the principal ends in the same commit, with reason
        ``deactivated`` (`SessionService.end_for_principal`), and every open sign-in link bound
        to it is withdrawn (`lakana_core.identity.links.withdraw_open_links`), and so is every
        open invite and recovery link it issued
        (`lakana_core.grants.service.withdraw_links_of_lapsed_issuers`).

        Idempotent: deactivating an already-inactive principal is a no-op
        — it records no second `PRINCIPAL_DEACTIVATED` event, and does not
        re-run the admin-headroom check (an already-inactive principal
        holds no headroom to lose).

        Parameters
        ----------
        p
            The acting principal.
        name
            Name of the principal to deactivate.
        commit
            If false, leave the change and its audit event in the session for the caller's commit.

        Raises
        ------
        NotFoundError
            If no principal has that name.
        ConflictError
            If deactivating this principal would leave zero active
            instance admins.
        PermissionDenied
            If the acting principal may not manage principals, or `name` is an instance
            administrator and the acting principal is not (`ADMIN_DEACTIVATION_CODE`).
        StepUpRequired
            In a browser session whose last passkey touch is older than 15 minutes.
        """
        self._authz.authorize(p, Action.MANAGE_PRINCIPAL, Securable.instance_scope())
        require_step_up(p)
        principal = self.get_principal_by_name(p, name)
        if not principal.is_active:
            return
        self._guard(p, principal.type, f"deactivate service account {name}")
        if ACCESS_APPLY_KEY not in self._session.info:
            lock_access(self._session, shared=True)
        lock_admin_count(self._session)
        if holds_instance_admin(self._session, principal.id):
            require_admin_role(
                self._session,
                self._authz,
                p,
                action=Action.MANAGE_PRINCIPAL,
                securable=Securable.instance_scope(),
                code=ADMIN_DEACTIVATION_CODE,
                message=ADMIN_DEACTIVATION.format(name=name),
            )
        assert_admin_headroom(self._session, excluding_principal_id=principal.id)
        principal.is_active = False
        AuditService(self._session).record(
            p.id,
            AuditEventType.PRINCIPAL_DEACTIVATED,
            detail={"principal": name, "type": principal.type.value},
        )
        SessionService(self._session, self._authz).end_for_principal(
            principal.id, "deactivated", commit=False
        )
        withdraw_open_links(self._session, principal.id, now=utc_now(), reason="deactivated")
        withdraw_links_of_lapsed_issuers(self._session, actor_id=p.id)
        if commit:
            self._session.commit()

    def get_principal_by_name(self, p: PrincipalRef, name: str) -> Principal:
        """Fetch a principal by name.

        Parameters
        ----------
        p
            The acting principal.
        name
            Principal name.

        Returns
        -------
        Principal
            The matching row.

        Raises
        ------
        NotFoundError
            If no principal has that name.
        PermissionDenied
            If the acting principal may not manage principals.
        """
        self._authz.authorize(p, Action.MANAGE_PRINCIPAL, Securable.instance_scope())
        principal = self._session.execute(
            select(Principal).where(Principal.name == name)
        ).scalar_one_or_none()
        if principal is None:
            raise NotFoundError(f"No principal named {name!r}.")
        return principal

    def list_principals(
        self,
        p: PrincipalRef,
        *,
        q: str | None = None,
        limit: int = 100,
        cursor: str | None = None,
        sort: str | None = None,
        order: str | None = None,
    ) -> Page[Principal]:
        """List principals, newest first, one page at a time.

        Parameters
        ----------
        p
            The acting principal.
        q
            Only principals whose name contains this text, in any letter case; ``%`` and ``_``
            are matched as themselves. Blank means every principal.
        limit
            Most principals returned.
        cursor
            The `next_cursor` of the previous page. Send the same `q` and sort with every page.
        sort
            What the list is sorted by: ``created`` (the default), ``name`` (in any letter case)
            or ``status``, the active before the deactivated, each by name.
        order
            ``asc`` or ``desc``; by default ``desc`` for ``created``, ``asc`` for the others.

        Returns
        -------
        Page of Principal
            The principals by creation time, newest first, equal times by id (or in the sort
            asked for), and the cursor of the next page.

        Raises
        ------
        PermissionDenied
            If the acting principal may not manage principals.
        ValidationError
            If `limit` is below 1, `sort` or `order` is unknown, or `cursor` is not one this
            server issued for the principals list in this sort.
        """
        self._authz.authorize(p, Action.MANAGE_PRINCIPAL, Securable.instance_scope())
        chosen = parse_sort(sort, order, PRINCIPAL_SORTS, "created")
        query = select(Principal)
        if q is not None and q.strip():
            query = query.where(name_contains(Principal.name, q.strip()))
        if chosen != ("created", True):
            by_name = SortKey(name_order(self._session, Principal.name), str)
            fields = {
                "created": SortField((SortKey(Principal.created_at, datetime),), descending=True),
                "name": SortField((by_name,), descending=False),
                "status": SortField(
                    (
                        SortKey(case((Principal.is_active, 0), else_=1), SMALLINT_KEY),
                        by_name._replace(descending=False),
                    ),
                    descending=False,
                ),
            }
            return sorted_page(
                self._session,
                query,
                kind="principals",
                sort=chosen,
                field=fields[chosen.field],
                row_id=Principal.id,
                limit=limit,
                cursor=cursor,
            )
        return newest_first(
            self._session,
            query,
            kind="principals",
            at=Principal.created_at,
            row_id=Principal.id,
            at_of=lambda row: row.created_at,
            limit=limit,
            cursor=cursor,
        )

    def held_admin_of(
        self, p: PrincipalRef, rows: Iterable[Principal]
    ) -> dict[uuid.UUID, bool] | None:
        """Say, for an administrator, which of these principals hold or have held ADMIN.

        Such a person is recovered only by the server operator (`held_admin_ids`), so the
        interface shows the operator's command for them instead of a button. Read-only, and only
        for an administrator: someone who may only manage principals does not learn who is one.

        Parameters
        ----------
        p
            The acting principal, already allowed to read `rows`.
        rows
            The principals.

        Returns
        -------
        dict of uuid.UUID to bool, or None
            Each principal's answer, or `None` when `p` is not an instance administrator.
        """
        if not acts_as_instance_admin(self._session, self._authz, p):
            return None
        found = list(rows)
        held = held_admin_ids(self._session, found)
        return {row.id: row.id in held for row in found}

    def provider_links_of(
        self, p: PrincipalRef, rows: Iterable[Principal]
    ) -> dict[uuid.UUID, ProviderLink | None]:
        """Describe the links to the identity provider an administrator, or the person, may see.

        Read-only. Someone who may only manage principals sees no one's link but their own.

        Parameters
        ----------
        p
            The acting principal, already allowed to read `rows`.
        rows
            The principals.

        Returns
        -------
        dict of uuid.UUID to ProviderLink or None
            Each principal's link (`lakana_core.identity.oidc_links.provider_link_of`); `None`
            for one who is not linked, or whose link `p` may not see.
        """
        admin = acts_as_instance_admin(self._session, self._authz, p)
        days = token_window_days(self._session)
        return {
            row.id: (
                provider_link_of(self._session, row, days=days) if admin or row.id == p.id else None
            )
            for row in rows
        }

    def own_token_window_ends_at(self, p: PrincipalRef) -> datetime | None:
        """Say until when the caller's personal tokens work, if the identity provider limits them.

        Parameters
        ----------
        p
            The caller.

        Returns
        -------
        datetime or None
            The end of the caller's token window; `None` when they are not linked.
        """
        row = self._session.get(Principal, p.id)
        return token_window_ends_at(self._session, row) if row is not None else None

    def set_own_language(self, p: PrincipalRef, language: str | None) -> str | None:
        """Set or reset the caller's own preferred language for catalog texts.

        Not audited: a display preference of one's own, which changes nothing anyone else sees.

        Parameters
        ----------
        p
            The caller.
        language
            A tag, any case; `None` to reset.

        Returns
        -------
        str or None
            The stored canonical tag.

        Raises
        ------
        PermissionDenied
            For a caller signed in with a task or CI token.
        ValidationError
            For a tag outside the subset.
        NotFoundError
            If the caller's principal no longer exists.
        """
        if p.task_scope is not None or p.ci_scope is not None:
            raise PermissionDenied(
                "a task or CI token cannot change its principal's profile; "
                "use a personal access token"
            )
        canonical = None
        if language is not None:
            canonical = canonical_language(language.strip())
            if canonical is None:
                raise ValidationError(
                    f"language: {language_problem(language.strip())}; use the tag, for example `de`"
                )
        principal = self._session.get(Principal, p.id)
        if principal is None:
            raise NotFoundError("Your principal no longer exists.")
        principal.language = canonical
        self._session.commit()
        return canonical
