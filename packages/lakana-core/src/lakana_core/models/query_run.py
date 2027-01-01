"""The query_run model."""

import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    Uuid,
    false,
)
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import Mapped, mapped_column

from lakana_core.models.base import Base, TimestampMixin, UTCDateTime


class QueryRunStatus(enum.StrEnum):
    """The lifecycle state of one submitted query.

    `CANCELLED`: ended by a cancel request, before or while it ran.
    """

    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class QueryErrorCause(enum.StrEnum):
    """Why a query run failed or was cancelled, in a form a program can branch on.

    Stored as the member's value in `QueryRun.error_cause` and returned by the REST API as
    ``error_cause``. A client must treat a value it does not know like `INTERNAL`, and a
    missing one (a run recorded before the field existed) as unknown.
    """

    NOT_FOUND = "not_found"
    PERMISSION_DENIED = "permission_denied"
    RESULT_TOO_LARGE = "result_too_large"
    OUT_OF_MEMORY = "out_of_memory"
    INVALID_QUERY = "invalid_query"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"
    INTERNAL = "internal"
    WORKER_LOST = "worker_lost"
    """The worker running the query was lost: it could not reach the database for a lease and
    stopped the query itself, or the scheduler ended the run."""


class QueryOrigin(enum.StrEnum):
    """Where a query run came from.

    Set by the code that creates the run, never from a request field, and stored as the
    member's lower-case value in `QueryRun.origin`. A client must treat a value it does not
    know as `WRITTEN`.

    `WRITTEN`: a read query a person or program submitted. `PREVIEW`: a table preview.
    `CHECK`: the rows of a check result, or the count query of a check. `WRITE`: a SQL write
    a person or program submitted. `MAINTENANCE`: a table's maintenance. `TASK`: a read or
    write of a pipeline task, whether its token submitted it or the worker made it.
    """

    WRITTEN = "written"
    PREVIEW = "preview"
    CHECK = "check"
    WRITE = "write"
    MAINTENANCE = "maintenance"
    TASK = "task"


class WriteMode(enum.StrEnum):
    """What a write run does to its target.

    The database stores the member *names* (SQLAlchemy's default for a
    non-native enum); the lowercase *values* are the REST API's spelling. `HISTORY` is written
    only by a history asset's run (`write: history`).
    """

    CREATE = "create"
    REPLACE = "replace"
    APPEND = "append"
    MERGE = "merge"
    VIEW = "view"
    MAINTAIN = "maintain"
    HISTORY = "history"


class QueryRun(Base, TimestampMixin):
    """One submission to the SQL query API and its outcome.

    A row is inserted `QUEUED` by `QueryService.submit_query` and updated by the
    worker as it dequeues, runs, and finishes the query — never deleted, so it
    doubles as the query's audit and result-retrieval record.
    ``principal_id`` cascades to ``NULL`` when the submitting principal is
    deleted, rather than cascading the delete, so query history outlives its
    author the same way table and namespace ownership already does.
    """

    __tablename__ = "query_runs"
    __table_args__ = (
        Index("ix_query_runs_status_created_at", "status", "created_at"),
        Index("ix_query_runs_environment_id_finished_at", "environment_id", "finished_at"),
        Index("ix_query_runs_principal_id_finished_at", "principal_id", "finished_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    environment_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("environments.id", ondelete="CASCADE")
    )
    principal_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("principals.id", ondelete="SET NULL"), nullable=True
    )
    sql_text: Mapped[str] = mapped_column(Text)
    origin: Mapped[QueryOrigin] = mapped_column(
        SAEnum(
            QueryOrigin,
            native_enum=False,
            length=16,
            values_callable=lambda members: [member.value for member in members],
        ),
        server_default=QueryOrigin.WRITTEN.value,
    )
    """Where the run came from: a `QueryOrigin`, stored as its value.

    Has no Python default, so every constructor names one. The database default `written` is
    migration 0081's, declared here too so that a schema built from the models takes a row
    without an origin as a migrated database does (a server or worker of the previous release
    inserts such rows during an upgrade). A run from before the column was given its origin by
    the rule of migration 0081."""
    status: Mapped[QueryRunStatus] = mapped_column(SAEnum(QueryRunStatus, native_enum=False))
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    """Set by `QueryService.cancel_query` on a running run; the worker reads it about twice a
    second while the query's process runs."""
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_cause: Mapped[str | None] = mapped_column(String(32), nullable=True)
    """A `QueryErrorCause` value, set with `error_message` when the worker records a failure
    or a cancellation (`CANCELLED`, cause `cancelled`), and by the scheduler's sweep of a
    lost worker's run (`worker_lost`); `None` for a run that did not fail, one recorded
    before the column existed, and a task's write or query that the task's lost lease failed
    (`store._apply_task`)."""
    lineage_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    result_location: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    result_rows: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    """The rows of the stored result; set with `result_location`, `None` before that and for
    a run from before the column existed."""
    result_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    """The length of the stored Arrow file in bytes; set with `result_location`, `None`
    before that and for a run from before the column existed."""
    batch_rows: Mapped[int | None] = mapped_column(Integer, nullable=True)
    """The rows of one part when a task asked for its read's result in parts; `None` for a
    result stored whole. Set only by `QueryService.submit_query`, for a token bound to a task
    attempt."""
    result_parts: Mapped[int | None] = mapped_column(Integer, nullable=True)
    """How many parts the stored result has, for a run with `batch_rows`: set by the worker once
    every part is stored. Its `result_location` (the directory that holds ``part-000000.arrow``
    onwards) is committed earlier, before the first part, so a read that fails or whose worker
    dies leaves the directory named and this `None`. `None` for a whole result. Stays set after
    the sweep removed the parts and cleared `result_location`."""
    error_line: Mapped[int | None] = mapped_column(Integer, nullable=True)
    """The line, from 1, of the submitted SQL where a failed run's error lies; `None` when the
    position is not known."""
    error_column: Mapped[int | None] = mapped_column(Integer, nullable=True)
    """The column, from 1, within `error_line`; set and cleared with it."""
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    task_token_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True, index=True)
    """The task token that submitted this run, if any.

    Deliberately has no foreign key: a deleted token must stay detectable
    so the worker fails the run rather than treating it as a PAT-submitted
    run under an ``ON DELETE SET NULL``. ``None`` for a run submitted with
    a personal access token.
    """
    token_key_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    """The key id of the personal access token that submitted this run, or started the pipeline run
    whose task it belongs to (`Run.task_token_key_id`), for the events written when it ends; `None`
    for any other credential and for a row from before the column existed."""
    write_mode: Mapped[WriteMode | None] = mapped_column(
        SAEnum(WriteMode, native_enum=False, length=16), nullable=True
    )
    """`None` for a read query; set for a write, view or maintenance run."""
    target_name: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    """The target's dotted name as submitted — display only; a `create` has no id yet."""
    target_table_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True, index=True)
    """The target's id once known. No foreign key, so a run's history survives a drop."""
    incremental_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    merge_key: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    """The columns a merge matches rows on: set by the worker for a SQL asset with
    `write: merge` (its `MERGE` runs and the `CREATE` of its first run, which is checked the same
    way); `None` for every other run."""
    history: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    """How a history asset's run writes (`HistorySpec.to_json`: key, valid_from, close_missing):
    set by the worker for a SQL asset with `write: history` (its `HISTORY` runs and the `CREATE`
    of its first run); `None` for every other run."""
    evolve_schema: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    watermark: Mapped[str | None] = mapped_column(String(255), nullable=True)
    """The type-tagged watermark an incremental append filtered on, e.g. ``long:42``."""
    rows_written: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # A query and a task attempt are two tables with the same columns for what each used.
    # jscpd:ignore-start
    peak_memory_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    """Peak resident memory in bytes, or null if it was not measured."""
    cpu_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    """Processor time (user plus system) in seconds, or null if it was not measured."""
    bytes_read: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    """Bytes read from tables, files and sources, or null if they were not counted."""
    engine_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    """The version of DuckDB that ran for this query; null when none did, or for a row from before
    it was recorded."""
    lakana_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    """The version of Lakana that ran this query; null when nobody recorded it."""
    # jscpd:ignore-end
    second_try_threads: Mapped[int | None] = mapped_column(Integer, nullable=True)
    """The threads of the second try of a read whose first ran out of memory or temporary disk;
    null for a run that was tried once."""
    snapshot_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    snapshot_before: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    """The target's current snapshot when the write was staged.

    `None` for a target that did not exist or had no snapshot. Written with the evidence, in
    the commit's transaction."""
    schema_diff: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    maintenance: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    """``{"request": {...}, "report": {...}}`` for a maintenance run, else `None`."""
    task_run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("task_runs.id", ondelete="SET NULL", use_alter=True), nullable=True, index=True
    )
    """The task run this query executes for. Set by the worker for a SQL
    task's write run, and by `QueryService` from a bound task token's database binding;
    never from a request field. It is the run context the protected-environment lockdown
    checks. `use_alter` breaks the query_runs <-> task_runs cycle for
    `metadata.sorted_tables`/`create_all`; the migration already adds it as a separate
    step."""
    break_glass_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    """A break-glass write's reason, re-checked and audited when the worker runs it."""
    worker_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    """The worker that claimed this run; `None` for a run that is queued or was claimed
    by a release before the column existed. No foreign key: the worker's row goes, the run's
    history stays."""
    check_result_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    """The check result whose rows this query shows; `None` for every other run.

    Set only by `lakana_core.runs.check_rows.submit_check_rows`, never from a request field:
    the worker reads the one table the result names at the snapshot the check read, also
    when that table is not published. Deliberately has no foreign key: a result that was
    removed with its run must leave the id here, so that the worker fails the query with a
    message; an ``ON DELETE SET NULL`` would silently turn it into a query of the table as it
    is now.
    """
    preview_table_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    """The table or view this query previews; `None` for every other run.

    Set only by `lakana_core.catalog.preview.submit_preview`, never from a request field: the
    run's SQL is then the server's own, and the worker compares the id of the object that SQL
    names with this one before it reads. Both the marker of a preview and its binding.
    Deliberately has no foreign key and no index: as with `check_result_id`, a dropped table
    must leave the id here, so that the worker fails the run instead of reading another
    object of that name.
    """
    masked_columns: Mapped[list[dict[str, str]] | None] = mapped_column(JSON, nullable=True)
    """The column masks the worker applied for the reader, as ``[{"table", "column"}]``.

    Written by the worker together with `result_location`, so `None` means not recorded (a
    run from before the column, or one without a stored result) and ``[]`` means no mask
    applied. Never the expression, the policy or its subject.
    """
    read_snapshots: Mapped[dict[str, int | None] | None] = mapped_column(JSON, nullable=True)
    """For a task's read that succeeded: every Iceberg table it read, directly or through a view,
    by dotted name, with the snapshot it was read at (`None` for a table without one).

    Written by the worker with the run's outcome, from the snapshots it pinned before the read, so
    a later write to a table leaves it as it was. `None` for every other run (a person's query, a
    write, a failed or stopped read) and for one from before the column. Raw-zone tables have no
    snapshot and are not named. What a model version records as the data it was trained on."""
    restricted_tables: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    """For a task's read that succeeded: the dotted base tables on which a row filter or a column
    mask of the reader applied, sorted; ``[]`` when none did. Set and left `None` with
    `read_snapshots`."""
