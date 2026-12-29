"""A table write sent in parts and committed once (#22).

One request may carry at most `LAKANA_APPEND__MAX_BYTES`. A writer with more rows than that
begins an upload, sends the rows as numbered parts (each one body), and commits: the commit
streams the parts, one at a time, through `CatalogService.write_or_create`, so the table gets one
snapshot through the same guards, schema rules, lineage and audit as a single replace or append.
Nothing is visible before the commit, and an upload that is never committed changes nothing.

The parts are stored as they arrive, as Arrow IPC files under
``_artifacts/table-uploads/<upload id>/part-<n:06d>.arrow`` in the environment's storage: the
table's own location cannot hold them, since a first run has no table yet. The commit deletes
them; `sweep_table_uploads` deletes every upload past its `expires_at`, with whatever parts it
still has.

Who may use an upload: only the principal that began it, and for a task's bound token only the
same attempt (task run and claim); anyone else gets the answer for an unknown id. The protected
write guard is asked again at every part and at the commit, so an attempt that was superseded
(its task reclaimed) can neither add to nor commit its upload, and a new claim's `begin` deletes
the earlier claims' open uploads of the same task run.
"""

from __future__ import annotations

import contextlib
import dataclasses
import logging
import math
import threading
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from types import TracebackType

import pyarrow as pa
import pyarrow.ipc
from sqlalchemy import delete, or_, select, update
from sqlalchemy.orm import Session

from lakana_core.auth import AuthorizationService, PrincipalRef
from lakana_core.catalog.append import strip_field_metadata
from lakana_core.catalog.schema_compat import (
    ColumnType,
    RenamedColumn,
    RetypedColumn,
    SchemaDiff,
)
from lakana_core.catalog.service import CatalogService, holding_commits
from lakana_core.catalog.writes import (
    ExpectedSnapshot,
    SourceVersions,
    WriteResult,
    check_sources,
    parse_expected_snapshot,
)
from lakana_core.db import db_now, rowcount
from lakana_core.errors import (
    ConflictError,
    LakanaError,
    LimitReachedError,
    NotFoundError,
    PermissionDenied,
    ValidationError,
    WriteOutcomeUnknownError,
)
from lakana_core.identifiers import TableRef
from lakana_core.models import Environment, TableUpload, WriteMode
from lakana_core.runs.lockdown import (
    SUPERSEDED_MESSAGE,
    ProtectedWriteGuard,
    WriteOperation,
    table_target,
)
from lakana_core.storage.resolver import StorageResolver

logger = logging.getLogger(__name__)

UPLOAD_PREFIX = "_artifacts/table-uploads"
"""Where every environment keeps the parts of its open uploads."""

MAX_UPLOAD_PARTS = 100_000
"""Most parts one upload may have."""

MAX_OPEN_TABLE_UPLOADS = 16
"""Most uncommitted, unexpired uploads one principal may hold at once."""

UPLOAD_WRITES = ("replace", "append")
"""The write modes an upload can stage; a merge or a history write needs every row at once."""

COMMIT_HOLD = timedelta(days=1)
"""How long an upload whose commit has started is kept at least: a long commit keeps its parts."""

COMMIT_BEAT_SECONDS = 10.0
"""How often the server that runs a commit looks for a doubt of it, and answers it."""

COMMIT_PATIENCE = timedelta(minutes=2)
"""How long a commit has to answer a doubt before its outcome counts as unknown: a dozen beats, for
a server that is overloaded and a database that is away for a moment."""

UPLOAD_NOT_FOUND = "Upload {upload_id} does not exist or has expired; begin a new one."
UPLOAD_PART_ORDER = (
    "Upload {upload_id} expects part {expected} next, not part {number}; send the parts in order "
    "from 0."
)
UPLOAD_SCHEMA_CHANGED = (
    "Part {number} of upload {upload_id} has other columns than part 0: {difference}. "
    "Every part must have the same columns, in the same order, with the same types."
)
UPLOAD_TOO_MANY_ROWS = (
    "Upload {upload_id} would hold {rows} rows, over the most one write may hold "
    "({limit}, LAKANA_QUERY_LIMITS__MAX_WRITE_ROWS)."
)
UPLOAD_TOO_MANY_PARTS = (
    "Upload {upload_id} has 100000 parts, the most one upload may have; send larger parts."
)
UPLOAD_EMPTY = (
    "Upload {upload_id} has no parts; send at least one part (it may have no rows) before "
    "committing."
)
UPLOADS_OPEN = (
    "You have 16 open uploads; commit or abort one, or wait until one expires ({ttl} s after its "
    "last part)."
)
UPLOAD_WRITE_MODE = (
    "An upload in parts writes with 'replace' or 'append', not {write!r}: a merge or a history "
    "write compares every row with the table at once. Send it in one request instead."
)
UPLOAD_COMMITTED = "Upload {upload_id} was committed already; there is nothing to abort."
UPLOAD_PARTS_CHANGED = (
    "Upload {upload_id} received a part while its commit began; send the commit again once "
    "every part is answered."
)
UPLOAD_COMMITTING = (
    "The commit of upload {upload_id} has started already and has no result yet; send the commit "
    "again once it has finished to get its result. If the server stopped since, the commit may "
    "have been cut off: look at {table}'s latest snapshot before you send the rows again."
)
UPLOAD_OUTCOME_UNKNOWN = (
    "The commit of upload {upload_id} was interrupted, and whether it wrote {table} is not known. "
    "Look at {table}'s latest snapshot before you send the rows again: if it holds them, the "
    "commit landed."
)
UPLOAD_CLOSED = (
    "Upload {upload_id} is being committed, or was committed; it takes no more parts. Begin a new "
    "upload for more rows."
)


class UploadCommitRunning(ConflictError):
    """A commit of the upload has no result yet (`UPLOAD_COMMITTING`); ask again later for it.

    It still runs, however long that takes, or its server process was killed in the middle: then
    asking again `COMMIT_PATIENCE` later is answered `UploadOutcomeUnknown` (`_SignOfLife`).

    Its own code, so a client that sent a commit again after a lost answer can tell it from
    `UploadOutcomeUnknown` by the error's code and wait.
    """

    code = "upload_commit_running"


class UploadOutcomeUnknown(ConflictError):
    """A commit of the upload was interrupted and may have landed (`UPLOAD_OUTCOME_UNKNOWN`).

    The upload stays marked until it expires. Nothing lands after this answer, so the table shows
    whether the commit did. Asking again changes the answer only if it had, and the server that
    ran it was merely held up: then the result follows.
    """

    code = "upload_outcome_unknown"


def upload_prefix(upload_id: uuid.UUID) -> str:
    """Return where an upload's parts are stored.

    Parameters
    ----------
    upload_id
        The upload.

    Returns
    -------
    str
        The root-relative directory, without a trailing slash.
    """
    return f"{UPLOAD_PREFIX}/{upload_id}"


def upload_part_path(upload_id: uuid.UUID, number: int) -> str:
    """Return where one part of an upload is stored.

    Parameters
    ----------
    upload_id
        The upload.
    number
        The part's number, from 0.

    Returns
    -------
    str
        The root-relative path of the part's Arrow IPC file.
    """
    return f"{upload_prefix(upload_id)}/part-{number:06d}.arrow"


def _schema_difference(first: pa.Schema, other: pa.Schema) -> str:
    """Say how a part's columns differ from part 0's.

    Parameters
    ----------
    first
        Part 0's schema.
    other
        The later part's schema.

    Returns
    -------
    str
        The differences, column by column, joined by semicolons.
    """
    before = {field.name: field for field in first}
    after = {field.name: field for field in other}
    notes = [f"{name} is missing here" for name in before if name not in after]
    notes += [f"{name} is new here" for name in after if name not in before]
    for name, field in after.items():
        was = before.get(name)
        if was is None:
            continue
        if was.type != field.type:
            notes.append(f"{name} is {field.type} here, {was.type} in part 0")
        elif was.nullable != field.nullable:
            allowed = "allows" if field.nullable else "does not allow"
            notes.append(f"{name} {allowed} missing values here, unlike part 0")
    if not notes:
        notes.append("the columns are in another order")
    return "; ".join(notes)


def _schema_diff_from_json(stored: Mapping[str, list[dict[str, str]]]) -> SchemaDiff:
    """Rebuild a recorded schema diff (`SchemaDiff.to_json`'s shape).

    Parameters
    ----------
    stored
        The recorded diff.

    Returns
    -------
    SchemaDiff
        The diff.
    """
    return SchemaDiff(
        added=tuple(ColumnType(c["name"], c["type"]) for c in stored.get("added", [])),
        dropped=tuple(ColumnType(c["name"], c["type"]) for c in stored.get("dropped", [])),
        renamed=tuple(
            RenamedColumn(c["old"], c["new"], c["type"]) for c in stored.get("renamed", [])
        ),
        retyped=tuple(
            RetypedColumn(c["name"], c["old"], c["new"]) for c in stored.get("retyped", [])
        ),
    )


def _ipc_file(data: pa.Table) -> bytes:
    """Serialise a part as an Arrow IPC file.

    Parameters
    ----------
    data
        The part's rows.

    Returns
    -------
    bytes
        The file's bytes.
    """
    sink = pa.BufferOutputStream()
    with pyarrow.ipc.new_file(sink, data.schema) as writer:
        writer.write_table(data)
    return sink.getvalue().to_pybytes()


def _delete_parts(resolver: StorageResolver, environment: str, upload_id: uuid.UUID) -> None:
    """Delete every stored part of an upload.

    Parameters
    ----------
    resolver
        Reaches the environment's storage.
    environment
        The environment's name.
    upload_id
        The upload.
    """
    storage = resolver.for_environment(environment).storage
    # An object store may list the emptied directory itself (SeaweedFS does); only part files are
    # deleted, and one already gone is no error, so a sweep never sticks on what is left.
    for path in list(storage.list(f"{upload_prefix(upload_id)}/")):
        if path.rsplit("/", 1)[-1].startswith("part-"):
            with contextlib.suppress(NotFoundError):
                storage.delete(path)


class _SignOfLife:
    """Shows, while a commit runs, that the server process running it is alive.

    Whoever sends a running commit again leaves a doubt in the upload's row, with the database's
    time (`TableUploadService._doubt`). A thread of the process that runs the commit removes it;
    one that was killed cannot, and after `COMMIT_PATIENCE` the outcome is marked unknown. Only
    the database's clock is compared, and nobody has to write while nobody asks.

    A process that was only paused may go on after that. So the transaction that makes the
    write visible holds the row (`hold`), and is refused once the outcome is marked unknown:
    whoever was told so and looked at the table is not surprised by rows that land later.

    Parameters
    ----------
    session
        The session the commit runs in. The thread takes connections of its own.
    upload_id
        The upload.
    table
        Its table's dotted name.
    """

    def __init__(self, session: Session, upload_id: uuid.UUID, table: str) -> None:
        self._session = session
        self._engine = session.get_bind().engine
        self._upload_id = upload_id
        self._table = table
        self._ended = threading.Event()
        self.refused = False
        """Whether `hold` refused the write, so nothing landed."""

    def __enter__(self) -> None:
        threading.Thread(target=self._beat, name="lakana-upload-commit", daemon=True).start()

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._ended.set()

    def _beat(self) -> None:
        """Answer doubts until the commit has ended."""
        while not self._ended.wait(COMMIT_BEAT_SECONDS):
            try:
                self.renew()
            except Exception as exc:  # the database may be away; the next beat tries again
                logger.warning(
                    "Could not show that the commit of table upload %s still runs (%s); trying "
                    "again.",
                    self._upload_id,
                    type(exc).__name__,
                )

    def renew(self) -> bool:
        """Remove a doubt of the commit, if there is one, and keep its row from expiring.

        The row and the parts are deleted once `expires_at` has passed, and `hold` refuses a
        commit without its row: one that takes longer than `COMMIT_HOLD` is given that time again
        when half of it is left.

        Returns
        -------
        bool
            Whether there was a doubt.
        """
        running = (
            TableUpload.id == self._upload_id,
            TableUpload.committed_at.is_not(None),
            TableUpload.committed_rows.is_(None),
            TableUpload.commit_unknown.is_(False),
        )
        with Session(self._engine) as session:
            # Read first: on SQLite even an update of no row waits for the one writer.
            found = session.execute(
                select(TableUpload.commit_doubted_at, TableUpload.expires_at).where(*running)
            ).one_or_none()
            if found is None:
                return False
            now = db_now(session)
            session.rollback()
            expiring = found.expires_at - now < COMMIT_HOLD / 2
            if found.commit_doubted_at is None and not expiring:
                return False
            values: dict[str, datetime | None] = {"commit_doubted_at": None}
            if expiring:
                values["expires_at"] = now + COMMIT_HOLD
            session.execute(update(TableUpload).where(*running).values(**values))
            session.commit()
        return found.commit_doubted_at is not None

    def hold(self) -> None:
        """Refuse the write once its outcome was marked unknown; otherwise prevent the mark.

        Called in the transaction that makes the write visible, last before it commits. The
        update locks the row until then and removes a doubt, so a request that is about to mark
        the outcome waits, and then finds nothing to mark.

        A row that is gone refuses it too. While a commit runs, `renew` keeps its row, so it
        disappears only with an outcome that was given up, or with the environment, the table or
        the principal the write is for.

        Raises
        ------
        UploadOutcomeUnknown
            If the outcome was marked unknown or the upload no longer exists; the caller's
            uncommitted work is rolled back.
        """
        held = self._session.execute(
            update(TableUpload)
            .where(TableUpload.id == self._upload_id, TableUpload.commit_unknown.is_(False))
            .values(commit_doubted_at=None)
            .execution_options(synchronize_session=False)
        )
        if rowcount(held) == 1:
            return
        self.refused = True
        self._session.rollback()
        raise UploadOutcomeUnknown(
            UPLOAD_OUTCOME_UNKNOWN.format(upload_id=self._upload_id, table=self._table)
        )


class TableUploadService:
    """Begin, add parts to, commit and abort a staged table write.

    Parameters
    ----------
    session
        Database session; each call commits its own transaction.
    catalog
        The catalog service of the same session, which runs the pre-checks and the write.
    storage
        Reaches each environment's storage, where the parts live.
    authz
        Authorization, for the protected write guard.
    ttl_seconds
        `LAKANA_TABLES__UPLOAD_TTL_SECONDS`: how long an upload stays open after its last part.
    max_rows
        `LAKANA_QUERY_LIMITS__MAX_WRITE_ROWS`: the most rows one upload may hold.
    clock
        The time a commit finishes, from which its result can be repeated for `ttl_seconds`.
    """

    def __init__(
        self,
        session: Session,
        catalog: CatalogService,
        storage: StorageResolver,
        authz: AuthorizationService,
        *,
        ttl_seconds: int,
        max_rows: int,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._session = session
        self._catalog = catalog
        self._storage = storage
        self._guard = ProtectedWriteGuard(session, authz)
        self._ttl = timedelta(seconds=ttl_seconds)
        self._ttl_seconds = ttl_seconds
        self._clock = clock
        self._max_rows = max_rows

    def _precheck(
        self, p: PrincipalRef, ref: TableRef, write: str, expected: ExpectedSnapshot | None
    ) -> None:
        """Run what a single-request write runs before it reads its body.

        An append that creates its table (``none``) is checked as the replace that creates it.

        Parameters
        ----------
        p
            The caller, with any break-glass reason.
        ref
            The table.
        write
            ``replace`` or ``append``.
        expected
            The precondition.

        Raises
        ------
        PermissionDenied
            With `SUPERSEDED_MESSAGE` for a bound task scope without a task attempt; or what the
            catalog's pre-check or the guard raise, as the write itself would.
        """
        if p.task_scope is not None and p.task_scope.bound is not None and p.run_context is None:
            # Authentication never produces one; this keeps a caller that does from skipping
            # the guard, which only checks a run context it is given.
            raise PermissionDenied(SUPERSEDED_MESSAGE)
        if write == "append" and expected != "none":
            self._catalog.check_can_append(p, ref, expected_snapshot_id=expected)
        else:
            self._catalog.check_can_replace(p, ref, expected_snapshot_id=expected)
        self._guard.check(
            p, ref.environment, WriteOperation.WRITE, table_target(ref), record_break_glass=False
        )

    def begin(
        self,
        p: PrincipalRef,
        environment: str,
        table: str,
        *,
        write: str,
        expected_snapshot_id: str | None,
        evolve_schema: bool,
        sources: Sequence[str],
        source_versions: SourceVersions | None,
        now: datetime,
    ) -> TableUpload:
        """Begin an upload, after every check the write itself would run first.

        Deletes the principal's expired uploads and, for a task attempt, the open uploads of
        the same task run under an earlier claim (that attempt can never commit them), then
        refuses while `MAX_OPEN_TABLE_UPLOADS` of the principal's uploads are still open.

        Parameters
        ----------
        p
            The caller, with any break-glass reason; recorded for the commit.
        environment
            The environment.
        table
            The table's dotted name.
        write
            ``replace`` or ``append``.
        expected_snapshot_id
            The table's snapshot as the caller read it, ``none`` (also creates a missing table),
            or `None`.
        evolve_schema
            Let the table adopt the parts' schema.
        sources
            Dotted names of the tables the rows came from.
        source_versions
            The version (or versions) of each source that is an artifact.
        now
            The time.

        Returns
        -------
        TableUpload
            The new upload.

        Raises
        ------
        ValidationError
            For a write mode other than ``replace`` or ``append``, a malformed name, precondition
            or source, or what the write's own pre-check refuses.
        PermissionDenied
            If the caller may not write (or create) the table or read a source, or the guard
            refuses the write.
        NotFoundError
            If the table (without ``none``) or a source does not exist.
        ConflictError
            If the precondition no longer holds.
        LimitReachedError
            If the principal has too many open uploads.
        """
        if write not in UPLOAD_WRITES:
            raise ValidationError(UPLOAD_WRITE_MODE.format(write=write))
        ref = TableRef.from_dotted(environment, table)
        expected = parse_expected_snapshot(expected_snapshot_id)
        check_sources(sources)
        try:
            self._precheck(p, ref, write, expected)
            self._catalog.resolve_lineage_sources(p, environment, sources, versions=source_versions)
            environment_id = self._session.execute(
                select(Environment.id).where(Environment.name == environment)
            ).scalar_one()
            self._make_room(p, now)
            context = p.run_context
            upload = TableUpload(
                id=uuid.uuid4(),
                table_id=None,
                environment_id=environment_id,
                table_name=ref.dotted(),
                principal_id=p.id,
                write=write,
                expected_snapshot_id=None if expected is None else str(expected),
                evolve_schema=evolve_schema,
                sources_json={
                    "sources": list(sources),
                    "source_versions": dict(source_versions or {}),
                },
                break_glass_reason=p.break_glass_reason,
                task_run_id=None if context is None else context.task_run_id,
                claim=None if context is None else context.claim,
                parts=0,
                rows=0,
                last_part_rows=0,
                commit_unknown=False,
                created_at=now,
                expires_at=now + self._ttl,
            )
            self._session.add(upload)
            self._session.commit()
        except BaseException:
            self._session.rollback()
            raise
        return upload

    def _make_room(self, p: PrincipalRef, now: datetime) -> None:
        """Delete what can never be used again, then bound the principal's open uploads.

        Parameters
        ----------
        p
            The caller.
        now
            The time.

        Raises
        ------
        LimitReachedError
            If the principal holds `MAX_OPEN_TABLE_UPLOADS` open uploads.
        """
        mine = TableUpload.principal_id == p.id
        stale = [TableUpload.expires_at <= now]
        context = p.run_context
        if context is not None and context.claim is not None:
            stale.append(
                (TableUpload.task_run_id == context.task_run_id)
                & (TableUpload.claim < context.claim)
                & TableUpload.committed_at.is_(None)
            )
        gone = self._session.execute(
            select(TableUpload.id, Environment.name)
            .join(Environment, Environment.id == TableUpload.environment_id)
            .where(mine, or_(*stale))
        ).all()
        for upload_id, environment in gone:
            self._drop(upload_id, environment)
        expiries = (
            self._session.execute(
                select(TableUpload.expires_at)
                .where(mine, TableUpload.committed_at.is_(None), TableUpload.expires_at > now)
                .order_by(TableUpload.expires_at)
            )
            .scalars()
            .all()
        )
        if len(expiries) >= MAX_OPEN_TABLE_UPLOADS:
            raise LimitReachedError(
                UPLOADS_OPEN.format(ttl=self._ttl_seconds),
                code="table_uploads_open",
                retry_after=math.ceil((expiries[0] - now).total_seconds()),
            )

    def _drop(self, upload_id: uuid.UUID, environment: str) -> None:
        """Delete an upload's parts, then its row, in the caller's transaction.

        A part that cannot be deleted leaves the row for the sweep, expired, so it is never
        used again and the sweep tries the files again.

        Parameters
        ----------
        upload_id
            The upload.
        environment
            Its environment's name.
        """
        try:
            _delete_parts(self._storage, environment, upload_id)
        except LakanaError as exc:
            logger.warning(
                "Could not delete the parts of table upload %s (%s); the sweep will try again.",
                upload_id,
                type(exc).__name__,
            )
            self._session.execute(
                update(TableUpload)
                .where(TableUpload.id == upload_id)
                .values(expires_at=TableUpload.created_at)
            )
            return
        self._session.execute(delete(TableUpload).where(TableUpload.id == upload_id))

    def _open(
        self,
        p: PrincipalRef,
        environment: str,
        table: str,
        upload_id: uuid.UUID,
        now: datetime,
        *,
        committed: bool = False,
    ) -> TableUpload:
        """Find an upload the caller may use.

        Parameters
        ----------
        p
            The caller.
        environment
            The environment the request names.
        table
            The table's dotted name, as the request names it.
        upload_id
            The upload the request names.
        now
            The time an expiry is compared with.
        committed
            Accept an upload whose commit has started or finished (a repeated commit, an abort);
            adding a part wants one that is still open.

        Returns
        -------
        TableUpload
            The row, read fresh.

        Raises
        ------
        NotFoundError
            With one text for every reason: no such upload, another environment's or table's,
            another principal's, another task attempt's, or an expired one.
        ConflictError
            `UPLOAD_CLOSED`, for an upload whose commit has started when `committed` is false: the
            caller has passed every identity check, so this tells it nothing new.
        """
        found = self._session.execute(
            select(TableUpload, Environment.name)
            .join(Environment, Environment.id == TableUpload.environment_id)
            .where(TableUpload.id == upload_id)
            .execution_options(populate_existing=True)
        ).one_or_none()
        context = p.run_context
        attempt = (None, None) if context is None else (context.task_run_id, context.claim)
        if (
            found is None
            or found[1] != environment
            or found[0].table_name != TableRef.from_dotted(environment, table).dotted()
            or found[0].principal_id != p.id
            or found[0].expires_at <= now
            or (found[0].task_run_id, found[0].claim) != attempt
        ):
            self._session.rollback()
            raise NotFoundError(UPLOAD_NOT_FOUND.format(upload_id=upload_id))
        if found[0].committed_at is not None and not committed:
            self._session.rollback()
            raise ConflictError(UPLOAD_CLOSED.format(upload_id=upload_id))
        return found[0]

    def _with_reason(self, p: PrincipalRef, upload: TableUpload) -> PrincipalRef:
        """Give the caller the break-glass reason its upload was begun with.

        Parameters
        ----------
        p
            The caller.
        upload
            The upload.

        Returns
        -------
        PrincipalRef
            `p`, carrying the recorded reason (or none).
        """
        return dataclasses.replace(p, break_glass_reason=upload.break_glass_reason)

    def check_part(
        self,
        p: PrincipalRef,
        environment: str,
        table: str,
        upload_id: uuid.UUID,
        number: int,
        *,
        now: datetime,
    ) -> None:
        """Refuse a part before its body is read: an upload the caller may not use, or out of order.

        A repeat of the last part passes; `add_part` answers it.

        Parameters
        ----------
        p
            The caller.
        environment
            The environment the request names.
        table
            The table's dotted name, as the request names it.
        upload_id
            The upload.
        number
            The part's number.
        now
            The time.

        Raises
        ------
        NotFoundError
            `UPLOAD_NOT_FOUND`.
        ConflictError
            `UPLOAD_PART_ORDER`, or `UPLOAD_CLOSED` once the commit has started.
        """
        upload = self._open(p, environment, table, upload_id, now)
        expected = upload.parts
        self._session.rollback()
        if number not in (expected, expected - 1):
            raise ConflictError(
                UPLOAD_PART_ORDER.format(upload_id=upload_id, expected=expected, number=number)
            )

    def add_part(
        self,
        p: PrincipalRef,
        environment: str,
        table: str,
        upload_id: uuid.UUID,
        number: int,
        data: pa.Table,
        *,
        now: datetime,
    ) -> TableUpload:
        """Store the next part of an upload.

        Parts come in order from 0. A repeat of the last part with the same number of rows (an
        answer that was lost) is answered as done and stores nothing. The first part fixes the
        columns; every later part must have exactly the same. Each part moves the upload's
        expiry to `ttl_seconds` from now.

        Two different parts sent at once under the same number are a broken client: one of them
        is refused, and the part stored may be either.

        Parameters
        ----------
        p
            The caller, who must have begun the upload (the same attempt, for a task).
        environment
            The environment the request names.
        table
            The table's dotted name, as the request names it.
        upload_id
            The upload.
        number
            The part's number.
        data
            The part's rows, as decoded from the request.
        now
            The time.

        Returns
        -------
        TableUpload
            The upload, with the part counted.

        Raises
        ------
        NotFoundError
            `UPLOAD_NOT_FOUND`, for every upload the caller may not use.
        ConflictError
            `UPLOAD_PART_ORDER` for a part out of order, `UPLOAD_CLOSED` once the commit has
            started.
        ValidationError
            `UPLOAD_SCHEMA_CHANGED`, `UPLOAD_TOO_MANY_ROWS` or `UPLOAD_TOO_MANY_PARTS`.
        PermissionDenied
            If the guard refuses the write now (a superseded attempt, a lost break glass).
        """
        upload = self._open(p, environment, table, upload_id, now)
        if number == upload.parts - 1 and data.num_rows == upload.last_part_rows:
            self._session.rollback()
            return upload
        if number != upload.parts:
            self._session.rollback()
            raise ConflictError(
                UPLOAD_PART_ORDER.format(upload_id=upload_id, expected=upload.parts, number=number)
            )
        if upload.parts >= MAX_UPLOAD_PARTS:
            self._session.rollback()
            raise ValidationError(UPLOAD_TOO_MANY_PARTS.format(upload_id=upload_id))
        data = strip_field_metadata(data)
        schema_ipc = upload.schema_ipc
        if schema_ipc is None:
            schema_ipc = data.schema.serialize().to_pybytes()
        else:
            first = pyarrow.ipc.read_schema(pa.py_buffer(schema_ipc))
            if not data.schema.equals(first):
                self._session.rollback()
                raise ValidationError(
                    UPLOAD_SCHEMA_CHANGED.format(
                        number=number,
                        upload_id=upload_id,
                        difference=_schema_difference(first, data.schema),
                    )
                )
        rows = upload.rows + data.num_rows
        if rows > self._max_rows:
            self._session.rollback()
            raise ValidationError(
                UPLOAD_TOO_MANY_ROWS.format(upload_id=upload_id, rows=rows, limit=self._max_rows)
            )
        ref = TableRef.from_dotted(environment, upload.table_name)
        self._guard.check(
            self._with_reason(p, upload),
            environment,
            WriteOperation.WRITE,
            table_target(ref),
            record_break_glass=False,
        )
        self._session.rollback()
        storage = self._storage.for_environment(environment).storage
        storage.write(upload_part_path(upload_id, number), _ipc_file(data))
        moved = self._session.execute(
            update(TableUpload)
            .where(
                TableUpload.id == upload_id,
                TableUpload.parts == number,
                TableUpload.committed_at.is_(None),
            )
            .values(
                parts=number + 1,
                rows=rows,
                last_part_rows=data.num_rows,
                schema_ipc=schema_ipc,
                expires_at=now + self._ttl,
            )
        )
        self._session.commit()
        if rowcount(moved) != 1:
            if self._session.get(TableUpload, upload_id, populate_existing=True) is None:
                # Deleted while the part was written (an abort, a new claim, the sweep): no row
                # names the file any more, so no sweep would find it.
                with contextlib.suppress(LakanaError):
                    storage.delete(upload_part_path(upload_id, number))
                self._session.rollback()
                raise NotFoundError(UPLOAD_NOT_FOUND.format(upload_id=upload_id))
            self._session.rollback()
            return self.add_part(p, environment, table, upload_id, number, data, now=now)
        return self._open(p, environment, table, upload_id, now)

    def commit(
        self, p: PrincipalRef, environment: str, table: str, upload_id: uuid.UUID, *, now: datetime
    ) -> WriteResult:
        """Write every part of an upload to its table as one snapshot.

        The parts are read one at a time and streamed into the write, which runs the write's
        own checks again (authorization, the guard, the precondition as a pin, the schema
        rules) and records the audit event and lineage with the snapshot. The upload is marked
        as committing first, in its own transaction and only while it still has the parts read
        here, so a second commit request never writes the rows twice and a part that lands
        meanwhile is refused (`UPLOAD_PARTS_CHANGED`), never dropped. A commit that failed with an
        ordinary error (which `write_batches` lets out only once nothing landed) clears the mark
        and can be sent again. One whose outcome is not known (`WriteOutcomeUnknownError`) keeps
        it and records `commit_unknown`, so a repeat is answered `UploadOutcomeUnknown`, which
        names the table to look at; a cancellation or an exit keeps it too. While the mark is
        there without either, a repeat is answered `UploadCommitRunning`, and
        `UploadOutcomeUnknown` once the commit's server shows no sign of life (`_SignOfLife`);
        a commit that goes on after that is refused before it lands. Once committed,
        the result is recorded, the parts are deleted, and a repeated commit returns the same
        result for `ttl_seconds` after the commit finished.

        Parameters
        ----------
        p
            The caller, who must have begun the upload (the same attempt, for a task).
        environment
            The environment the request names.
        table
            The table's dotted name, as the request names it.
        upload_id
            The upload.
        now
            The time.

        Returns
        -------
        WriteResult
            What the commit wrote; for a repeat, what the first commit wrote.

        Raises
        ------
        NotFoundError
            `UPLOAD_NOT_FOUND`, or what the write raises (a source or the table gone).
        ValidationError
            `UPLOAD_EMPTY`, or what the write refuses (the schema, the row limit).
        ConflictError
            `UploadCommitRunning` while another commit of it runs, `UploadOutcomeUnknown` after
            one whose outcome is not known, `UPLOAD_PARTS_CHANGED`, or the write's conflict.
        WriteOutcomeUnknownError
            When the write's outcome is not known; the upload stays marked, and a repeat gets
            `UploadOutcomeUnknown`.
        LakanaError
            Whatever else the write raises.
        PermissionDenied
            If the write is refused (grants, the guard, a superseded attempt).
        """
        upload = self._open(p, environment, table, upload_id, now, committed=True)
        if upload.committed_at is not None:
            if upload.committed_rows is None or upload.table_id is None:
                unknown = upload.commit_unknown or self._doubt(upload)
                raise self._marked(upload_id, upload.table_name, unknown)
            self._session.rollback()
            return WriteResult(
                table_id=upload.table_id,
                rows=upload.committed_rows,
                files=upload.committed_files or 0,
                snapshot_id=upload.committed_snapshot_id,
                schema_diff=_schema_diff_from_json(upload.committed_schema_diff or {}),
            )
        if upload.parts == 0 or upload.schema_ipc is None:
            self._session.rollback()
            raise ValidationError(UPLOAD_EMPTY.format(upload_id=upload_id))
        writer = self._with_reason(p, upload)
        ref = TableRef.from_dotted(environment, upload.table_name)
        expected = parse_expected_snapshot(upload.expected_snapshot_id)
        parts, schema = upload.parts, pyarrow.ipc.read_schema(pa.py_buffer(upload.schema_ipc))
        try:
            self._precheck(writer, ref, upload.write, expected)
            lineage = self._catalog.resolve_lineage_sources(
                writer,
                environment,
                upload.sources_json.get("sources", []),
                versions=upload.sources_json.get("source_versions") or None,
            )
        except BaseException:
            self._session.rollback()
            raise
        mode = WriteMode.REPLACE if upload.write == "replace" else WriteMode.APPEND
        evolve = upload.evolve_schema
        started = self._session.execute(
            update(TableUpload)
            .where(
                TableUpload.id == upload_id,
                TableUpload.committed_at.is_(None),
                TableUpload.parts == parts,
            )
            .values(
                committed_at=now,
                commit_doubted_at=None,
                expires_at=now + max(self._ttl, COMMIT_HOLD),
            )
        )
        self._session.commit()
        if rowcount(started) != 1:
            current = self._session.get(TableUpload, upload_id, populate_existing=True)
            self._session.rollback()
            if current is None or current.committed_at is not None:
                unknown = current is not None and current.commit_unknown
                raise self._marked(upload_id, ref.dotted(), unknown)
            raise ConflictError(UPLOAD_PARTS_CHANGED.format(upload_id=upload_id))
        sign = _SignOfLife(self._session, upload_id, ref.dotted())
        try:
            with sign, holding_commits(self._catalog, sign.hold):
                result = self._catalog.write_or_create(
                    writer,
                    ref,
                    mode=mode,
                    schema=schema,
                    batches=self._stored_batches(environment, upload_id, parts),
                    evolve_schema=evolve,
                    sources=lineage,
                    expected_snapshot_id=expected,
                    max_rows=self._max_rows,
                )
        except WriteOutcomeUnknownError:
            # Whether the write landed is not known: the mark stays, so a repeat is answered
            # `UPLOAD_OUTCOME_UNKNOWN` (look at the table) and never writes the rows again.
            self._mark_unknown(upload_id)
            raise
        except Exception:
            # `write_batches` lets any other error out only once it knows nothing landed
            # (`_settle_failed_write`): the commit can be sent again, unless somebody was told
            # meanwhile that its outcome is not known.
            self._session.rollback()
            if sign.refused:
                raise self._marked(upload_id, ref.dotted(), unknown=True) from None
            self._session.execute(
                update(TableUpload)
                .where(TableUpload.id == upload_id, TableUpload.commit_unknown.is_(False))
                .values(committed_at=None, expires_at=now + self._ttl)
            )
            self._session.commit()
            raise
        except BaseException:
            # A cancellation or an exit in the middle of the write: the mark stays, and it is
            # told apart from a running commit where that can still be recorded.
            self._mark_unknown(upload_id)
            raise
        self._session.execute(
            update(TableUpload)
            .where(TableUpload.id == upload_id)
            .values(
                table_id=result.table_id,
                committed_snapshot_id=result.snapshot_id,
                committed_rows=result.rows,
                committed_files=result.files,
                committed_schema_diff=result.schema_diff.to_json(),
                expires_at=max(now, self._clock()) + self._ttl,
            )
        )
        self._session.commit()
        try:
            _delete_parts(self._storage, environment, upload_id)
        except LakanaError as exc:
            logger.warning(
                "Could not delete the parts of committed table upload %s (%s); the sweep will.",
                upload_id,
                type(exc).__name__,
            )
        return result

    def _mark_unknown(self, upload_id: uuid.UUID) -> None:
        """Record that a commit's outcome is not known, where that can still be recorded.

        Called while an error is on its way to the caller. The database may be what failed, so
        an error of this write is logged and never replaces the one the caller is owed; the
        upload then keeps its mark, and a repeat finds out that nobody runs the commit.

        Parameters
        ----------
        upload_id
            The upload.
        """
        try:
            self._session.rollback()
            self._session.execute(
                update(TableUpload).where(TableUpload.id == upload_id).values(commit_unknown=True)
            )
            self._session.commit()
        except Exception as exc:
            logger.warning(
                "Could not record that the outcome of table upload %s is not known (%s); sending "
                "its commit again answers that it is still running, and so for some minutes more.",
                upload_id,
                type(exc).__name__,
            )
            with contextlib.suppress(Exception):
                self._session.rollback()

    def _doubt(self, upload: TableUpload) -> bool:
        """Doubt that a commit without a result still runs, and decide a doubt that went unanswered.

        Both writes hold only while the row says what was read here: a commit that answered,
        landed or failed meanwhile is not marked.

        Parameters
        ----------
        upload
            The upload, just read; the transaction ends here.

        Returns
        -------
        bool
            Whether the outcome is marked unknown now.
        """
        doubted, now = upload.commit_doubted_at, db_now(self._session)
        if doubted is not None and now - doubted < COMMIT_PATIENCE:
            self._session.rollback()
            return False
        unchanged = (
            TableUpload.id == upload.id,
            TableUpload.committed_at == upload.committed_at,
            TableUpload.committed_rows.is_(None),
            TableUpload.commit_doubted_at.is_not_distinct_from(doubted),
        )
        values = {"commit_doubted_at": now} if doubted is None else {"commit_unknown": True}
        marked = self._session.execute(
            update(TableUpload)
            .where(*unchanged)
            .values(**values)
            .execution_options(synchronize_session=False)
        )
        self._session.commit()
        return doubted is not None and rowcount(marked) == 1

    @staticmethod
    def _marked(upload_id: uuid.UUID, table: str, unknown: bool) -> ConflictError:
        """Build the answer for an upload whose commit has started and has no result.

        Parameters
        ----------
        upload_id
            The upload.
        table
            Its table's dotted name.
        unknown
            Whether the commit was interrupted, rather than still running.

        Returns
        -------
        ConflictError
            `UploadOutcomeUnknown` or `UploadCommitRunning`.
        """
        if unknown:
            return UploadOutcomeUnknown(
                UPLOAD_OUTCOME_UNKNOWN.format(upload_id=upload_id, table=table)
            )
        return UploadCommitRunning(UPLOAD_COMMITTING.format(upload_id=upload_id, table=table))

    def _stored_batches(
        self, environment: str, upload_id: uuid.UUID, parts: int
    ) -> Iterator[pa.RecordBatch]:
        """Read an upload's parts back, one part in memory at a time.

        Parameters
        ----------
        environment
            The environment's name.
        upload_id
            The upload.
        parts
            How many parts it has.

        Yields
        ------
        pa.RecordBatch
            The rows, in part order.
        """
        storage = self._storage.for_environment(environment).storage
        for number in range(parts):
            reader = pyarrow.ipc.open_file(
                pa.py_buffer(storage.read(upload_part_path(upload_id, number)))
            )
            for index in range(reader.num_record_batches):
                yield reader.get_batch(index)

    def abort(
        self, p: PrincipalRef, environment: str, table: str, upload_id: uuid.UUID, *, now: datetime
    ) -> None:
        """Withdraw an open upload: delete its parts and its row.

        Parameters
        ----------
        p
            The caller, who must have begun the upload (the same attempt, for a task).
        environment
            The environment the request names.
        table
            The table's dotted name, as the request names it.
        upload_id
            The upload.
        now
            The time.

        Raises
        ------
        NotFoundError
            `UPLOAD_NOT_FOUND`, for every upload the caller may not use.
        ConflictError
            `UPLOAD_COMMITTED` once its commit has started.
        """
        upload = self._open(p, environment, table, upload_id, now, committed=True)
        if upload.committed_at is not None:
            self._session.rollback()
            raise ConflictError(UPLOAD_COMMITTED.format(upload_id=upload_id))
        self._drop(upload_id, environment)
        self._session.commit()


def sweep_table_uploads(
    session: Session,
    storage: StorageResolver,
    *,
    now: datetime,
    limit: int = 100,
    should_stop: Callable[[], bool] = lambda: False,
) -> int:
    """Delete expired uploads, committed or not, with whatever parts they still have.

    An upload whose parts cannot be deleted (its storage unreachable) is left for the next
    sweep; the others go on.

    Parameters
    ----------
    session
        Database session; commits after each upload.
    storage
        Reaches each environment's storage.
    now
        The time an expiry is compared with.
    limit
        Most uploads to delete in one call, oldest expiry first.
    should_stop
        Asked before each upload; `True` ends the sweep there.

    Returns
    -------
    int
        How many uploads were deleted.
    """
    expired = session.execute(
        select(TableUpload.id, Environment.name)
        .join(Environment, Environment.id == TableUpload.environment_id)
        .where(TableUpload.expires_at <= now)
        .order_by(TableUpload.expires_at)
        .limit(limit)
    ).all()
    session.rollback()
    swept = 0
    for upload_id, environment in expired:
        if should_stop():
            break
        try:
            _delete_parts(storage, environment, upload_id)
        except LakanaError as exc:
            logger.warning(
                "Could not delete the parts of expired table upload %s (%s); trying again at the "
                "next sweep.",
                upload_id,
                type(exc).__name__,
            )
            continue
        session.execute(
            delete(TableUpload).where(TableUpload.id == upload_id, TableUpload.expires_at <= now)
        )
        session.commit()
        swept += 1
    return swept
