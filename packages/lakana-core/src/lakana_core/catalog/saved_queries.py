"""Saved queries: SQL text a person keeps under a name, private or shared in its environment.

A saved query is only text and an environment. Running it is an ordinary query that whoever runs
it submits with their own rights; it never runs with its author's.

Who sees a saved query in a live environment:

- its owner, always, with or without `SUBMIT_QUERY` there today (so they can clean up);
- for a shared (``everyone``) one, whoever holds `SUBMIT_QUERY` on its environment, so nobody
  sees a query they cannot run;
- an instance administrator (personal token or session), every one: the SQL of a private one
  only with `READ_QUERY_TEXT` on the instance as well.

Anyone else gets the same 404 as for a missing one. A deleted environment hides its saved
queries, a restore shows them again, and a purge removes them. Only the owner updates, and only
while they hold `SUBMIT_QUERY` there; the owner or an administrator deletes. A task's token is
refused everything. Each change is audited in its own transaction, never with the SQL. An
administrator's read that shows someone else's private saved query is recorded as
`ACTIVITY_VIEWED` (`View.SAVED_QUERIES`, the environment as scope) before it is returned, once
per window, and refused if it cannot be (`record_view`).

The lists show no SQL: a list's statement selects every column but the text, and keeps, orders,
resumes and cuts the page in the database (`list_page`). Reading one saved query shows its SQL.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import ColumnElement, and_, exists, or_, select, true
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from lakana_core.audit.service import AuditService
from lakana_core.audit.views import View, ViewDetail, record_view, sessions_like
from lakana_core.auth import Action, AuthorizationService, PrincipalRef, Securable, permits_each
from lakana_core.config import ViewAuditConfig
from lakana_core.errors import (
    AlreadyExistsError,
    CursorInvalidError,
    NotFoundError,
    PermissionDenied,
    ValidationError,
)
from lakana_core.grants.admin import acts_as_instance_admin
from lakana_core.identifiers import hidden_character
from lakana_core.models import (
    LIVE_ENVIRONMENT,
    AuditEventType,
    Environment,
    Principal,
    SavedQuery,
    SavedQueryVisibility,
)
from lakana_core.pagination import (
    BAD_CURSOR,
    LIST_LIMIT_DEFAULT,
    Page,
    SortedPosition,
    SortField,
    SortKey,
    after_sorted,
    check_list_limit,
    decode_tuple_cursor,
    encode_tuple_cursor,
    parse_sort,
    sorted_order,
    sorted_page,
    stores_nul,
)

SAVED_QUERY_NAME_MAX = 200
"""The most characters of a saved query's name, after stripping."""

TASK_TOKEN_REFUSED = (  # nosec B105 -- a refusal sentence, not a credential
    "Saved queries belong to people and service accounts; a task's token cannot read or change "
    "them."
)
"""Why every saved-query operation refuses a task's token."""

NAME_REFUSED = "A saved query's name is one line of 1 to 200 visible characters."
"""Why a name is refused: empty after stripping, too long, or holding a hidden character."""

SQL_EMPTY = "A saved query needs SQL; the text sent is empty."
"""Why SQL that is empty after stripping is refused."""

SQL_NUL = "A saved query's SQL cannot hold a NUL character."
"""Why SQL holding U+0000 is refused: no database stores it in text."""

ONLY_OWNER_UPDATES = (
    "Only the owner of a saved query can change it; save a copy under your own name instead."
)
"""Why an update by anyone but the owner is refused."""

ONLY_OWNER_OR_ADMIN_DELETES = "Only the owner of a saved query or an administrator can delete it."
"""Why a delete by anyone but the owner or an administrator is refused."""

_ONE_ENVIRONMENT, _EVERY_ENVIRONMENT = "saved-queries", "all-saved-queries"
"""The cursor kinds of the per-environment list and of the cross-environment list."""

SAVED_QUERY_SORTS: dict[str, bool] = {"name": False, "updated": True, "created": True}
"""The fields the saved-query lists sort by, each with whether it runs from the largest down by
default: names from A, the latest changed or saved first."""

_OWNER_ACTIONS = ("update", "delete")
_DELETE_ONLY = ("delete",)


@dataclass(frozen=True)
class _Fields:
    """What deciding whether and how a caller sees a saved query reads of it: all but the SQL.

    Parameters
    ----------
    id
        The saved query's id.
    environment_id
        Its environment.
    name
        Its name.
    visibility
        ``private`` or ``everyone``.
    owner_id
        Its owner, `None` once the owner's principal is deleted.
    created_at
        When it was created.
    updated_at
        When it was last changed.
    """

    id: uuid.UUID
    environment_id: uuid.UUID
    name: str
    visibility: str
    owner_id: uuid.UUID | None
    created_at: datetime
    updated_at: datetime

    @classmethod
    def of(cls, row: SavedQuery) -> _Fields:
        """Take the fields of a loaded saved query.

        Parameters
        ----------
        row
            The saved query.

        Returns
        -------
        _Fields
            Its fields.
        """
        return cls(
            row.id,
            row.environment_id,
            row.name,
            row.visibility,
            row.owner_id,
            row.created_at,
            row.updated_at,
        )


_LISTED = (
    SavedQuery.id,
    SavedQuery.environment_id,
    SavedQuery.name,
    SavedQuery.visibility,
    SavedQuery.owner_id,
    SavedQuery.created_at,
    SavedQuery.updated_at,
)
"""The columns a list selects, in the order of `_Fields`: never `sql_text`."""


@dataclass(frozen=True)
class SavedQueryView:
    """A saved query as one caller sees it.

    Parameters
    ----------
    id
        The saved query's id.
    environment
        The name of its environment.
    name
        Its name.
    sql
        Its SQL; `None` in a list, and when the caller may not read it: an administrator's view
        of someone else's private query without `READ_QUERY_TEXT`.
    visibility
        ``private`` or ``everyone``.
    owner
        The owner's name, or `None` once the owner's principal is deleted.
    former_owner
        Whether the owner's principal is deleted.
    actions
        What the caller may do with it: ``update`` and ``delete`` for the owner (``update`` only
        while they hold `SUBMIT_QUERY` there), ``delete`` for an administrator who is not the
        owner, nothing for anyone else.
    created_at
        When it was created.
    updated_at
        When it was last changed.
    """

    id: uuid.UUID
    environment: str
    name: str
    sql: str | None
    visibility: str
    owner: str | None
    former_owner: bool
    actions: tuple[str, ...]
    created_at: datetime
    updated_at: datetime


class _Reader:
    """What one caller may see and do among the saved queries of some environments.

    Parameters
    ----------
    p
        The caller.
    admin
        Whether the caller acts as an instance administrator.
    queryable
        The ids of the environments where the caller holds `SUBMIT_QUERY`.
    reads_text
        Asks whether the caller holds `READ_QUERY_TEXT` on the instance; asked only when a
        read of one saved query (a list shows no SQL) is someone else's private one.
    """

    def __init__(
        self,
        p: PrincipalRef,
        *,
        admin: bool,
        queryable: frozenset[uuid.UUID],
        reads_text: Callable[[], bool],
    ) -> None:
        self.p = p
        self.admin = admin
        self.queryable = queryable
        self._reads_text = reads_text

    def visible(self) -> ColumnElement[bool]:
        """Keep the saved queries the caller sees, as one SQL condition.

        Returns
        -------
        ColumnElement
            Their own, the shared ones of an environment where they may query, or every one
            for an administrator.
        """
        if self.admin:
            return true()
        return or_(
            SavedQuery.owner_id == self.p.id,
            and_(
                SavedQuery.visibility == SavedQueryVisibility.EVERYONE.value,
                SavedQuery.environment_id.in_(self.queryable),
            ),
        )

    def sees(self, row: _Fields) -> bool:
        """Say whether the caller sees one saved query: `visible` for a single row.

        Parameters
        ----------
        row
            The saved query.

        Returns
        -------
        bool
            Whether it is theirs, shared where they may query, or they are an administrator.
        """
        return (
            self.admin
            or row.owner_id == self.p.id
            or (
                row.visibility == SavedQueryVisibility.EVERYONE
                and row.environment_id in self.queryable
            )
        )

    def others_private(self, row: _Fields) -> bool:
        """Say whether a saved query is someone else's private one, seen only as administrator.

        Parameters
        ----------
        row
            The saved query.

        Returns
        -------
        bool
            Whether it is private and not the caller's.
        """
        return row.owner_id != self.p.id and row.visibility == SavedQueryVisibility.PRIVATE

    def view(
        self, row: _Fields, environment: str, owner: str | None, sql: str | None
    ) -> SavedQueryView:
        """Show a saved query the caller sees.

        Parameters
        ----------
        row
            The saved query.
        environment
            Its environment's name.
        owner
            Its owner's name, or `None` once the owner's principal is deleted.
        sql
            Its SQL, or `None` for a list, which shows none.

        Returns
        -------
        SavedQueryView
            The view, its SQL withheld from an administrator without `READ_QUERY_TEXT` reading
            someone else's private query.
        """
        own = row.owner_id == self.p.id
        shows_sql = sql is not None and (
            own
            or row.visibility == SavedQueryVisibility.EVERYONE
            or (self.admin and self._reads_text())
        )
        if own:
            actions = _OWNER_ACTIONS if row.environment_id in self.queryable else _DELETE_ONLY
        else:
            actions = _DELETE_ONLY if self.admin else ()
        return SavedQueryView(
            id=row.id,
            environment=environment,
            name=row.name,
            sql=sql if shows_sql else None,
            visibility=row.visibility,
            owner=owner,
            former_owner=row.owner_id is None,
            actions=actions,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )


def _checked_name(name: str) -> str:
    """Strip a saved query's name and check that it is one line of visible characters.

    Parameters
    ----------
    name
        The name as typed.

    Returns
    -------
    str
        The name without surrounding blanks.

    Raises
    ------
    ValidationError
        If it is empty after stripping, longer than `SAVED_QUERY_NAME_MAX`, or holds a control,
        format or surrogate character or a line or paragraph separator.
    """
    stripped = name.strip()
    if not 1 <= len(stripped) <= SAVED_QUERY_NAME_MAX or hidden_character(stripped) is not None:
        raise ValidationError(NAME_REFUSED)
    return stripped


def _checked_fields(name: str, sql: str, visibility: str) -> tuple[str, SavedQueryVisibility]:
    """Check the fields of a saved query a caller sends.

    The SQL's length is the server's to check (`LAKANA_QUERY_LIMITS__MAX_STATEMENT_CHARS`),
    before it calls this service.

    Parameters
    ----------
    name
        The name as typed.
    sql
        The SQL, stored as sent.
    visibility
        ``private`` or ``everyone``.

    Returns
    -------
    tuple of (str, SavedQueryVisibility)
        The stripped name and the visibility.

    Raises
    ------
    ValidationError
        If the name is not one line of 1 to 200 visible characters, the SQL is empty after
        stripping or holds a NUL character, or the visibility is another word.
    """
    stripped = _checked_name(name)
    if not sql.strip():
        raise ValidationError(SQL_EMPTY)
    if "\x00" in sql:
        raise ValidationError(SQL_NUL)
    try:
        chosen = SavedQueryVisibility(visibility)
    except ValueError:
        raise ValidationError(
            f"visibility is 'private' or 'everyone', not {visibility!r}."
        ) from None
    return stripped, chosen


def by_code_point(dialect: str, column: ColumnElement[str]) -> ColumnElement[str]:
    """Compare a text column by code point, as Python does and the lists' cursors hold.

    SQLite compares text by its UTF-8 bytes already, which is code-point order; Postgres
    compares under the database's collation unless told ``"C"``.

    Parameters
    ----------
    dialect
        The name of the database's dialect (``sqlite``, ``postgresql``).
    column
        The column.

    Returns
    -------
    ColumnElement
        It, collated ``"C"`` on Postgres.
    """
    if dialect == "postgresql":
        return column.collate("C")
    return column


def _position(kind: str, cursor: str, *, nul: bool) -> SortedPosition:
    """Read where the previous page of a list ended from its cursor.

    Parameters
    ----------
    kind
        The list being read.
    cursor
        The `next_cursor` the client sent back: the folded name, the environment's name and the
        id of the page's last saved query.
    nul
        Whether the database can hold a NUL in a name (`stores_nul`).

    Returns
    -------
    SortedPosition
        The folded name and the environment's name, and the id.

    Raises
    ------
    CursorInvalidError
        If `cursor` is not one this server could have issued, or belongs to the other list.
    """
    key = decode_tuple_cursor(kind, cursor, nul=nul)
    if len(key) != 3:
        raise CursorInvalidError(BAD_CURSOR)
    try:
        row_id = uuid.UUID(key[2])
    except ValueError:
        raise CursorInvalidError(BAD_CURSOR) from None
    return SortedPosition((key[0], key[1]), row_id)


def _refuse_task_token(p: PrincipalRef) -> None:
    """Refuse a task's token every saved-query operation.

    Parameters
    ----------
    p
        The caller.

    Raises
    ------
    PermissionDenied
        If `p` authenticated with a task token.
    """
    if p.task_scope is not None:
        raise PermissionDenied(TASK_TOKEN_REFUSED)


class SavedQueryService:
    """Create, read, change and delete saved queries, and list them one page at a time.

    Parameters
    ----------
    session
        Database session. Each change commits on success, with its audit event.
    authz
        Authorization service consulted before every operation.
    view_audit
        Whether and how often an administrator's read of someone else's private saved query is
        audited (`LAKANA_VIEW_AUDIT__*`); the defaults when `None`.
    """

    def __init__(
        self,
        session: Session,
        authz: AuthorizationService,
        *,
        view_audit: ViewAuditConfig | None = None,
    ) -> None:
        self._session = session
        self._authz = authz
        self._view_audit = view_audit or ViewAuditConfig()

    def create(
        self,
        p: PrincipalRef,
        environment: str,
        *,
        name: str,
        sql: str,
        visibility: str = "private",
    ) -> SavedQueryView:
        """Save SQL under a name in an environment, owned by the caller.

        Parameters
        ----------
        p
            The caller, the owner.
        environment
            The environment's name; fixed for the saved query's life.
        name
            The name; stored without surrounding blanks.
        sql
            The SQL, stored as sent.
        visibility
            ``private`` (the default) or ``everyone``.

        Returns
        -------
        SavedQueryView
            The saved query, as its owner sees it.

        Raises
        ------
        PermissionDenied
            If `p` authenticated with a task token, or lacks `SUBMIT_QUERY` on the environment.
        NotFoundError
            If the environment does not exist.
        ValidationError
            If a field is refused (`_checked_fields`).
        AlreadyExistsError
            If the caller already has a saved query of that name there.
        """
        _refuse_task_token(p)
        env = self._environment(environment)
        self._authz.authorize(p, Action.SUBMIT_QUERY, Securable.environment_scope(environment))
        stripped, chosen = _checked_fields(name, sql, visibility)
        self._refuse_duplicate(p, env, stripped, None)
        row = SavedQuery(id=uuid.uuid4(), environment_id=env.id, owner_id=p.id)
        self._session.add(row)
        return self._save(p, env, row, stripped, sql, chosen, AuditEventType.SAVED_QUERY_CREATED)

    def get(self, p: PrincipalRef, environment: str, saved_query_id: uuid.UUID) -> SavedQueryView:
        """Read one saved query the caller sees.

        Parameters
        ----------
        p
            The caller.
        environment
            The environment's name.
        saved_query_id
            The saved query's id.

        Returns
        -------
        SavedQueryView
            The saved query as the caller sees it.

        Raises
        ------
        PermissionDenied
            If `p` authenticated with a task token.
        NotFoundError
            If the environment does not exist, or holds no such saved query that the caller
            sees.
        AuditUnavailableError
            If an administrator's read of someone else's private saved query could not be
            recorded (`_audit_view`); nothing is returned.
        """
        _refuse_task_token(p)
        env = self._environment(environment)
        row, owner, reader = self._seen(p, env, saved_query_id)
        fields = _Fields.of(row)
        view = reader.view(fields, env.name, owner, row.sql_text)
        if reader.others_private(fields):
            self._audit_view(p, env.name, [view], {view.id: row.owner_id}, limit=None)
        return view

    def update(
        self,
        p: PrincipalRef,
        environment: str,
        saved_query_id: uuid.UUID,
        *,
        name: str,
        sql: str,
        visibility: str,
    ) -> SavedQueryView:
        """Replace the name, SQL and visibility of one of the caller's saved queries.

        The environment never changes; saving in another one is a new `create`.

        Parameters
        ----------
        p
            The caller, who must be the owner.
        environment
            The environment's name.
        saved_query_id
            The saved query's id.
        name
            The new name; stored without surrounding blanks.
        sql
            The new SQL, stored as sent.
        visibility
            ``private`` or ``everyone``.

        Returns
        -------
        SavedQueryView
            The changed saved query, as its owner sees it.

        Raises
        ------
        PermissionDenied
            If `p` authenticated with a task token, is not the owner, or lacks `SUBMIT_QUERY`
            on the environment now.
        NotFoundError
            If the environment does not exist, or holds no such saved query that the caller
            sees.
        ValidationError
            If a field is refused (`_checked_fields`).
        AlreadyExistsError
            If the caller already has another saved query of that name there.
        """
        _refuse_task_token(p)
        env = self._environment(environment)
        row, _, _ = self._seen(p, env, saved_query_id)
        if row.owner_id != p.id:
            raise PermissionDenied(ONLY_OWNER_UPDATES)
        self._authz.authorize(p, Action.SUBMIT_QUERY, Securable.environment_scope(env.name))
        stripped, chosen = _checked_fields(name, sql, visibility)
        self._refuse_duplicate(p, env, stripped, row.id)
        return self._save(p, env, row, stripped, sql, chosen, AuditEventType.SAVED_QUERY_UPDATED)

    def delete(self, p: PrincipalRef, environment: str, saved_query_id: uuid.UUID) -> None:
        """Delete a saved query: the owner's own, or any one the caller sees as administrator.

        Parameters
        ----------
        p
            The caller.
        environment
            The environment's name.
        saved_query_id
            The saved query's id.

        Raises
        ------
        PermissionDenied
            If `p` authenticated with a task token, or is neither the owner nor an
            administrator.
        NotFoundError
            If the environment does not exist, or holds no such saved query that the caller
            sees.
        """
        _refuse_task_token(p)
        env = self._environment(environment)
        row, owner, reader = self._seen(p, env, saved_query_id)
        if row.owner_id != p.id and not reader.admin:
            raise PermissionDenied(ONLY_OWNER_OR_ADMIN_DELETES)
        self._record(p, env, row, owner, AuditEventType.SAVED_QUERY_DELETED)
        self._session.delete(row)
        self._session.commit()

    def list_page(
        self,
        p: PrincipalRef,
        *,
        environment: str | None = None,
        limit: int = LIST_LIMIT_DEFAULT,
        cursor: str | None = None,
        sort: str | None = None,
        order: str | None = None,
    ) -> Page[SavedQueryView]:
        """List the saved queries the caller sees, by name, one page at a time, without their SQL.

        With an `environment`, the saved queries of that environment; the caller needs
        `SUBMIT_QUERY` there unless they own one there or are an administrator. Without one,
        those of every live environment, the caller's `SUBMIT_QUERY` on each asked in one
        `permits_each` batch. Either way the page is read with one statement whose condition
        holds what the caller sees and where the previous page ended, ordered and cut in the
        database; it selects no SQL text. The order is the name in any letter case
        (`SavedQuery.name_key`), then the environment, then the id, each by code point; the two
        lists have their own cursors. Another `sort` orders the same saved queries otherwise,
        with a cursor of its own; it shows exactly what the list by name shows.

        Parameters
        ----------
        p
            The caller.
        environment
            The environment's name, or `None` for every environment.
        limit
            The page size, 1 to `LIST_LIMIT_MAX`.
        cursor
            The `next_cursor` of the previous page of the same list and sort, or `None` for the
            first.
        sort
            What the list is sorted by: ``name`` (the default), ``updated`` or ``created``;
            equal times by id.
        order
            ``asc`` or ``desc``; by default ``asc`` for ``name``, ``desc`` for the times.

        Returns
        -------
        Page of SavedQueryView
            This page's saved queries, each with `sql` `None`, and the cursor of the next page,
            `None` on the last.

        Raises
        ------
        PermissionDenied
            If `p` authenticated with a task token, or, for one environment, lacks
            `SUBMIT_QUERY` there, owns no saved query there and is not an administrator.
        NotFoundError
            If the named environment does not exist.
        ValidationError
            If `limit` is out of range, `sort` or `order` is unknown, or `cursor` is malformed,
            from the other list or from another sort.
        AuditUnavailableError
            If the page holds someone else's private saved query (an administrator's list) and
            the view could not be recorded (`_audit_view`); nothing is returned.
        """
        _refuse_task_token(p)
        chosen = parse_sort(sort, order, SAVED_QUERY_SORTS, "name")
        conditions: list[ColumnElement[bool]] = [LIVE_ENVIRONMENT]
        if environment is None:
            live = self._session.execute(
                select(Environment.id, Environment.name).where(LIVE_ENVIRONMENT)
            ).all()
            reader = self._reader(p, {env_id: name for env_id, name in live})
        else:
            env = self._environment(environment)
            reader = self._reader(p, {env.id: env.name})
            if not (reader.queryable or reader.admin or self._owns_one(p, env)):
                self._authz.authorize(p, Action.SUBMIT_QUERY, Securable.environment_scope(env.name))
            conditions.append(SavedQuery.environment_id == env.id)
        check_list_limit(limit)
        kind = _EVERY_ENVIRONMENT if environment is None else _ONE_ENVIRONMENT
        keys = [
            SavedQuery.name_key.expression,
            by_code_point(self._session.get_bind().dialect.name, Environment.name.expression),
        ]
        row_id = SavedQuery.id.expression
        listed = (
            select(*_LISTED, SavedQuery.name_key, Environment.name, Principal.name)
            .join(Environment, Environment.id == SavedQuery.environment_id)
            .outerjoin(Principal, Principal.id == SavedQuery.owner_id)
            .where(*conditions, reader.visible())
        )
        if chosen != ("name", False):
            fields = {
                "name": SortField(tuple(SortKey(key, str) for key in keys), descending=False),
                "updated": SortField((SortKey(SavedQuery.updated_at, datetime),), descending=True),
                "created": SortField((SortKey(SavedQuery.created_at, datetime),), descending=True),
            }
            found = sorted_page(
                self._session,
                listed,
                kind=kind,
                sort=chosen,
                field=fields[chosen.field],
                row_id=row_id,
                limit=limit,
                cursor=cursor,
            )
            rows, next_cursor = found.items, found.next_cursor
        else:
            at = None if cursor is None else _position(kind, cursor, nul=stores_nul(self._session))
            rows = self._session.execute(
                listed.where(after_sorted(keys, row_id, False, at))
                .order_by(*sorted_order(keys, row_id, False))
                .limit(limit + 1)
            ).all()
            next_cursor = None
            if len(rows) > limit:
                # The cursor holds the last item's sort keys as stored, which the next page
                # compares.
                last = rows[limit - 1]
                next_cursor = encode_tuple_cursor(kind, (last[-3], last[-2], str(last[0])))
        shown = [(_Fields(*row[: len(_LISTED)]), row[-2], row[-1]) for row in rows[:limit]]
        page = Page(
            [reader.view(fields, env_name, owner, None) for fields, env_name, owner in shown],
            next_cursor,
        )
        others_private = {f.id: f.owner_id for f, _, _ in shown if reader.others_private(f)}
        if others_private:
            for env_name in sorted({v.environment for v in page.items}):
                self._audit_view(
                    p,
                    env_name,
                    [v for v in page.items if v.environment == env_name],
                    others_private,
                    limit=limit,
                )
        return page

    def _audit_view(
        self,
        p: PrincipalRef,
        environment: str,
        shown: list[SavedQueryView],
        others_private: Mapping[uuid.UUID, uuid.UUID | None],
        *,
        limit: int | None,
    ) -> None:
        """Record an administrator's read that shows someone else's private saved query.

        One `ACTIVITY_VIEWED` row (`View.SAVED_QUERIES`, the environment as scope) per viewer
        and environment within the window (`record_view`); an answer that shows no one else's
        private saved query writes nothing. The detail holds the counts and the page size, never
        a name, an id or SQL.

        Parameters
        ----------
        p
            The reader.
        environment
            The environment whose saved queries are shown.
        shown
            The saved queries of that environment in the answer.
        others_private
            The owners of the other people's private saved queries the read found, by id.
        limit
            The page size of a list, `None` for a read of one saved query.

        Raises
        ------
        AuditUnavailableError
            If the row could not be written; the answer is not returned.
        """
        owners = [others_private[v.id] for v in shown if v.id in others_private]
        record_view(
            sessions_like(self._session),
            p,
            View.SAVED_QUERIES,
            Securable.environment_scope(environment),
            None,
            ViewDetail(
                filters={} if limit is None else {"limit": limit},
                rows_shown=len(shown),
                others_shown=len(owners),
                distinct_others=len(set(owners)),
            ),
            config=self._view_audit,
        )

    def _environment(self, environment: str) -> Environment:
        """Find a live environment by name.

        Parameters
        ----------
        environment
            The name.

        Returns
        -------
        Environment
            The row.

        Raises
        ------
        NotFoundError
            If there is none, or it is deleted.
        """
        env = self._session.execute(
            select(Environment).where(Environment.name == environment, LIVE_ENVIRONMENT)
        ).scalar_one_or_none()
        if env is None:
            raise NotFoundError(f"No environment named {environment!r}.")
        return env

    def _reader(self, p: PrincipalRef, environments: Mapping[uuid.UUID, str]) -> _Reader:
        """Ask what the caller may see in some environments, `SUBMIT_QUERY` in one batch.

        Parameters
        ----------
        p
            The caller.
        environments
            The environments' names by id.

        Returns
        -------
        _Reader
            The caller's rights. An administrator is one with the `ADMIN` role at instance
            scope who authenticated with a personal token or a session, never a CI token.
        """
        ids = list(environments)
        answers = (
            permits_each(
                self._authz,
                p,
                [
                    (Action.SUBMIT_QUERY, Securable.environment_scope(n))
                    for n in environments.values()
                ],
            )
            if ids
            else []
        )
        return _Reader(
            p,
            admin=p.ci_scope is None and acts_as_instance_admin(self._session, self._authz, p),
            queryable=frozenset(i for i, ok in zip(ids, answers, strict=True) if ok),
            reads_text=lambda: self._authz.permits(
                p, Action.READ_QUERY_TEXT, Securable.instance_scope()
            ),
        )

    def _seen(
        self, p: PrincipalRef, env: Environment, saved_query_id: uuid.UUID
    ) -> tuple[SavedQuery, str | None, _Reader]:
        """Find a saved query the caller sees in a live environment.

        Parameters
        ----------
        p
            The caller.
        env
            The environment.
        saved_query_id
            The saved query's id.

        Returns
        -------
        tuple of (SavedQuery, str or None, _Reader)
            The row, its owner's name (`None` once deleted) and the caller's rights.

        Raises
        ------
        NotFoundError
            If the environment holds no such saved query, or the caller does not see it; the
            same text for both.
        """
        found = self._session.execute(
            select(SavedQuery, Principal.name)
            .outerjoin(Principal, Principal.id == SavedQuery.owner_id)
            .where(SavedQuery.id == saved_query_id, SavedQuery.environment_id == env.id)
        ).one_or_none()
        if found is not None:
            row, owner = found
            reader = self._reader(p, {env.id: env.name})
            if reader.sees(_Fields.of(row)):
                return row, owner, reader
        raise NotFoundError(f"No saved query {saved_query_id} in {env.name!r}.")

    def _owns_one(self, p: PrincipalRef, env: Environment) -> bool:
        """Say whether the caller owns a saved query in an environment.

        Parameters
        ----------
        p
            The caller.
        env
            The environment.

        Returns
        -------
        bool
            Whether one exists.
        """
        return bool(
            self._session.execute(
                select(
                    exists().where(SavedQuery.environment_id == env.id, SavedQuery.owner_id == p.id)
                )
            ).scalar()
        )

    def _refuse_duplicate(
        self, p: PrincipalRef, env: Environment, name: str, saved_query_id: uuid.UUID | None
    ) -> None:
        """Refuse a name the caller already gave another saved query in the environment.

        Parameters
        ----------
        p
            The caller, the owner.
        env
            The environment.
        name
            The stripped name.
        saved_query_id
            The saved query being changed, which may keep its name; `None` for a new one.

        Raises
        ------
        AlreadyExistsError
            If another of the caller's saved queries there has the name; the message names it.
        """
        conditions: list[Any] = [
            SavedQuery.environment_id == env.id,
            SavedQuery.owner_id == p.id,
            SavedQuery.name == name,
        ]
        if saved_query_id is not None:
            conditions.append(SavedQuery.id != saved_query_id)
        existing = self._session.execute(select(SavedQuery.id).where(*conditions)).scalar()
        if existing is not None:
            raise AlreadyExistsError(
                f"You already have a saved query named {name!r} in {env.name!r} ({existing}); "
                "choose another name, or update that one."
            )

    def _save(
        self,
        p: PrincipalRef,
        env: Environment,
        row: SavedQuery,
        name: str,
        sql: str,
        visibility: SavedQueryVisibility,
        event: AuditEventType,
    ) -> SavedQueryView:
        """Write the fields of one of the caller's saved queries, audit it and commit.

        Parameters
        ----------
        p
            The caller, the owner.
        env
            The environment.
        row
            The saved query, new or loaded.
        name
            The stripped name.
        sql
            The SQL.
        visibility
            The visibility; `private_owner_id` follows it.
        event
            `SAVED_QUERY_CREATED` or `SAVED_QUERY_UPDATED`.

        Returns
        -------
        SavedQueryView
            The saved query, as its owner sees it.

        Raises
        ------
        AlreadyExistsError
            If a concurrent request gave another of the caller's saved queries there the same
            name first.
        IntegrityError
            If the write breaks another constraint, which no checked request does.
        """
        keeps_name = None if event is AuditEventType.SAVED_QUERY_CREATED else row.id
        row.name = name
        row.name_key = name.casefold()
        row.sql_text = sql
        row.visibility = visibility.value
        row.private_owner_id = p.id if visibility is SavedQueryVisibility.PRIVATE else None
        try:
            self._session.flush()
        except IntegrityError:
            # A failed flush leaves the session unusable until it is rolled back, and the lookup
            # below must read the row the concurrent request committed.
            self._session.rollback()
            self._refuse_duplicate(p, env, name, keeps_name)
            raise
        self._record(p, env, row, p.name, event)
        # The owner's own view: their SQL and, having just been authorized, both actions.
        view = _Reader(
            p, admin=False, queryable=frozenset({env.id}), reads_text=lambda: False
        ).view(_Fields.of(row), env.name, p.name, row.sql_text)
        self._session.commit()
        return view

    def _record(
        self,
        p: PrincipalRef,
        env: Environment,
        row: SavedQuery,
        owner: str | None,
        event: AuditEventType,
    ) -> None:
        """Add a saved query's audit event to the change's transaction, without its SQL.

        Parameters
        ----------
        p
            The caller.
        env
            The environment, the event's securable.
        row
            The saved query.
        owner
            Its owner's name, or `None` once deleted.
        event
            The event type.
        """
        AuditService(self._session).record(
            p.id,
            event,
            securable=Securable.environment_scope(env.name),
            detail={
                "id": str(row.id),
                "name": row.name,
                "visibility": row.visibility,
                "owner": owner,
            },
        )
