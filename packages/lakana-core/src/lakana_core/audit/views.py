"""The audit of a privileged view of other people's activity (`ACTIVITY_VIEWED`).

A manager's listing of other people's queries, the readers of a table, a read of the audit
log (`AuditService.query`) and an administrator's read of someone else's private saved query
(`SavedQueryService`) show what other principals did; a listing of `raw/` shows files other
systems and people put there. `record_view` writes one
`ACTIVITY_VIEWED` row for such a view, on a session of its own that commits before the caller
builds its answer, and at most one per viewer, view, scope and targeting key within
`LAKANA_AUDIT__VIEW_WINDOW_MINUTES`: the next page, another status filter and a screen that polls
write nothing more. The window is checked by a lookup in
`audit_events`, served by the index on `(event_type, principal_id, occurred_at)`, so it holds
across server processes and restarts. Two requests at the same moment may both write a row; the
window only ever saves rows, it never loses the first.

It fails closed: if the lookup or the write fails, `AuditUnavailableError` is raised and the
caller returns none of the activity.

A view that shows nobody else's activity, and names nobody else, writes nothing. The detail
holds the filters and counts, and the targeting key the viewer typed, never the names of the
people seen, row ids or SQL.

`record_source_view` writes `SOURCE_VIEWED` for a read of a project file ("Defined in",
`lakana_core.projects.definition`, and a project version), the same way: once per reader, table,
commit and path within the same window, failing closed. `record_view_sql_view` writes it for a
read of a view's stored SQL (`lakana table show`, #587), once per reader, view and text. All of
them share `_record_once`.
"""

from __future__ import annotations

import enum
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from lakana_core.audit.service import AuditService
from lakana_core.auth import PrincipalRef, Securable
from lakana_core.config import ViewAuditConfig
from lakana_core.errors import AuditUnavailableError
from lakana_core.models import AuditEvent, AuditEventType

logger = logging.getLogger(__name__)


class View(enum.StrEnum):
    """What a privileged view showed; `detail["view"]` of an `ACTIVITY_VIEWED` row."""

    QUERIES = "queries"
    TABLE_READERS = "table_readers"
    AUDIT_LOG = "audit_log"
    RAW_FILES = "raw_files"
    """A folder of `raw/`, browsed to register an external table (`CatalogService.list_raw`)."""
    SAVED_QUERIES = "saved_queries"


@dataclass(frozen=True)
class ViewDetail:
    """The filters and counts of one privileged view.

    Parameters
    ----------
    filters
        The filters of the read, without the targeting key and without the cursor. Values only
        the viewer chose (a status, a number of days), never a name of someone seen.
    rows_shown
        How many rows the answer holds.
    others_shown
        How many of them are another principal's activity (a deleted principal included).
    distinct_others
        How many different principals other than the viewer those rows belong to.
    """

    filters: Mapping[str, object]
    rows_shown: int
    others_shown: int
    distinct_others: int


def sessions_like(session: Session) -> Callable[[], Session]:
    """Make new sessions on the database of an existing one.

    Parameters
    ----------
    session
        A service's session; its bind is reused, never its transaction.

    Returns
    -------
    callable
        A function that opens a new session, so an audit row commits on its own. Nobody is
        attributed to it (`attribute_events`): an event written in it names its token itself.
    """
    bind = session.get_bind()
    return lambda: Session(bind)


def _record_once(
    session_factory: Callable[[], Session],
    principal: PrincipalRef,
    event_type: AuditEventType,
    scope: Securable,
    detail: Mapping[str, object],
    *,
    window_minutes: int,
    same: Callable[[object], bool],
    refused: str,
) -> bool:
    """Write an audit row of a read unless the same one exists within the window; fail closed.

    The lookup and the row use a session of their own, committed here, apart from the caller's
    transaction.

    Parameters
    ----------
    session_factory
        Opens the session the lookup and the row use (`sessions_like`).
    principal
        The reader.
    event_type
        The event written.
    scope
        The object read.
    detail
        The row's detail.
    window_minutes
        The window: a row of the same reader, event type and scope at most this old counts. The
        same person with another personal access token is another reader, so that what an agent
        read is recorded although the person read it just before.
    same
        Whether a stored row's detail is the same read.
    refused
        What a failure refuses, for the log line and the error (``a read of …``).

    Returns
    -------
    bool
        Whether a row was written.

    Raises
    ------
    AuditUnavailableError
        If the lookup or the write failed; the caller must not return what was read.
    """
    namespace = scope.namespace.joined() if scope.namespace is not None else None
    try:
        with session_factory() as session:
            since = datetime.now(UTC) - timedelta(minutes=window_minutes)
            details = session.scalars(
                select(AuditEvent.detail).where(
                    AuditEvent.event_type == event_type,
                    AuditEvent.principal_id == principal.id,
                    AuditEvent.token_key_id.is_not_distinct_from(principal.token_key_id),
                    AuditEvent.occurred_at >= since,
                    AuditEvent.securable_kind == scope.kind,
                    AuditEvent.securable_environment == scope.environment,
                    AuditEvent.securable_namespace == namespace,
                    AuditEvent.securable_table == scope.table,
                )
            ).all()
            if any(same(stored) for stored in details):
                return False
            AuditService(session).record(
                principal.id,
                event_type,
                securable=scope,
                detail=dict(detail),
                commit=True,
                token_key_id=principal.token_key_id,
            )
    except Exception as exc:
        cause = type(exc).__name__
        logger.warning(
            "%s was refused: its %s audit row could not be written (%s).",
            refused[:1].upper() + refused[1:],
            event_type.value,
            cause,
        )
        raise AuditUnavailableError(
            f"This read was refused because it could not be recorded in the audit log ({cause}): "
            f"{refused} is always recorded. Try again in a moment; if it "
            "keeps failing, ask the operator to check the server's database (the server log "
            "names the error)."
        ) from exc
    return True


def record_view(
    session_factory: Callable[[], Session],
    principal: PrincipalRef,
    view: View,
    scope: Securable,
    targeting_key: Mapping[str, str] | None,
    detail: ViewDetail,
    *,
    config: ViewAuditConfig,
) -> bool:
    """Record that `principal` viewed other people's activity, once per window.

    Nothing is written when `config.enabled` is false, or when the view shows no other
    principal's activity and names nobody (`targeting_key` is `None`). Otherwise the row is
    written unless the same viewer has one for the same view, scope and targeting key within
    `config.window_minutes`.

    Parameters
    ----------
    session_factory
        Opens the session the lookup and the row use; it is committed and closed here, apart
        from the caller's own transaction (`sessions_like`).
    principal
        The viewer.
    view
        What was viewed.
    scope
        The object viewed: the environment of a query list, the table of a readers list, the
        instance for the audit log.
    targeting_key
        The filter that names one other principal (``{"submitter": name}`` of the query list,
        ``{"principal_id": id}`` of the audit log), or `None` when there is none or it names
        the viewer. The caller passes `None` for a filter on the viewer. A listing of `raw/`
        passes the folder (``{"path": "raw/orders"}``): each folder read is recorded, once per
        window, whoever's files it holds.
    detail
        The filters and counts.
    config
        `LAKANA_AUDIT__VIEW*`.

    Returns
    -------
    bool
        Whether a row was written.

    Raises
    ------
    AuditUnavailableError
        If the lookup or the write failed; the caller must not return the activity.
    """
    if not config.enabled:
        return False
    key = dict(targeting_key) if targeting_key is not None else None
    if detail.others_shown == 0 and key is None:
        return False
    return _record_once(
        session_factory,
        principal,
        AuditEventType.ACTIVITY_VIEWED,
        scope,
        {
            "view": view.value,
            "filters": dict(detail.filters),
            "rows_shown": detail.rows_shown,
            "others_shown": detail.others_shown,
            "distinct_others": detail.distinct_others,
            "targeting_key": key,
        },
        window_minutes=config.window_minutes,
        same=lambda stored: (
            isinstance(stored, dict)
            and stored.get("view") == view.value
            and stored.get("targeting_key") == key
        ),
        refused="a read of other people's activity",
    )


def record_source_view(
    session_factory: Callable[[], Session],
    principal: PrincipalRef,
    scope: Securable,
    *,
    repository: str,
    path: str,
    commit: str,
    window_minutes: int,
) -> bool:
    """Record that `principal` read the file that defines a table, once per window.

    The row is `SOURCE_VIEWED`, written whatever `LAKANA_AUDIT__VIEWS_ENABLED` says: that switch
    governs `ACTIVITY_VIEWED` only. A row of the same reader, table, commit and path within the
    window counts as this one: a project version shows an asset's file and its checks' files under
    one table, and each is recorded.

    Parameters
    ----------
    session_factory
        Opens the session the lookup and the row use (`sessions_like`).
    principal
        The reader.
    scope
        The table the file defines.
    repository
        The repository's name.
    path
        The file's path in the repository.
    commit
        The deployed commit.
    window_minutes
        `LAKANA_AUDIT__VIEW_WINDOW_MINUTES`.

    Returns
    -------
    bool
        Whether a row was written.

    Raises
    ------
    AuditUnavailableError
        If the lookup or the write failed; the caller must not return the file.
    """
    return _record_once(
        session_factory,
        principal,
        AuditEventType.SOURCE_VIEWED,
        scope,
        {"repository": repository, "path": path, "commit": commit},
        window_minutes=window_minutes,
        same=lambda stored: (
            isinstance(stored, dict)
            and stored.get("commit") == commit
            and stored.get("path") == path
        ),
        refused="a read of a project file",
    )


def record_source_views(
    session_factory: Callable[[], Session],
    principal: PrincipalRef,
    files: Sequence[tuple[Securable, str]],
    *,
    repository: str,
    commit: str,
    window_minutes: int,
) -> int:
    """Record many file reads of one commit as `record_source_view` records each, at once.

    One lookup of the reader's recent `SOURCE_VIEWED` rows in the files' environments, one row
    per file not yet recorded within the window, one commit: the rows are written together or
    not at all.

    Parameters
    ----------
    session_factory
        Opens the session the lookup and the rows use (`sessions_like`).
    principal
        The reader.
    files
        The table each file defines (or checks) and the file's path.
    repository
        The repository's name.
    commit
        The deployed commit.
    window_minutes
        `LAKANA_AUDIT__VIEW_WINDOW_MINUTES`.

    Returns
    -------
    int
        How many rows were written.

    Raises
    ------
    AuditUnavailableError
        If the lookup or the write failed; the caller must not return any of the files.
    """
    if not files:
        return 0

    def key(scope: Securable, path: str) -> tuple[object, ...]:
        """Identify one read for the window.

        Parameters
        ----------
        scope
            The table.
        path
            The file's path.

        Returns
        -------
        tuple
            The scope's columns and the path.
        """
        namespace = scope.namespace.joined() if scope.namespace is not None else None
        return (scope.kind, scope.environment, namespace, scope.table, path)

    try:
        with session_factory() as session:
            since = datetime.now(UTC) - timedelta(minutes=window_minutes)
            environments = sorted({scope.environment for scope, _ in files if scope.environment})
            stored = session.execute(
                select(
                    AuditEvent.securable_kind,
                    AuditEvent.securable_environment,
                    AuditEvent.securable_namespace,
                    AuditEvent.securable_table,
                    AuditEvent.detail,
                ).where(
                    AuditEvent.event_type == AuditEventType.SOURCE_VIEWED,
                    AuditEvent.principal_id == principal.id,
                    AuditEvent.token_key_id.is_not_distinct_from(principal.token_key_id),
                    AuditEvent.occurred_at >= since,
                    AuditEvent.securable_environment.in_(environments),
                )
            ).all()
            seen: set[tuple[object, ...]] = {
                (kind, environment, namespace, table, detail.get("path"))
                for kind, environment, namespace, table, detail in stored
                if isinstance(detail, dict) and detail.get("commit") == commit
            }
            audit = AuditService(session)
            written = 0
            for scope, path in files:
                if key(scope, path) in seen:
                    continue
                seen.add(key(scope, path))
                audit.record(
                    principal.id,
                    AuditEventType.SOURCE_VIEWED,
                    securable=scope,
                    detail={"repository": repository, "path": path, "commit": commit},
                    token_key_id=principal.token_key_id,
                )
                written += 1
            session.commit()
    except Exception as exc:
        cause = type(exc).__name__
        logger.warning(
            "A read of a project file was refused: its %s audit row could not be written (%s).",
            AuditEventType.SOURCE_VIEWED.value,
            cause,
        )
        raise AuditUnavailableError(
            f"This read was refused because it could not be recorded in the audit log ({cause}): "
            "a read of a project file is always recorded. Try again in a moment; if it "
            "keeps failing, ask the operator to check the server's database (the server log "
            "names the error)."
        ) from exc
    return written


def record_view_sql_view(
    session_factory: Callable[[], Session],
    principal: PrincipalRef,
    scope: Securable,
    *,
    sql_sha256: str,
    window_minutes: int,
) -> bool:
    """Record that `principal` read a view's stored SQL, once per window.

    The row is `SOURCE_VIEWED` with the detail ``{"view_sql_sha256": ...}``, written whatever
    `LAKANA_AUDIT__VIEWS_ENABLED` says. A row of the same reader, view and text within the window
    counts as this one, so a view replaced with another text is recorded again.

    Parameters
    ----------
    session_factory
        Opens the session the lookup and the row use (`sessions_like`).
    principal
        The reader.
    scope
        The view.
    sql_sha256
        The SHA-256 of the SQL shown, in hex; never the SQL itself.
    window_minutes
        `LAKANA_AUDIT__VIEW_WINDOW_MINUTES`.

    Returns
    -------
    bool
        Whether a row was written.

    Raises
    ------
    AuditUnavailableError
        If the lookup or the write failed; the caller must not return the SQL.
    """
    return _record_once(
        session_factory,
        principal,
        AuditEventType.SOURCE_VIEWED,
        scope,
        {"view_sql_sha256": sql_sha256},
        window_minutes=window_minutes,
        same=lambda stored: (
            isinstance(stored, dict) and stored.get("view_sql_sha256") == sql_sha256
        ),
        refused="a read of a view's SQL",
    )
