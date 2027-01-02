"""The catalog service.

Phase A implements environment management. Phase B adds namespaces and tables
to this same class.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import uuid
from collections.abc import Callable, Generator, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from dataclasses import field as dataclass_field
from datetime import UTC, date, datetime, timedelta
from functools import partial, wraps
from typing import Any, Concatenate, Literal, ParamSpec, TypeVar

import pyarrow as pa
from pyiceberg.io import FileIO
from pyiceberg.manifest import DataFile
from pyiceberg.partitioning import PartitionSpec
from pyiceberg.schema import Schema
from pyiceberg.table.metadata import TableMetadata
from pyiceberg.table.snapshots import Snapshot
from pyiceberg.table.sorting import SortOrder
from pyiceberg.table.update import (
    AddPartitionSpecUpdate,
    AddSchemaUpdate,
    AddSnapshotUpdate,
    AddSortOrderUpdate,
    AssertCurrentSchemaId,
    AssertRefSnapshotId,
    AssertTableUUID,
    AssignUUIDUpdate,
    RemovePartitionSpecsUpdate,
    RemovePropertiesUpdate,
    RemoveSchemasUpdate,
    RemoveSnapshotRefUpdate,
    RemoveSnapshotsUpdate,
    SetCurrentSchemaUpdate,
    SetDefaultSortOrderUpdate,
    SetDefaultSpecUpdate,
    SetLocationUpdate,
    SetPropertiesUpdate,
    SetSnapshotRefUpdate,
    TableRequirement,
    TableUpdate,
)
from pyiceberg.types import NestedField
from sqlalchemy import String, cast, delete, event, func, null, or_, select, text, update
from sqlalchemy.exc import DBAPIError, IntegrityError, SQLAlchemyError
from sqlalchemy.orm import InstrumentedAttribute, ORMExecuteState, Session, SessionTransaction
from sqlalchemy.sql.elements import ColumnElement

from lakana_core.artifacts.store import current_version, version_row
from lakana_core.audit.service import AuditService
from lakana_core.audit.views import (
    View,
    ViewDetail,
    record_view,
    record_view_sql_view,
    sessions_like,
)
from lakana_core.auth import (
    Action,
    AuthorizationService,
    PrincipalRef,
    RunContext,
    Securable,
    SecurableKind,
    permits_each,
)
from lakana_core.catalog.append import (
    AppendResult,
    build_transaction,
    cleanup_written_paths,
    new_data_file_paths,
    new_manifest_paths,
    strip_field_metadata,
    validate_arrow_schema,
)
from lakana_core.catalog.attempt_stamp import stamp_snapshots
from lakana_core.catalog.columns import sync_table_columns
from lakana_core.catalog.commit import commit_metadata_pointer
from lakana_core.catalog.compaction import (
    check_compaction,
    compaction_stamp,
    only_compacted_since,
    stage_compaction,
)
from lakana_core.catalog.connection_lineage import (
    ConnectionSource,
    connection_edges,
    connection_sources,
)
from lakana_core.catalog.current_fields import current_fields
from lakana_core.catalog.datafiles import (
    MANIFEST_LENGTH,
    KeptManifests,
    ManifestLengthError,
    ManifestMemory,
    list_data_files,
)
from lakana_core.catalog.descriptions import (
    KEEP,
    Keep,
    ShownDescription,
    check_label,
    check_text,
    edit_column,
    edit_table,
    edit_table_label,
    sync_created_table,
)
from lakana_core.catalog.environment_deletion import (
    DELETED_HINT_MESSAGE,
    ENVIRONMENT_GONE_MESSAGE,
    NAME_HELD_MESSAGE,
    NO_DELETED_MESSAGE,
    NOT_DELETED_MESSAGE,
    ROWS_PURGE_CHAINED_MESSAGE,
    ROWS_PURGE_MISSING_MESSAGE,
    ROWS_PURGE_NOT_DELETED_MESSAGE,
    ROWS_PURGE_REACHABLE_MESSAGE,
    delete_rows,
    lock_live_environment,
    purge_early,
    purge_rows,
    restore_rows,
)
from lakana_core.catalog.external_location import (
    check_claim_free,
    external_claims,
    parse_external_location,
    parse_raw_folder,
)
from lakana_core.catalog.field_ids import check_added_files_have_field_ids
from lakana_core.catalog.files_read import (
    FilesReadReport,
    forget_files_read,
    forget_table_files_read,
    record_files_read,
)
from lakana_core.catalog.git_owned import (
    refuse_declared_name,
    refuse_owned_drop,
    refuse_owned_replace,
    undrop_refusal,
)
from lakana_core.catalog.glossary_read import TableTerms, TermRef, tables_terms
from lakana_core.catalog.health import (
    TableHealth,
    last_runs,
    latest_checks,
    readers,
    snapshot_stats,
    stored_stats,
)
from lakana_core.catalog.health_jobs import (
    deployed_manifests,
    judged_by_run,
    queue_health_notifications,
    rows_to_tell,
    writing_zone,
)
from lakana_core.catalog.health_read import (
    UNKNOWN_SIGNAL_MESSAGE,
    SignalView,
    Visibility,
    current_signals,
    signal_history,
    visibility_for,
)
from lakana_core.catalog.health_record import (
    commit_observations,
    forget_set_back,
    own_chain,
    signal_rows,
)
from lakana_core.catalog.health_signals import SIGNALS, HealthEffects, never_judged
from lakana_core.catalog.health_summary import HealthSummary, refresh_health_key
from lakana_core.catalog.history import (
    EARLIEST_START,
    HISTORY_KEY_PROPERTY,
    RUN_WROTE_MESSAGE,
    UTC_MICROS,
    HistoryResult,
    added_schema,
    check_first_versions_order,
    check_history_batch,
    check_history_table,
    check_starts,
    conform_batch,
    count_open_versions,
    first_versions,
    keys_lacked,
    newest_run_start,
    pack_waiting_keys,
    plan_history,
    read_last_ends,
    read_open_versions,
    run_clock,
    stage_history,
    too_many_open_versions_message,
    too_many_waiting_bytes_message,
    unpack_waiting_keys,
    version_starts,
    waiting_cells,
    written_by_run,
)
from lakana_core.catalog.identity import artifact_refusal, resolve_table_id
from lakana_core.catalog.json_schema import ColumnSpec, from_iceberg_schema
from lakana_core.catalog.keep_values import naming_table
from lakana_core.catalog.loads import require_bronze
from lakana_core.catalog.locations import (
    CLAIM_RELEASED_MESSAGE,
    claim_holder,
    claim_location,
    forget_location,
    lock_location,
    other_table_locations,
    publish_location,
    refuse_root_clash,
    release_claim,
)
from lakana_core.catalog.maintenance import (
    DEFAULT_KEEP_DAYS,
    DEFAULT_KEEP_LAST,
    DEFAULT_ORPHAN_AGE_HOURS,
    FAILED_SNAPSHOT_KEEP_DAYS,
    FAILED_SNAPSHOT_TAG_PREFIX,
    MaintenanceReport,
    MaintenanceStopped,
    SnapshotFiles,
    check_orphan_age,
    has_foreign_reference,
    keeps_its_chain,
    metadata_paths,
    old_failed_tags,
    referenced_paths,
    select_expired_snapshots,
    select_orphans,
    snapshots_since,
)
from lakana_core.catalog.merge import (
    SDK_ADVICE,
    MergeAdvice,
    MergeResult,
    check_merge_batch,
    stage_upsert,
)
from lakana_core.catalog.metadata import (
    apply_updates,
    build_table_metadata,
    check_requirements,
    next_metadata_location,
    read_metadata,
    read_metadata_ahead,
    refuse_hidden_column_names,
    write_metadata,
)
from lakana_core.catalog.model_metadata import (
    TableModel,
    TableModelView,
    TableReferences,
    model_view_of,
    read_table_models,
    references_view,
)
from lakana_core.catalog.orphaned_locations import (
    AUDITED_LOCATIONS,
    DEFAULT_OLDER_THAN_DAYS,
    OrphanedLocations,
    delete_orphaned_locations,
    find_orphaned_locations,
    target,
)
from lakana_core.catalog.raw_browse import (
    BROWSE_REFUSED,
    RawPage,
    decode_raw_cursor,
    encode_raw_cursor,
    may_browse_raw,
    raw_entries,
    read_children,
)
from lakana_core.catalog.reserved_names import recreated_warning
from lakana_core.catalog.retention import (
    DEFAULT_EXPIRY_WARNING_DAYS,
    NOT_MANAGED_MESSAGE,
    PROTECTED_ENVIRONMENT_MESSAGE,
    PROTECTED_TABLE_MESSAGE,
    TableRetention,
    check_days,
    check_rule,
    comes_before_a_compaction,
    describe_retention,
    describe_retentions,
    expirable_tables,
    expiry_time,
    governed_tables,
    last_reads,
    lets_go_earlier,
    planned_expiry,
    retention_candidates,
    write_running,
)
from lakana_core.catalog.rewrite import (
    KEPT_MANIFEST_BYTES,
    CompactionFailed,
    CompactionReport,
    CompactionStopped,
    Copied,
    NothingGained,
    Progress,
    StopRequested,
    choose,
    compaction_target,
    copy_rows,
    expected_files,
    files_in_order,
    measure_row_bytes,
    refuse_uncompactable,
    refuse_uncopyable,
    row_bytes_known,
    small_files,
)
from lakana_core.catalog.row_actions import (
    dropped_actions_each,
    readable_table_actions_each,
)
from lakana_core.catalog.schema_compat import (
    ColumnType,
    SchemaDiff,
    arrow_to_iceberg_schema,
    plan_schema,
)
from lakana_core.catalog.schema_inference import infer_schema, read_sample
from lakana_core.catalog.table_listing import TableFacts, TableOwner, table_facts
from lakana_core.catalog.table_locks import lock_row
from lakana_core.catalog.texts import (
    LanguageCoverage,
    TextChooser,
    column_texts,
    stored_column_texts,
)
from lakana_core.catalog.tombstones import (
    DEFAULT_UNDO_DAYS,
    FILES_GONE_MESSAGE,
    NAME_TAKEN_MESSAGE,
    NAMESPACE_GONE_MESSAGE,
    NO_TOMBSTONE_MESSAGE,
    PERIOD_PASSED_MESSAGE,
    PURGE_STARTED_MESSAGE,
    RESTORE_UNDER_A_NEW_NAME,
    DroppedTable,
    drop_row,
    dropped_columns,
    dropped_row,
    find_tombstone,
    list_environment_tombstones,
    list_tombstones,
    name_holder,
    refresh_restored,
    restore_policies,
    restore_table,
    revive,
)
from lakana_core.catalog.translations import (
    edit_translation,
    lock_table,
    translations_of,
)
from lakana_core.catalog.usage import EnvironmentUsage, environment_usage
from lakana_core.catalog.watermark import Watermark, check_incremental_key, compute_watermark
from lakana_core.catalog.writes import (
    DataFileWriter,
    ExpectedSnapshot,
    LineageSource,
    SnapshotPin,
    SourceVersions,
    WriteResult,
    check_sources,
    cleanup_location,
    expected_snapshot_value,
    max_rows_message,
    source_version_numbers,
    stage_snapshot,
    target_changed_message,
)
from lakana_core.config import (
    DEFAULT_MAX_HISTORY_OPEN_BYTES,
    DEFAULT_MAX_HISTORY_OPEN_VERSIONS,
    StorageConfig,
    ViewAuditConfig,
)
from lakana_core.db import db_now, rowcount
from lakana_core.drift.queue import mark_table_due
from lakana_core.drift.read import (
    TableProfileView,
    drift_settings,
    get_table_profile,
    list_table_profiles,
)
from lakana_core.errors import (
    AlreadyExistsError,
    CheckedSnapshotGoneError,
    CheckResultGoneError,
    ConflictError,
    KeptAfterCheckError,
    LakanaError,
    NameReservedError,
    NoCheckedSnapshotError,
    NotFoundError,
    NotPublishedError,
    PermissionDenied,
    StorageRefusedError,
    StorageUnavailableError,
    UnsupportedTableError,
    ValidationError,
    WriteOutcomeUnknownError,
    forget_frames,
)
from lakana_core.grants.admin import may_see_grants
from lakana_core.grants.revocation import revoke_attached
from lakana_core.heap import arrow_returns_at_once, trim_freed
from lakana_core.identifiers import (
    NAMESPACE_SEPARATOR,
    NamespacePath,
    TableRef,
    check_environment_name,
    check_new_column_name,
    check_new_name,
    check_new_table_name,
    command_word,
    fill_message,
    refuse_reserved_suffix,
    shown,
    validate_path_component,
)
from lakana_core.identity.sessions import require_step_up
from lakana_core.languages import DEFAULT_MAIN_LANGUAGE, canonical_language, language_problem
from lakana_core.log_events import LogEvent, log_event
from lakana_core.models import (
    LIVE_ENVIRONMENT,
    AuditEvent,
    AuditEventType,
    CheckOutcome,
    CheckResult,
    ColumnDescription,
    ColumnMask,
    DriftProfile,
    Environment,
    EnvironmentDeployment,
    Grant,
    HistoryWaitingFill,
    LineageEdge,
    Namespace,
    NotificationDelivery,
    Repository,
    RollbackOutcome,
    RowFilter,
    Table,
    TableHealthSignal,
    TableLocation,
    TableLocationState,
    TableType,
    TaskRun,
    WriteMode,
)
from lakana_core.models.run import TERMINAL_TASK_STATUSES
from lakana_core.models.table import table_kind
from lakana_core.pagination import (
    LIST_LIMIT_DEFAULT,
    ListSort,
    Page,
    check_list_limit,
    decode_key_cursor,
    encode_key_cursor,
    escape_like,
    instant_key,
    page_in_order,
    page_sorted_in_python,
    parse_sort,
    stores_nul,
    table_name_key,
)
from lakana_core.policy.own import (
    UNPROTECT_WITH_OWN_POLICY,
    refuse_deleting_own_policies,
    refuse_dropping_own_policy,
    refuse_letting_go_of_own_policies,
)
from lakana_core.policy.resolver import PolicyResolver
from lakana_core.policy.schema_change import (
    REPLACED,
    BrokenPolicy,
    broken_policies,
    changed_columns,
)
from lakana_core.projects.asset_model import TRACKING_OF_PROPERTY, require_model_kind
from lakana_core.projects.credential_scan import Span, hidden_message
from lakana_core.projects.credential_texts import hide_once, store_spans
from lakana_core.projects.definition import (
    REASON_MESSAGES,
    DefiningFile,
    DefinitionReason,
    defining_scan,
    definition_for,
    deployed_definitions,
    owned_by_git,
    passes_content_gate,
)
from lakana_core.projects.drift import DriftConfig, stored_drift
from lakana_core.projects.history_columns import surrogate_column
from lakana_core.projects.layers import LAYERS
from lakana_core.projects.parse import sql_file_references
from lakana_core.projects.sql_names import quote_table
from lakana_core.projects.translations import MAX_LANGUAGES
from lakana_core.query_rewrite import ViewDefinition
from lakana_core.runs.checks import (
    CHECK_ROWS_NOT_FOR_A_TASK,
    check_result_gone_message,
    checked_snapshot_gone_message,
    no_checked_snapshot_message,
    not_published_message,
)
from lakana_core.runs.hidden_checks import ReferenceCheckFilter, result_hider
from lakana_core.runs.kept import (
    carry_verdict,
    kept_message,
    refused_message,
    restore_kept,
    shown_kept_check,
    task_may_read,
)
from lakana_core.runs.lockdown import (
    OTHER_ASSET_MESSAGE,
    ProtectedWriteGuard,
    WriteOperation,
    table_target,
)
from lakana_core.runs.tasks import Written
from lakana_core.secrets.uses import (
    SecretBindingRefused,
    approved_storage_options,
    record_refusal,
    require_secret_management_for_storage_change,
)
from lakana_core.storage.base import StoredObject
from lakana_core.storage.fsspec_storage import FSSPEC_CHAIN
from lakana_core.storage.resolver import (
    RAW_PREFIX,
    ResolvedStorage,
    StorageResolver,
    check_root_scheme,
    check_storage_root,
    is_id_suffixed_location,
    is_owned_by_location_given_nested,
    is_within_location,
    nested_locations_within,
    root_never_resolves,
    table_root_from_metadata_location,
)
from lakana_core.storage.unavailable import (
    ORPHANED_STORAGE_REFUSED,
    ORPHANED_STORAGE_UNREACHABLE,
    TABLE_METADATA_UNREADABLE,
    TABLE_STORAGE_REFUSED,
    TABLE_STORAGE_UNREACHABLE,
    is_storage_unavailable,
    storage_error_code,
    storage_failure,
)
from lakana_core.stored_names import LAKANA_PREFIX, check_listed

logger = logging.getLogger(__name__)

_COMPACTION_TRIES = 3
"""How often a pass of a compaction is planned again after somebody else committed first, or after
its files turned out not to be small."""

_EXPIRY_TRIES = 10
"""How often one maintenance run tries its expiry. A try fails when somebody commits while it
reads; the first reads every manifest, the later ones only those that commit brought."""

_P = ParamSpec("_P")
_R = TypeVar("_R")

_TRACKED_KEY = "lakana.catalog.tracks_writes"
"""`Session.info` key: the session carries the write tracker of `CatalogService._track_writes`."""

_WROTE_KEY = "lakana.catalog.transaction_wrote"
"""`Session.info` key: the session's transaction flushed or executed a write."""

WRITE_OUTCOME_UNKNOWN_MESSAGE = (
    "The write to {table} may or may not have been committed: the database did not confirm it, "
    "and asking it afterwards failed too. The files of the write were kept. Do not run the write "
    "again before you know: if it was committed, an append would add the rows twice. Read the "
    "table to see whether the rows are there (`lakana sql {count_word}`), "
    "or look at the query (`lakana query status ID`). {leftovers}"
)
"""Raised as `WriteOutcomeUnknownError` (`{table}` is the dotted name, `{count_word}` the
statement that counts its rows, quoted for a shell, `{leftovers}` says what stays behind)."""

_COMPACTION_UNKNOWN = (
    "The last step of the compaction of {table} may or may not have been committed: the database "
    "did not confirm it, and asking it afterwards failed too. No row has changed either way, and "
    "it is safe to compact the table again. If the step was not committed, 'lakana table "
    "maintain' removes the files it left."
)

LOCK_TIMEOUT_SECONDS = 5
"""How long the check after a failed commit waits for a transaction that is still moving the
table's pointer (Postgres); a longer wait makes the outcome unknown, never "not landed"."""


_MEDALLION_TOP_LEVEL_NAMESPACES = frozenset(LAYERS)
"""The only top-level namespaces an ICEBERG (managed-zone) table may live under.

Enforced only for ICEBERG tables, in `create_table` — `create_external_table` (raw
zone) does not call this. `create_namespace` stays unrestricted: this rule tracks a
table's declared zone (`table_type`), not the namespace's own name, so an arbitrary
namespace can still exist — it simply cannot hold an `ICEBERG` table unless its
top-level component is one of these three. """


def _not_exposed_artifact_message(dotted: str) -> str:
    """Word the refusal of the Iceberg REST surface to show an artifact.

    Parameters
    ----------
    dotted
        The artifact's dotted name.

    Returns
    -------
    str
        The message.
    """
    return (
        f"{dotted} is an artifact; artifacts have no Iceberg metadata and are not exposed over "
        "the Iceberg REST catalog."
    )


NAMESPACE_HOLDS_TABLES = "{namespace} still holds {n} table{s}."
"""A namespace drop refused for the tables (and views) it holds, to a caller who may read them."""

NAMESPACE_HOLDS_ARTIFACTS = (
    "{namespace} still holds {n} artifact{s}; drop each first (`lakana artifact delete`)."
)
"""A namespace drop refused for the artifacts it holds, to a caller who may read them."""

NAMESPACE_HOLDS_NAMESPACES = "{namespace} still holds {n} namespace{s}."
"""A namespace drop refused for the namespaces under it."""

NAMESPACE_NOT_EMPTY = "{namespace} is not empty; drop what it holds first."
"""A namespace drop refused to a caller who may not read everything it holds."""


def _holds(template: str, namespace: NamespacePath, n: int) -> str:
    """Fill one of the namespace-not-empty messages.

    Parameters
    ----------
    template
        `NAMESPACE_HOLDS_TABLES`, `NAMESPACE_HOLDS_ARTIFACTS` or `NAMESPACE_HOLDS_NAMESPACES`.
    namespace
        The namespace.
    n
        How many it holds.

    Returns
    -------
    str
        The message, with the plural ``s`` only when `n` is not 1.
    """
    return template.format(namespace=namespace, n=n, s="" if n == 1 else "s")


def _at_or_below(
    column: InstrumentedAttribute[str] | InstrumentedAttribute[str | None], joined: str
) -> ColumnElement[bool]:
    """Match a stored namespace path that is `joined` or lies below it.

    Parameters
    ----------
    column
        A column of stored (unit-separator-joined) namespace paths.
    joined
        The stored path.

    Returns
    -------
    ColumnElement of bool
        The condition; a ``%`` or ``_`` in the path matches itself only.
    """
    below = escape_like(joined + NAMESPACE_SEPARATOR) + "%"
    return or_(column == joined, column.like(below, escape="\\"))


def _name_taken_message(existing: Table, name: str, namespace: NamespacePath) -> str:
    """Word the refusal to create or rename onto a name that is taken.

    Parameters
    ----------
    existing
        The row that holds the name.
    name
        The table name.
    namespace
        The namespace.

    Returns
    -------
    str
        For an artifact, the message says so and names the next step; for anything
        else the generic text.
    """
    if existing.table_type is TableType.ARTIFACT:
        return (
            f"{name!r} already exists in {namespace} as an artifact. Choose another name, or "
            "drop the artifact first (`lakana artifact delete "
            f"{command_word(f'{namespace}.{name}')}`)."
        )
    return f"Table {name!r} already exists in {namespace}."


def _stale_reference_message(view: TableRef, reference: str) -> str:
    """Word a stale view's error when the reader may not learn what happened.

    One wording for a dropped reference and for one renamed to a name the
    reader can't read, so the message can't tell the two apart.

    Parameters
    ----------
    view
        The stale view.
    reference
        The name the view was created against.

    Returns
    -------
    str
        The message.
    """
    return (
        f"View {view.dotted()!r} references {reference!r}, which was dropped or replaced; "
        "re-create the view."
    )


@dataclass(frozen=True)
class _TextEdit:
    """One edit of a table's or column's texts, as the setters receive it.

    Parameters
    ----------
    description
        The new description, `None` to reset its edit, or `KEEP`.
    label
        The new label, `None` to reset its edit, or `KEEP`.
    language
        The tag of the language edited; `None` for the table's main language.
    label_language
        The tag of the label's language; `None` for `language`.
    """

    description: str | Keep | None
    label: str | Keep | None
    language: str | None
    label_language: str | None


@dataclass(frozen=True)
class EnvironmentStorage:
    """Where an environment's data lives, with the names of its storage options only.

    The options' values can hold inline credentials (`_check_storage_options`), so they are
    never part of it.

    Parameters
    ----------
    root
        The storage root URI.
    secret_ref
        The name of the secret holding the storage credential, or `None`.
    option_keys
        The keys of the storage options, sorted.
    """

    root: str
    secret_ref: str | None
    option_keys: tuple[str, ...]


@dataclass(frozen=True)
class PropertyUpdateSummary:
    """What an update to a namespace's properties actually changed.

    Parameters
    ----------
    updated
        Keys that were set.
    removed
        Keys that were present and have been removed.
    missing
        Keys requested for removal that were not present. The Iceberg REST
        specification reports these rather than failing the call.
    """

    updated: list[str]
    removed: list[str]
    missing: list[str]


def _present_removals(update: TableUpdate, properties: Mapping[str, str]) -> TableUpdate:
    """Leave out of a property removal the keys the table does not have.

    Parameters
    ----------
    update
        One update of a commit.
    properties
        The table's current properties.

    Returns
    -------
    TableUpdate
        `update` itself, unless it is a `RemovePropertiesUpdate`: then one that removes only
        the keys `properties` has.
    """
    if not isinstance(update, RemovePropertiesUpdate):
        return update
    return RemovePropertiesUpdate(removals=[key for key in update.removals if key in properties])


def _added_records(snapshot: Snapshot | None) -> int:
    """Read how many rows a snapshot added, from its summary.

    Parameters
    ----------
    snapshot
        The snapshot, as the committing client wrote it; untrusted.

    Returns
    -------
    int
        Its summary's ``added-records``; 0 when there is no summary, no such entry, or the
        entry is not a whole number of at least zero.
    """
    summary = None if snapshot is None else snapshot.summary
    value = None if summary is None else summary["added-records"]
    try:
        return max(int(value or 0), 0)
    except ValueError:
        return 0


MAX_EDIT_LANGUAGES = MAX_LANGUAGES
"""An edit may not add a language once a table has texts in this many besides its main one.

A deploy is bounded separately, by its 50 translation files (`MAX_LANGUAGES`); it does not
count the languages of edits."""


@dataclass(frozen=True)
class LoadedTable:
    """A table and the Iceberg metadata it currently points at.

    Parameters
    ----------
    ref
        How the table is addressed.
    uuid
        The Iceberg ``table-uuid``, which is also the catalog row's id.
    metadata_location
        Absolute URI of the current metadata file.
    metadata
        The parsed metadata.
    text_language
        The language of the table's project texts (its project's `main_language:`), when the
        row says; `None` for the instance's main language, or where the loader does not read it.
    """

    ref: TableRef
    uuid: uuid.UUID
    metadata_location: str
    metadata: TableMetadata
    text_language: str | None = None


@dataclass(frozen=True)
class LoadedAt:
    """A table and the one snapshot of it that a check result recorded, to be read.

    What `CatalogService.load_table_at_check` returns. It is deliberately **not** a
    `LoadedTable`: code that takes a loaded table reads its current snapshot and its current
    schema, and for this value both would be wrong (the rows a check found are in `snapshot_id`,
    and a table that is not published has no current snapshot at all). List the files with
    `data_files` and take the columns from `columns`.

    Parameters
    ----------
    ref
        How the table is addressed.
    metadata
        The table's parsed current metadata, which holds the snapshot. For the table's
        location and for `data_files`; its `current_snapshot_id` and `schema()` describe the
        table as it is now, not what is to be read.
    snapshot_id
        The snapshot to read; it is in `metadata.snapshots`.
    columns
        The fields of the schema the snapshot was written with, in order. A rollback sets the
        table's schema back, so the current schema can lack a column the snapshot's files
        have, and a reader under a row filter or a column mask is given exactly these.
    """

    ref: TableRef
    metadata: TableMetadata
    snapshot_id: int
    columns: tuple[NestedField, ...]

    def data_files(
        self,
        file_io: FileIO,
        *,
        is_valid_path: Callable[[str], bool],
        memory: ManifestMemory | None = None,
    ) -> list[str]:
        """List the data files of the snapshot to read, and of no other.

        Parameters
        ----------
        file_io
            Used to read the snapshot's manifest list and manifests.
        is_valid_path
            The check of where the manifest list and each manifest lie, as for
            `lakana_core.catalog.datafiles.list_data_files`. Required: this value is read for
            a caller's query, and a manifest outside the table's location must never be.
        memory
            As for `lakana_core.catalog.datafiles.list_data_files`.

        Returns
        -------
        list of str
            Absolute URIs of the live data files of `snapshot_id`.
        """
        return list_data_files(
            self.metadata,
            file_io,
            is_valid_path=is_valid_path,
            snapshot_id=self.snapshot_id,
            memory=memory,
        )


def _schema_of(metadata: TableMetadata, snapshot_id: int) -> Schema | None:
    """Find the schema a snapshot was written with.

    Parameters
    ----------
    metadata
        The table's metadata, which holds every schema the table still has.
    snapshot_id
        The snapshot.

    Returns
    -------
    Schema or None
        The schema the snapshot names. `None` when the metadata does not hold the snapshot,
        or the snapshot names no schema, or one the metadata does not hold: its columns are
        then not known, and the current schema's would be a guess.
    """
    snapshot = metadata.snapshot_by_id(snapshot_id)
    if snapshot is None:
        return None
    return next((s for s in metadata.schemas if s.schema_id == snapshot.schema_id), None)


@dataclass(frozen=True)
class TableDescription:
    """What the platform API shows for any kind of table.

    Parameters
    ----------
    ref
        How the table is addressed.
    id
        Its id.
    kind
        ``"TABLE"``, ``"EXTERNAL"``, ``"VIEW"`` or ``"ARTIFACT"``.
    metadata_location
        The current metadata file, for a managed table only.
    columns
        Its columns: the Iceberg schema, an external table's inferred
        schema, or a view's planned output.
    sql
        A view's SELECT. `None` if the caller may not read every reference, fails the content
        gate of "Defined in" (`passes_content_gate`), or the caller of `describe_table` did not
        ask for it, even if the view itself stores one.
    references
        A view's references, as ``(id, dotted name)`` pairs. Empty if the
        caller may not read every reference.
    hidden_references
        The number of the view's references the caller may not READ, and
        so cannot see named in `sql` or `references`. `0` for a table, an
        external table, or a view whose every reference the caller may
        read.
    content_reason
        ``"restricted"`` when a view's SQL is withheld by the content gate although the caller
        may read every reference; `None` otherwise.
    content_message
        The sentence of `content_reason` (`REASON_MESSAGES`); `None` when it is `None`.
    hidden_credentials
        How many values of `sql` are shown as ``••••`` because they look like credentials.
    credential_message
        Why, and what to do; `None` when nothing is hidden.
    snapshot_id
        The current snapshot of a managed table; `None` without one, and for
        a view or an external table.
    state
        ``"not_published"`` for a managed table whose first build did not finish, or
        failed a blocking check, and that no later run has published; ``"published"``
        for everything else, a view, an external table and an artifact included. ``"kept"``
        for a published managed table that keeps the data that failed a ``keep`` check
        (`Table.kept_run_id`); a table that is not published is never ``"kept"``.
    state_message
        Why it is not published (the text a read of it is refused with), or why it is kept;
        `None` when it is published.
    schema_id
        The id of the current schema of a managed table; `None` for a view, an external table
        and an artifact, which have no field ids.
    field_ids
        Top-level column name → field id of the schema `schema_id` names; empty for every kind
        but a managed Iceberg table. Policies bind to it when they are created.
    file_format
        An external table's stored file format (`"parquet"`, `"csv"`, `"json"`); `None` for
        every other kind.
    description
        The text the table shows, in the reader's language where it has one, else the main
        language's: its edit when it has one, else the project's; `None` for none.
    description_source
        ``"edited"`` or ``"project"``; `None` when there is no description.
    column_descriptions
        Column name → text, source and language, for the columns of `columns` that have a
        description.
    last_write_at
        When the current snapshot of a managed table was committed; `None` without one, and for
        every other kind.
    row_count
        The rows in the current snapshot's summary (``total-records``); `None` when missing.
    size_bytes
        The size of its data files (``total-files-size``); `None` when missing, and whenever
        `last_write_at` is.
    file_count
        Its data files (``total-data-files``); `None` when missing.
    expires_at
        When a managed table's retention makes it expire; `None` when it never does, and for
        every other kind.
    expires_soon
        Whether that is within ``LAKANA_TABLES__EXPIRY_WARNING_DAYS``; never when that is 0.
    model
        The model the asset header declares (`kind:`, `grain:`, `key:`, `references:`), with
        only the references whose target the caller may read; `None` without one.
    label
        The label the table shows, chosen like `description`; `None` for none.
    label_source
        ``"edited"`` or ``"project"``; `None` when there is no label.
    label_language
        The language of `label`; `None` exactly when it is.
    description_language
        The language of `description`; `None` exactly when it is.
    column_labels
        Column name → label, source and language, for the columns that have a label.
    language
        The first language the reader asked for; the table's main language when none.
    main_language
        The table's main language: its own `text_language`, else the instance's.
    translations
        Per language with texts, how many of the table's main-language texts it has.
    terms
        The glossary terms that link the table itself, in the reader's language; empty
        without ``READ_ENVIRONMENT``.
    column_terms
        Column name → the terms that link it.
    health
        The effects of `health:` that differ from `warn`, by ``signal`` or ``signal.column``,
        sorted by key; empty for the defaults and for every kind but a managed table.
    health_missing
        The keys of `health` whose column the table does not have (a ``SELECT *`` or Python
        asset, whose columns the deploy cannot check); such an entry has no effect.
    health_never_judged
        The ``block`` column entries of `health` that no commit can judge, with the reason
        (`health_signals.never_judged`): ``range`` on a type without one, a column past the
        200th. A run warns on them instead of blocking.
    drift
        The table's `drift:` as deployed (`lakana_core.drift.read.drift_settings`): ``columns``,
        ``reference``, ``threshold`` and ``every``; `None` when it does not opt in.
    owner
        Who owns the table, with the principal's kind; `None` when the owner was deleted.
    created_at
        When the table was created.
    last_read_at
        When a succeeded query last read it, as stored; `None` when none did.
    readers_7d
        How many distinct principals read it in the last 7 UTC days, today included; never who.
    health_summary
        Its health in one word, with the reference checks the reader may see.
    defined_by
        The deployed project file that owns it (`owned_by_git`: declared as a table or view,
        and it is one), so that only git may remove it; `None` otherwise. Shown to every reader
        of the row, without the file's text.
    actions
        The words of `lakana_core.catalog.row_actions.TABLE_ACTIONS` the reader's rights allow
        on it; the server decides each request again.
    """

    ref: TableRef
    id: uuid.UUID
    kind: str
    metadata_location: str | None
    columns: list[ColumnSpec]
    sql: str | None = None
    references: tuple[tuple[str, str], ...] = ()
    hidden_references: int = 0
    content_reason: str | None = None
    content_message: str | None = None
    hidden_credentials: int = 0
    credential_message: str | None = None
    snapshot_id: int | None = None
    state: Literal["published", "not_published", "kept"] = "published"
    state_message: str | None = None
    schema_id: int | None = None
    field_ids: dict[str, int] = dataclass_field(default_factory=dict)
    file_format: str | None = None
    description: str | None = None
    description_source: Literal["project", "edited"] | None = None
    column_descriptions: dict[str, ShownDescription] = dataclass_field(default_factory=dict)
    last_write_at: datetime | None = None
    row_count: int | None = None
    size_bytes: int | None = None
    file_count: int | None = None
    expires_at: datetime | None = None
    expires_soon: bool = False
    model: TableModelView | None = None
    label: str | None = None
    label_source: Literal["project", "edited"] | None = None
    label_language: str | None = None
    description_language: str | None = None
    column_labels: dict[str, ShownDescription] = dataclass_field(default_factory=dict)
    language: str = DEFAULT_MAIN_LANGUAGE
    main_language: str = DEFAULT_MAIN_LANGUAGE
    translations: tuple[LanguageCoverage, ...] = ()
    terms: tuple[TermRef, ...] = ()
    column_terms: Mapping[str, tuple[TermRef, ...]] = dataclass_field(default_factory=dict)
    health: dict[str, str] = dataclass_field(default_factory=dict)
    health_missing: tuple[str, ...] = ()
    health_never_judged: Mapping[str, str] = dataclass_field(default_factory=dict)
    drift: Mapping[str, object] | None = None
    owner: TableOwner | None = None
    created_at: datetime | None = None
    last_read_at: datetime | None = None
    readers_7d: int = 0
    health_summary: HealthSummary | None = None
    defined_by: DefiningFile | None = None
    actions: tuple[str, ...] = ()


def _stored_effects(row: Table, dotted: str) -> HealthEffects:
    """Read a table's stored health effects, never failing on what the code does not understand.

    Parameters
    ----------
    row
        The table.
    dotted
        Its dotted name, for the log.

    Returns
    -------
    HealthEffects
        The valid entries; anything else reads as `warn`, and is logged.
    """
    raw = row.health_effects
    effects = HealthEffects.from_flat(raw)
    if raw is not None and (not isinstance(raw, Mapping) or len(effects.entries) != len(raw)):
        logger.warning(
            "%s: its stored health effects are not all understood; the ones that are not "
            "read as warn",
            dotted,
        )
    return effects


_COMPACTION_GIVES_WAY = (
    "{what} of {table} is queued or running, and that comes first; run this again when it has "
    "ended."
)
_COMPACTION_WAITS_FOR_CHECKS = (
    "{table} holds data whose checks failed or have not passed yet, so its files stay as they are; "
    "run this again when its checks pass."
)
_COMPACTION_NOT_NOW = "{table} cannot be compacted now. The reason needs READ on the table."
"""`_COMPACTION_WAITS_FOR_CHECKS` for a caller who may not see the table's state."""
_COMPACTION_NOT_POSSIBLE = (
    "{table} cannot be compacted as it is, and nothing was changed by this pass. The reason needs "
    "READ on the table."
)
"""Any refusal that can name a column, for a caller who may not see the table's state."""

_NO_UNPUBLISHING = (
    "A commit cannot remove a table's current snapshot: readers would see an empty table. "
    "Write the rows it should hold, or start {table} again: `lakana table rebuild {table} --env "
    '{environment} --reason "…"` if a deployed project builds it, otherwise `lakana table delete '
    "{table} --env {environment}`."
)
"""Why a commit may not leave a table with no current snapshot. A table a deployed project
builds cannot be dropped by a person (`git_owned`), so the text names a rebuild for it."""

_NO_SIDE_DOOR = (
    "{table} is not published: its first build did not finish, or failed a check. A commit can "
    "publish it only with a new snapshot, not by pointing at an existing one. Run its pipeline "
    "again."
)
"""Why a commit may not publish a not-published table by pointing `main` at a snapshot."""

_ANSWER_WITHOUT_HISTORY = frozenset(
    {
        "format-version",
        "table-uuid",
        "location",
        "last-column-id",
        "last-sequence-number",
        "schemas",
        "current-schema-id",
        "partition-specs",
        "default-spec-id",
        "last-partition-id",
        "sort-orders",
        "default-sort-order-id",
        # The single-schema and single-spec fields of format version 1.
        "schema",
        "partition-spec",
    }
)
"""The metadata fields a commit's or a create's answer keeps for a caller who may not read.

What clients need to parse the answer as table metadata (pyiceberg and other Iceberg clients
require the schemas, specs and sort orders with their ids) and nothing of the table's
history. Left out:
`snapshots`, `refs`, `current-snapshot-id`, `snapshot-log`, `statistics`,
`partition-statistics`, `properties`, `metadata-log`, and `last-updated-ms`, the time of the
table's last change (pyiceberg 0.12 fills in the current time when it is missing). Leaving out
`metadata-log` deletes nothing on the client: pyiceberg 0.12 (`Catalog._delete_old_metadata`,
called from `Table._do_commit`) reads `write.metadata.delete-after-commit.enabled` from the
properties of the answer, not of the metadata it held before, and this answer has no properties,
so the setting reads as off.
"""

_CHANGED_SINCE_YOUR_METADATA = (
    "The table changed while this write was in progress, so it was not applied. Run the write "
    "again; an Iceberg client has to load the table again first, which needs READ on the table."
)
"""The text of a failed requirement for a caller who may not see the table's state.

pyiceberg's own text names the ref and the snapshot id it found, or that a ref is missing, so
it would answer a probe of the head or of a failed check's tag that the answer withholds. The
same text reaches an SDK append or replace that lost a race, so it says first that the write
can simply be run again.
"""

_UPDATE_DOES_NOT_FIT = (
    "The updates do not fit the table's current metadata, so nothing was applied. The details "
    "need READ on the table."
)
"""The text of a refused update for a caller who may not see the table's state.

pyiceberg's own texts print what they compared against: every snapshot for an unknown snapshot
id (with its manifest list and summary), a stored partition spec or sort order, a location; and
Lakana's own refusals say whether the table is published or has a current snapshot.
"""

_NO_SNAPSHOT_REMOVAL = (
    "An Iceberg commit cannot remove snapshots or the tag of a failed check: running tasks and "
    "kept tags still need them. Expire snapshots with `lakana table maintain`, which keeps "
    "what they need."
)
"""Why a commit that is not maintenance may not remove snapshots; the same for everyone.

It depends on nothing in the table, so it is also what a caller without READ is told.
"""

_EARLIER_SCHEMA_NEEDS_READ = (
    "Making an earlier schema, partition spec or sort order current needs READ on the table. "
    "Add a new one and make that one current, or ask for READ."
)
"""The refusal of a switch to a layout the commit did not add, without READ.

The updates are `set-current-schema`, `set-default-spec` and `set-default-sort-order`. The
answer to the commit then carries that earlier layout, with the names of columns the table has
since dropped (a partition field is named like its column). The text is the same whether or not
the id exists.
"""

_NO_FAILED_TAG_CHANGE = (
    "An Iceberg commit cannot set a ref named `lakana-check-failed-...`: Lakana keeps the "
    "snapshot of a failed check under such a name. Use another name for your own ref."
)
"""Why a commit may not set a ref named like the tag of a failed check; the same for everyone."""

_NO_SCHEMA_OR_SPEC_REMOVAL = (
    "Lakana keeps every schema, partition spec and sort order a table has had, because its "
    "snapshots and a set-back may need them. Leave them in place; an unused one costs nothing."
)
"""Why a commit may not remove a schema or a partition spec; the same for everyone.

A schema or spec nothing refers to yet is refused too: the rule is not about what refers to it.
"""

_KEPT_ADVICE_FOR_A_PERSON = (
    "If you are a person and not a pipeline task, read it with your own token, not a task token."
)
"""What a task token that is bound to no task is told in the refusal of a kept table."""

_UUID_CANNOT_CHANGE = "A table's UUID cannot change."
"""Why an `assign-uuid` that differs from the table's UUID is refused: its writes require it."""

_SCHEMA_ID_TAKEN = (
    "This schema change adds a schema under an id the table already uses, so nothing was "
    "applied. Load the table again and make the change on what the load gives; loading needs "
    "READ on the table."
)
"""The refusal of an `AddSchemaUpdate` whose schema id the table already has, for every caller.

pyiceberg's builder accepts it, and the `SetCurrentSchemaUpdate(-1)` that follows then finds
the older schema of that id first, so a dropped column would come back. A client that sees only
the current schema (a writer without READ) picks such an id after the table evolved back to an
earlier schema.
"""

_SPEC_ID_TAKEN = (
    "This partition spec change adds a partition spec under an id the table already uses, so "
    "nothing was applied. Load the table again and make the change on what the load gives; "
    "loading needs READ on the table."
)
"""The refusal of an `AddPartitionSpecUpdate` whose spec id the table already has, for every caller.

pyiceberg accepts one whose content is identical to the spec of that id. For a writer without
READ, success then tells whether its guess of an earlier spec (field names included) is right,
and a hit lets it make that spec the default again. A different content is refused as well, so
that the answer does not depend on the content.
"""

_SORT_ORDER_ID_TAKEN = (
    "This sort order change adds a sort order under an id the table already uses, so nothing "
    "was applied. Load the table again and make the change on what the load gives; loading "
    "needs READ on the table."
)
"""The same for an `AddSortOrderUpdate`."""

_KEPT_CHANGING = "the table's metadata kept changing"
"""`Rollback.reason` when the metadata pointer moved under both attempts."""

_BEFORE_IS_GONE = (
    "the snapshot the table had before this run no longer exists (table maintenance expired it)"
)
"""`Rollback.reason` when the snapshot to go back to was expired."""

ROLLBACK_REFUSED_REASON = "the database refused or interrupted the rollback"
"""`Rollback.reason` when the database failed and the table was found NOT to have been set back."""

ROLLBACK_NOT_KNOWN_REASON = (
    "the rollback was interrupted and its outcome could not be read back; whether it took "
    "effect is not known: look at the table with `lakana table show`"
)
"""`Rollback.reason` when the rollback was interrupted and what became of it cannot be read.

Nothing is recorded for this outcome: the table may or may not hold the run's data.
"""

_STORAGE_FAILED = "the table's metadata could not be read or written: {error}"
"""`Rollback.reason` when object storage failed during a rollback (never the database's wording)."""

CHANGED_BY_ANOTHER_REASON = "another writer changed it during this run"
"""`Rollback.reason` of `changed_since` when the task run has no write of its own to set back."""

_DROPPED = "the table was dropped, renamed or replaced while the rollback was prepared"
"""`Rollback.reason` of `changed_since` when the table is no longer there under its name.

`commit_table` says `NotFoundError` for a table that is gone, has no metadata yet, or is an
artifact: the last two only when another table took the name after the rollback read it."""

_LANDED_OUTCOMES = frozenset(
    o.value for o in (RollbackOutcome.ROLLED_BACK, RollbackOutcome.UNPUBLISHED)
)
"""The outcomes whose audit event says that the rollback's commit landed."""

_COMMITTED_BY_THE_ROLLBACK = frozenset({RollbackOutcome.ROLLED_BACK, RollbackOutcome.UNPUBLISHED})
"""The outcomes whose audit event, results and stamp land in the rollback's own commit."""


DROPPED_SORTS: dict[str, bool] = {"dropped": True, "name": False, "purge": False}
"""The fields the dropped tables sort by, each with whether it runs from the largest down by
default: the latest drop first, names from A, the soonest purge first."""

_DROPPED_KEYS: dict[str, Callable[[DroppedTable, bool], tuple[str, ...]]] = {
    "dropped": lambda d, _down: (instant_key(d.dropped_at), str(d.table_id)),
    "name": lambda d, _down: table_name_key(d.name, str(d.namespace), d.table_id),
    "purge": lambda d, _down: (instant_key(d.purge_after), str(d.table_id)),
}
"""How each field of the dropped tables keys a table; its id keeps the key unique."""

EXPIRING_SORTS: dict[str, bool] = {"expires": False, "name": False}
"""The fields the expiring tables sort by: the soonest first, names from A."""

_EXPIRING_KEYS: dict[str, Callable[[TableRetention, bool], tuple[str, ...]]] = {
    "expires": lambda entry, _down: (
        instant_key(entry.expires_at),  # ty: ignore[invalid-argument-type]
        entry.ref.dotted(),
        str(entry.table_id),
    ),
    "name": lambda entry, _down: table_name_key(
        entry.ref.name, str(entry.ref.namespace), entry.table_id
    ),
}
"""How each field of the expiring tables keys a table; only a table that expires is listed."""


class _RollbackReason(LakanaError):
    """A failure of a rollback whose text this module worded itself.

    Only such a text becomes `Rollback.reason`, which a task's message quotes to whoever may
    read the run. Any other error's text stays in the worker's log: it may name a storage
    location.
    """


@contextlib.contextmanager
def _storage_errors_as_lakana(active: bool) -> Generator[None]:
    """Turn an object-storage `OSError` into a failure of the rollback with a worded reason.

    The rollback treats a raw `OSError` as a database failure (a driver raises one after a
    server-side cut); storage errors are `OSError`s too, and must not be mistaken for it.

    Parameters
    ----------
    active
        Convert only for a rollback; any other commit lets the error through unchanged.

    Yields
    ------
    None
        While the storage call runs.

    Raises
    ------
    _RollbackReason
        With `_STORAGE_FAILED` and the error's class name (never its text: it may name a path).
    OSError
        Unchanged, when `active` is false.
    """
    try:
        yield
    except OSError as exc:
        if not active:
            raise
        raise _RollbackReason(_STORAGE_FAILED.format(error=type(exc).__name__)) from exc


@contextlib.contextmanager
def _arrow_memory_returned() -> Generator[None]:
    """Hand the Arrow pool's freed pages back to the system once a write is over.

    pyarrow's default pool keeps the pages a large write freed; in a worker process, which
    its memory watchdog cannot end on its own, they would count against every later query.

    Yields
    ------
    None
        While the write runs; the pages are returned whether or not it succeeds.
    """
    try:
        yield
    finally:
        pa.default_memory_pool().release_unused()


def failed_snapshot_tag(run_id: uuid.UUID) -> str:
    """Name the tag that keeps the snapshot a run's failed check saw.

    Parameters
    ----------
    run_id
        The run whose check failed.

    Returns
    -------
    str
        ``lakana-check-failed-<run id>``.
    """
    return f"{FAILED_SNAPSHOT_TAG_PREFIX}{run_id}"


def _is_maintenance_update(update: TableUpdate) -> bool:
    """Tell whether a maintenance commit may carry an update.

    Parameters
    ----------
    update
        The update.

    Returns
    -------
    bool
        `True` for snapshot expiry and for removing a ref named like the tag of a failed check;
        no other ref, `main` included, is removed by maintenance.
    """
    return isinstance(update, RemoveSnapshotsUpdate) or (
        isinstance(update, RemoveSnapshotRefUpdate)
        and update.ref_name.startswith(FAILED_SNAPSHOT_TAG_PREFIX)
    )


def _refusal_before_lookup(update: TableUpdate) -> str | None:
    """Name the refusal of an update that no Iceberg commit may carry, if there is one.

    These updates change what Lakana relies on: the snapshots and tags that running
    tasks and failed checks still need, and the schemas and partition specs those snapshots
    refer to. The text depends on nothing in the table.

    Parameters
    ----------
    update
        The update.

    Returns
    -------
    str or None
        The refusal's text, or `None` for an update this check lets through.
    """
    if _is_maintenance_update(update):
        return _NO_SNAPSHOT_REMOVAL
    if isinstance(update, SetSnapshotRefUpdate) and update.ref_name.startswith(
        FAILED_SNAPSHOT_TAG_PREFIX
    ):
        return _NO_FAILED_TAG_CHANGE
    if isinstance(update, (RemoveSchemasUpdate, RemovePartitionSpecsUpdate)):
        return _NO_SCHEMA_OR_SPEC_REMOVAL
    return None


LAKANA_PROPERTY_PREFIX = LAKANA_PREFIX
"""Properties under this prefix are Lakana's own (`lakana.history-key`): no client sets one."""


def _reserved_property(keys: Iterable[str]) -> str | None:
    """Name the first `lakana.*` key among `keys`, if there is one.

    Parameters
    ----------
    keys
        Table property keys a caller asked to set or remove.

    Returns
    -------
    str or None
        The first reserved key in sorted order, or `None` when there is none.
    """
    return next((key for key in sorted(keys) if key.startswith(LAKANA_PROPERTY_PREFIX)), None)


def _reserved_property_in_commit(updates: Sequence[TableUpdate]) -> str | None:
    """Name the first `lakana.*` key that `updates` set or remove, if there is one.

    Parameters
    ----------
    updates
        A commit's updates.

    Returns
    -------
    str or None
        The reserved key, or `None` when the commit leaves every `lakana.*` property alone.
    """
    keys: list[str] = []
    for table_update in updates:
        if isinstance(table_update, SetPropertiesUpdate):
            keys.extend(table_update.updates)
        elif isinstance(table_update, RemovePropertiesUpdate):
            keys.extend(table_update.removals)
    return _reserved_property(keys)


_NAMES_AT_ONCE = 500
"""How many table names a page of a namespace's tables reads at a time, to keep the readable
ones."""

_MAX_LONG = 2**63 - 1
"""The largest snapshot id or sequence number: Iceberg stores both as a signed 64-bit long."""

MAX_STORED_COLUMNS_BYTES = 1024 * 1024
"""The most bytes the column list of a view or an external table takes, as stored (JSON).

The list is a value in the table's row, and describing a namespace's tables reads the row of each.
"""


def _check_stored_columns(ref: TableRef, stored: object, advice: str) -> None:
    """Refuse a column list that is too large for the row of its view or external table.

    Parameters
    ----------
    ref
        The view or external table.
    stored
        The column list, as the row stores it.
    advice
        What the caller can do about it: a sentence.

    Raises
    ------
    ValidationError
        If the list takes more than `MAX_STORED_COLUMNS_BYTES` as JSON.
    """
    if len(json.dumps(stored)) > MAX_STORED_COLUMNS_BYTES:
        raise ValidationError(
            f"The names and types of the columns of {ref.dotted()} take more than "
            f"{MAX_STORED_COLUMNS_BYTES:,} bytes. {advice}"
        )


def _snapshot_numbers_checked(
    format_version: int,
    *,
    snapshot_id: int,
    sequence_number: int | None,
    last: int,
    at_most: int,
    parented: bool = False,
) -> int:
    """Refuse a snapshot whose id or sequence number the Iceberg spec does not allow.

    Parameters
    ----------
    format_version
        The table's format version; from 2 on, sequence numbers must grow.
    snapshot_id
        The new snapshot's id.
    sequence_number
        Its sequence number; `None` counts as 0 on format v1 and is refused from v2 on, where
        pyiceberg would set the table's last sequence number back to 0.
    last
        The table's last sequence number before this snapshot.
    at_most
        The highest it may take: the table's last sequence number before the commit plus this
        snapshot's place among the snapshots the commit adds (1 for the first), as Iceberg's
        clients number them. It also keeps the number away from the 2^63-1 ceiling, after
        which no snapshot could be added.
    parented
        Whether the snapshot names a parent: on a format v2 or later table pyiceberg then refuses a
        sequence number not above `last` itself, with the text the commit already withholds
        from a writer without READ, so it is left to pyiceberg.

    Returns
    -------
    int
        The table's last sequence number after it.

    Raises
    ------
    ValidationError
        If the id or the sequence number lies outside 0 to 2^63-1, or if, on a format v2 or
        later table, the sequence number is missing, is not above `last` or is above `at_most` (the
        client built its commit on metadata that is out of date, or does not number snapshots
        as the Iceberg specification does). The messages leave the table's numbers out, which
        a writer without READ on the table may not see. Format v1 has no sequence numbers to
        compare.
    """
    sequence = sequence_number or 0
    if not (0 <= snapshot_id <= _MAX_LONG and 0 <= sequence <= _MAX_LONG):
        raise ValidationError(
            "A snapshot's id and sequence number must be between 0 and 2^63-1 (got id "
            f"{snapshot_id}, sequence number {sequence}); the Iceberg client that sent this "
            "commit does not follow the Iceberg spec. Commit again with a client that does."
        )
    if format_version >= 2 and sequence_number is None:
        raise ValidationError(
            "A snapshot on a format v2 or later table needs a sequence number: the table's last "
            "plus one per snapshot the commit adds; load the table again and commit again with a "
            "client that sets it."
        )
    pyiceberg_checks = format_version == 2 and parented
    if format_version >= 2 and not pyiceberg_checks and sequence <= last:
        raise ValidationError(
            f"A new snapshot's sequence number ({sequence}) must be above the table's last "
            "sequence number; load the table again and commit again."
        )
    if format_version >= 2 and sequence > at_most:
        raise ValidationError(
            f"A new snapshot's sequence number ({sequence}) must be at most the table's last "
            "sequence number plus one per snapshot the commit adds; load the table again and "
            "commit again."
        )
    return max(last, sequence)


def _layouts_added(update: TableUpdate) -> set[tuple[str, int]]:
    """Name the schema, partition spec or sort order that an update adds.

    Parameters
    ----------
    update
        The update.

    Returns
    -------
    set
        One ``(kind, id)`` pair, the kind being ``schema``, ``spec`` or ``order``; empty for
        any other update.
    """
    if isinstance(update, AddSchemaUpdate):
        return {("schema", update.schema_.schema_id)}
    if isinstance(update, AddPartitionSpecUpdate):
        return {("spec", update.spec.spec_id)}
    if isinstance(update, AddSortOrderUpdate):
        return {("order", update.sort_order.order_id)}
    return set()


def _layout_switch(update: TableUpdate) -> tuple[str, int] | None:
    """Name the schema, partition spec or sort order that an update makes current.

    Parameters
    ----------
    update
        The update.

    Returns
    -------
    tuple or None
        The ``(kind, id)`` pair, in the form `_layouts_added` gives; an id of ``-1`` means the
        last one added. `None` for any other update.
    """
    if isinstance(update, SetCurrentSchemaUpdate):
        return ("schema", update.schema_id)
    if isinstance(update, SetDefaultSpecUpdate):
        return ("spec", update.spec_id)
    if isinstance(update, SetDefaultSortOrderUpdate):
        return ("order", update.sort_order_id)
    return None


def _bound_to_own_asset(p: PrincipalRef, ref: TableRef) -> bool:
    """Tell whether `p` is a task attempt's bound token and `ref` is that task's own asset.

    The names are compared as dotted strings, which a legacy name with a dot inside one of its
    parts could make equal for two tables; `WRITE_TABLE`, authorized first, compares the parts
    and refuses the other table.

    Parameters
    ----------
    p
        The acting principal.
    ref
        The table.

    Returns
    -------
    bool
        `True` only for a bound token on its own asset.
    """
    scope = p.task_scope
    bound = None if scope is None else scope.bound
    return bound is not None and bound.asset == ref.dotted()


@dataclass(frozen=True)
class Rollback:
    """What `CatalogService.roll_back` did.

    Parameters
    ----------
    outcome
        What happened to the table.
    reason
        For `RollbackOutcome.FAILED`, why the table could not be set back; otherwise `None`.
    """

    outcome: RollbackOutcome
    reason: str | None = None


_COMMIT_ACTIONS = frozenset({Action.WRITE_TABLE, Action.MAINTAIN_TABLE})
"""The actions `commit_table` may authorize a commit under."""


@dataclass(frozen=True)
class _PreparedTable:
    """A new managed table, authorized and validated, with nothing written yet.

    Parameters
    ----------
    ref
        Where the table will live.
    table_id
        Its id, which is also its Iceberg ``table-uuid``.
    namespace_id
        The owning namespace's id.
    environment_id
        The owning environment's id.
    location
        Its id-suffixed location.
    resolved
        The environment's resolved storage.
    metadata
        Its initial metadata.
    """

    ref: TableRef
    table_id: uuid.UUID
    namespace_id: uuid.UUID
    environment_id: uuid.UUID
    location: str
    resolved: ResolvedStorage
    metadata: TableMetadata


def _not_an_artifact_source(name: str) -> str:
    """Phrase the refusal of a version named for something that is not an artifact source.

    Parameters
    ----------
    name
        The dotted name the caller attached a version to.

    Returns
    -------
    str
        The message.
    """
    return f"source_version names {name}, which is not an artifact among the sources."


def _tracking_detail(p: PrincipalRef, guard_as: WriteOperation | None) -> dict[str, object] | None:
    """Name, in a write's `TABLE_WRITE`, the model commit and its attempt that made it.

    Parameters
    ----------
    p
        The writer.
    guard_as
        The operation the write is judged as (`write_batches`).

    Returns
    -------
    dict or None
        ``reason: model_tracking`` and the attempt's ``task_run_id`` for the model commit's
        write of a model's params or metrics; `None` for every other write.
    """
    if guard_as is not WriteOperation.MODEL_TRACKING:
        return None
    context = p.run_context
    return {
        "reason": WriteOperation.MODEL_TRACKING.value,
        "task_run_id": None if context is None else str(context.task_run_id),
    }


def _naming_a_damaged_table(
    method: Callable[Concatenate[CatalogService, PrincipalRef, TableRef, _P], _R],
) -> Callable[Concatenate[CatalogService, PrincipalRef, TableRef, _P], _R]:
    """Let a method that reads a table's manifests say which table has a damaged one.

    The method authorizes its caller before it reads the storage, so only somebody who may do what
    was asked learns it. The answer names the table as the caller did, and no path.

    Parameters
    ----------
    method
        A method of `CatalogService` on one table.

    Returns
    -------
    callable
        The method, raising `UnsupportedTableError` (`MANIFEST_LENGTH`) for a
        `ManifestLengthError`.
    """

    @wraps(method)
    def named(
        self: CatalogService, p: PrincipalRef, ref: TableRef, *args: _P.args, **kwargs: _P.kwargs
    ) -> _R:
        try:
            return method(self, p, ref, *args, **kwargs)
        except ManifestLengthError as exc:
            message = MANIFEST_LENGTH.format(table=repr(ref.dotted()))
            raise UnsupportedTableError(message) from exc

    return named


class _CompactedMeanwhileError(ConflictError):
    """A write lost its commit to a compaction: nothing but the files changed under it."""


def _again_after_a_compaction(
    method: Callable[Concatenate[CatalogService, PrincipalRef, TableRef, _P], _R],
) -> Callable[Concatenate[CatalogService, PrincipalRef, TableRef, _P], _R]:
    """Let a write that lost its commit to a compaction run once more, from the start.

    A compaction must never make a load fail. The write has deleted its files when the error
    arrives here, and everything it is given stays usable.

    Parameters
    ----------
    method
        A write of `CatalogService` into one table.

    Returns
    -------
    callable
        The method. A second loss is an ordinary `ConflictError`.
    """

    @wraps(method)
    def again(
        self: CatalogService, p: PrincipalRef, ref: TableRef, *args: _P.args, **kwargs: _P.kwargs
    ) -> _R:
        try:
            return method(self, p, ref, *args, **kwargs)
        except _CompactedMeanwhileError:
            self._guard.forget_result()
        try:
            return method(self, p, ref, *args, **kwargs)
        except _CompactedMeanwhileError as exc:
            raise ConflictError(str(exc)) from exc

    return again


class CatalogService:
    """Domain operations over the catalog.

    Parameters
    ----------
    session
        Database session. Each method commits internally on success, so the
        caller does not own the transaction: a `CatalogService` call is a
        complete unit of work by itself, not one step of a larger one the
        caller assembles.
    storage
        Resolver used to reach an environment's storage.
    authz
        Authorization service consulted before every operation.
    undo_days
        `LAKANA_TABLES__UNDO_DAYS`: how many days a dropped managed table keeps its files and
        can be restored (`undrop_table`). 0 makes every drop due at the next sweep.
    expiry_warning_days
        `LAKANA_TABLES__EXPIRY_WARNING_DAYS`: a table that expires within this many days is
        described as expiring soon; 0 never describes one so.
    view_audit
        `LAKANA_AUDIT__VIEW*`: whether and how often seeing the readers of a table is recorded
        as `ACTIVITY_VIEWED`. `None` (the default) is the settings' default: on, with a window
        of 60 minutes.
    main_language
        `LAKANA_MAIN_LANGUAGE`: the language of the texts of a table whose project declares none.
    """

    def __init__(
        self,
        session: Session,
        storage: StorageResolver,
        authz: AuthorizationService,
        *,
        undo_days: int = DEFAULT_UNDO_DAYS,
        expiry_warning_days: int = DEFAULT_EXPIRY_WARNING_DAYS,
        view_audit: ViewAuditConfig | None = None,
        main_language: str = DEFAULT_MAIN_LANGUAGE,
    ) -> None:
        self._session = session
        self._main_language = main_language
        self._storage = storage
        self._authz = authz
        self._undo_days = undo_days
        self._expiry_warning_days = expiry_warning_days
        self._view_audit = view_audit or ViewAuditConfig()
        self._guard = ProtectedWriteGuard(session, authz)
        self._commit_sent = False
        self._track_writes()

    @property
    def engine_version(self) -> str | None:
        """Give the version of the query engine whose result this service writes.

        For the summaries of its snapshots, and for the run that the write belongs to. Set by the
        worker, once its query process has said it.

        Returns
        -------
        str or None
            The version; `None` for rows that no query computed.
        """
        return self._guard.engine_version

    @engine_version.setter
    def engine_version(self, version: str | None) -> None:
        """Say which query engine computes the rows this service writes.

        Parameters
        ----------
        version
            Its version, or `None`.
        """
        self._guard.engine_version = version

    def create_environment(
        self,
        p: PrincipalRef,
        *,
        name: str,
        storage: StorageConfig,
        is_protected: bool = False,
        properties: Mapping[str, str] | None = None,
    ) -> Environment:
        """Create an environment.

        Parameters
        ----------
        p
            The acting principal.
        name
            Unique environment name, used as the Iceberg REST path prefix.
        storage
            Where this environment's data lives.
        is_protected
            Whether deleting this environment and changing its storage are
            refused, as they are in production, until cleared via
            `set_environment_protection`.
        properties
            Free-form metadata.

        Returns
        -------
        Environment
            The created environment. The three top-level namespaces
            `bronze`, `silver`, and `gold` are created in the same
            transaction — see `create_table`'s naming enforcement, which
            this makes usable with zero setup.

        Raises
        ------
        AlreadyExistsError
            If an environment with that name already exists, also a deleted one whose files
            are kept (`NAME_HELD_MESSAGE` names the restore and the early purge).
        ValidationError
            If the name is ``instance`` in any case, contains a ``.``, is longer than 255
            characters or has blanks at either end (`check_environment_name`; the access file
            could not write it), or if the storage root is in another scheme than
            `storage.scheme`, aliases such as
            ``s3a`` mapped (`check_root_scheme`; the message names both schemes and a root to
            use), not written canonically (`check_storage_root`; the message
            names the spelling to use), or it lies at or inside another environment's
            ``managed/``, ``raw/``, ``artifacts/`` or ``_artifacts/``, deleted environments
            included, or one of its own such directories holds another environment's root
            (`refuse_root_clash`; the message names that environment and a root to use). A
            shared root and one nested elsewhere in another root are accepted.
        PermissionDenied
            If the principal may not manage environments.

        Notes
        -----
        Authorized at instance scope, not against the not-yet-existing
        environment's own name: an environment-scoped
        `MANAGE_ENVIRONMENT` grant for a name that doesn't exist yet used to
        let its holder pre-emptively create — and so control the storage
        root of — an environment nobody meant to delegate to them.
        StepUpRequired
            In a browser session whose last passkey touch is older than 15 minutes.
        """
        self._authz.authorize(p, Action.MANAGE_ENVIRONMENT, Securable.instance_scope())
        require_step_up(p)
        check_environment_name(name)
        check_root_scheme(storage.root, storage.scheme)
        check_storage_root(storage.root)
        existing = self._session.execute(
            select(Environment).where(Environment.name == name)
        ).scalar_one_or_none()
        if existing is not None and existing.deleted_at is not None:
            assert existing.purge_after is not None  # nosec B101 -- set with deleted_at
            raise AlreadyExistsError(
                fill_message(
                    NAME_HELD_MESSAGE,
                    name=name,
                    purge_after=existing.purge_after.isoformat(timespec="seconds"),
                )
            )
        if existing is not None:
            raise AlreadyExistsError(f"Environment {name!r} already exists.")
        refuse_root_clash(self._session, storage.root, name)
        env = Environment(
            id=uuid.uuid4(),
            name=name,
            storage_root=storage.root,
            storage_options=dict(storage.options),
            is_protected=is_protected,
            properties=dict(properties or {}),
        )
        self._session.add(env)
        # The scaffold commits with the environment: an environment
        # exists with all three layers or not at all. `MANAGE_ENVIRONMENT` at
        # instance scope, checked above, covers it; there is no separate
        # `CREATE_NAMESPACE` check that could fail after the environment row.
        for layer in ("bronze", "silver", "gold"):
            self._session.add(
                Namespace(
                    id=uuid.uuid4(),
                    environment_id=env.id,
                    path=NamespacePath.from_parts([layer]).joined(),
                    properties={},
                )
            )
        AuditService(self._session).record(
            p.id,
            AuditEventType.ENVIRONMENT_CREATED,
            securable=Securable.environment_scope(name),
            detail={"storage_root": storage.root, "is_protected": is_protected},
        )
        self._session.commit()
        return env

    def get_environment(self, p: PrincipalRef, name: str) -> Environment:
        """Fetch an environment by name.

        Parameters
        ----------
        p
            The acting principal.
        name
            Environment name.

        Returns
        -------
        Environment
            The environment.

        Raises
        ------
        NotFoundError
            If no environment has that name, also when it is deleted; the message names the
            restore when `p` may make it (`DELETED_HINT_MESSAGE`).
        PermissionDenied
            If the principal may not read environments.
        """
        self._authz.authorize(p, Action.READ_ENVIRONMENT, Securable.environment_scope(name))
        return self._find_environment(name, p)

    def _readable_environments(self, p: PrincipalRef, envs: list[Environment]) -> list[Environment]:
        """Keep the environments `p` may read, asking the authorization service once.

        Parameters
        ----------
        p
            The acting principal.
        envs
            The candidates, in the order to keep.

        Returns
        -------
        list of Environment
            Those `permits` allows `READ_ENVIRONMENT` on.
        """
        answers = permits_each(
            self._authz,
            p,
            [(Action.READ_ENVIRONMENT, Securable.environment_scope(e.name)) for e in envs],
        )
        return [env for env, allowed in zip(envs, answers, strict=True) if allowed]

    def list_environments(self, p: PrincipalRef) -> list[Environment]:
        """List every environment `p` may read.

        Parameters
        ----------
        p
            The acting principal.

        Returns
        -------
        list of Environment
            Every environment `p` may read, in creation order: all of them
            for an instance-scoped grant, only its own for a task token,
            none for a principal with no grants.

        Notes
        -----
        Filtered through `permits`, not `authorize`, and in one batch
        (`permits_each`), so the statements do not grow with the environments. A hidden
        environment is not a denied action and writes no audit event.
        """
        rows = self._session.execute(
            select(Environment).where(LIVE_ENVIRONMENT).order_by(Environment.created_at)
        )
        return self._readable_environments(p, list(rows.scalars()))

    def delete_environment(self, p: PrincipalRef, name: str, *, purge: bool = False) -> Environment:
        """Delete an environment: its tables become tombstones for the undo period.

        In one transaction under the environment's row lock
        (`lakana_core.catalog.environment_deletion.delete_rows`): every managed table is dropped
        through the drop path (``reason: environment_deleted``), so its files stay until
        ``purge_after`` (now plus `undo_days`) and the grants, row filters and column masks
        bound to it are revoked onto its tombstone; views and external tables are dropped
        likewise and leave no tombstone (external files are never deleted); what is still bound
        to the environment is revoked and listed on the row, and task tokens scoped to it are
        revoked. The row is then marked deleted: hidden from every lookup by name, its name
        still taken, and kept with the storage settings the location sweep needs to delete the
        files once ``purge_after`` has passed. `restore_environment` undoes it until then; the
        sweep deletes the row after the last file.

        Deletion is authorized on its own behalf, against ``MANAGE_ENVIRONMENT``: it must not be
        satisfiable merely by borrowing the weaker ``READ_ENVIRONMENT`` check that
        :meth:`get_environment` performs.

        A protected environment (`Environment.is_protected`) refuses deletion outright.

        With `purge`, a browser session needs a fresh passkey touch (`require_step_up`), checked
        right after the authorization and before the row is locked or read, so a stale session
        changes and learns nothing; the purge cannot be undone. A token is never asked, and a
        deletion without `purge` is undone with `restore_environment`, so it asks no session.

        An environment that still has a deployed repository refuses deletion: a run start locks
        the deployment pointer and then the environment row, and a deletion locks the row
        first, so the two could deadlock. The environment row is locked first (and re-read, so
        protection is checked on the locked row, never a stale copy), then the pointers are
        looked at without locking, which removes the cycle; undeploy first.

        Parameters
        ----------
        p
            The acting principal.
        name
            Environment name.
        purge
            Make everything due now: the next sweep deletes the files and then the row, and the
            environment cannot be restored. On an environment that is already deleted, this is
            all the call does, to it and to every tombstone it has.

        Returns
        -------
        Environment
            The deleted environment, with its ``purge_after``.

        Raises
        ------
        NotFoundError
            If no environment has that name (also when a concurrent delete wins the row lock),
            or it is already deleted and `purge` is false.
        ValidationError
            If the environment is protected.
        ConflictError
            If a repository is still deployed to the environment; the message names them.
        PermissionDenied
            If the principal may not manage environments, or a row filter or column mask in the
            environment applies to it and it is not an instance administrator.
        StepUpRequired
            If `purge` is set and a browser session's last passkey touch is not fresh.
        """
        self._authz.authorize(p, Action.MANAGE_ENVIRONMENT, Securable.environment_scope(name))
        if purge:
            require_step_up(p)
        env = self._lock_environment_row(name)
        if env is None:
            self._session.rollback()
            raise NotFoundError(f"No environment named {name!r}.")
        now = db_now(self._session)
        if env.deleted_at is not None:
            if not purge:
                message = self._missing_environment_message(p, env)
                self._session.rollback()
                raise NotFoundError(message)
            detail = purge_early(self._session, env, now=now)
        else:
            if env.is_protected:
                self._session.rollback()
                raise ValidationError(f"Environment {name!r} is protected.")
            deployed = self._session.scalars(
                select(Repository.name)
                .join(EnvironmentDeployment, EnvironmentDeployment.repository_id == Repository.id)
                .where(EnvironmentDeployment.environment_id == env.id)
                .order_by(Repository.name)
            ).all()
            if deployed:
                self._session.rollback()
                raise ConflictError(
                    f"Environment {name!r} still has deployed repositories: "
                    f"{', '.join(deployed)}. Undeploy each first (`lakana undeploy REPO --env "
                    f"{command_word(name)}`)."
                )
            refuse_deleting_own_policies(self._session, self._authz, p, name, env.id)
            purge_after = now if purge else now + timedelta(days=self._undo_days)
            detail, revoked = delete_rows(
                self._session, p, env, now=now, purge_after=purge_after, purge=purge
            )
            refuse_deleting_own_policies(self._session, self._authz, p, name, revoked)
        AuditService(self._session).record(
            p.id,
            AuditEventType.ENVIRONMENT_DELETED,
            securable=Securable.environment_scope(name),
            detail=detail,
        )
        self._session.commit()
        return env

    def restore_environment(self, p: PrincipalRef, name: str) -> Environment:
        """Undo the deletion of an environment within its undo period.

        Under the environment's row lock and the lock of every tombstone the deletion made
        (`lakana_core.catalog.environment_deletion.restore_rows`): the tables it dropped come
        back with the same ids and metadata, with exactly the grants, row filters and column
        masks it revoked, and the row is no longer deleted. A table dropped before the deletion
        stays a tombstone, which `undrop_table` restores afterwards. One `TABLE_UNDROPPED` per
        table and one `ENVIRONMENT_RESTORED` record it.

        Parameters
        ----------
        p
            The acting principal; needs ``MANAGE_ENVIRONMENT``, the right of the deletion.
        name
            Environment name.

        Returns
        -------
        Environment
            The restored environment.

        Raises
        ------
        NotFoundError
            If no environment of that name exists, deleted or not (`NO_DELETED_MESSAGE`).
        ConflictError
            If it is not deleted (`NOT_DELETED_MESSAGE`), its undo period has ended, the sweep
            has started deleting one of its tables' files, or a table's metadata file is gone.
        PermissionDenied
            If the principal may not manage environments.
        """
        self._authz.authorize(p, Action.MANAGE_ENVIRONMENT, Securable.environment_scope(name))
        env = self._lock_environment_row(name)
        if env is None:
            self._session.rollback()
            raise NotFoundError(NO_DELETED_MESSAGE.format(name=name))
        if env.deleted_at is None:
            self._session.rollback()
            raise ConflictError(NOT_DELETED_MESSAGE.format(name=name))
        resolved = self._storage.for_environment(name, include_deleted=True)

        def file_exists(location: str) -> bool:
            """Say whether a metadata file is still in the environment's storage.

            Parameters
            ----------
            location
                The metadata location.

            Returns
            -------
            bool
                Whether it exists.
            """
            return bool(resolved.file_io.new_input(location).exists())

        try:
            detail = restore_rows(
                self._session, p, env, now=db_now(self._session), file_exists=file_exists
            )
        except ConflictError:
            self._session.rollback()
            raise
        AuditService(self._session).record(
            p.id,
            AuditEventType.ENVIRONMENT_RESTORED,
            securable=Securable.environment_scope(name),
            detail=detail,
        )
        self._session.commit()
        return env

    def purge_environment_rows(self, p: PrincipalRef, name: str) -> int:
        """Remove a deleted environment whose storage cannot be resolved, rows only.

        The location sweep skips an environment whose storage cannot be resolved (a root in a
        scheme Lakana cannot read, such as ``local://`` or ``memory://``, or an fsspec chain),
        so its row and its name would stay for ever. Only the stored root decides
        (`root_never_resolves`): a storage secret that cannot be used is a setting to fix, and
        its storage may hold every file; a chained root is refused, because releases before
        0.18.0 wrote files to the part before ``::``. This deletes the row and what the sweep
        would have removed with it (`lakana_core.catalog.environment_deletion.purge_rows`),
        under the row's lock, and touches no file. An environment whose storage resolves keeps
        its undo period and its file purge.

        Parameters
        ----------
        p
            The acting principal; needs ``MANAGE_ENVIRONMENT`` on the instance.
        name
            Environment name.

        Returns
        -------
        int
            How many location records went with the row.

        Raises
        ------
        NotFoundError
            If no environment has that name (`ROWS_PURGE_MISSING_MESSAGE`).
        ConflictError
            If it is not deleted (`ROWS_PURGE_NOT_DELETED_MESSAGE`), its root is an fsspec chain
            whose first part older releases wrote to (`ROWS_PURGE_CHAINED_MESSAGE`), or its root
            can be resolved (`ROWS_PURGE_REACHABLE_MESSAGE`), whatever its secret or options say.
        PermissionDenied
            If the principal may not manage environments on the instance.
        StepUpRequired
            If a browser session's last passkey touch is not fresh: the purge cannot be undone.
        """
        self._authz.authorize(p, Action.MANAGE_ENVIRONMENT, Securable.instance_scope())
        require_step_up(p)
        env = self._lock_environment_row(name)
        if env is None:
            self._session.rollback()
            raise NotFoundError(ROWS_PURGE_MISSING_MESSAGE.format(name=name))
        if env.deleted_at is None or env.purge_after is None:
            self._session.rollback()
            raise ConflictError(fill_message(ROWS_PURGE_NOT_DELETED_MESSAGE, name=name))
        # Decided on the stored root alone: a secret, a key or an option can be fixed, and the
        # files behind them may all be there, so only a root no release could open counts.
        if FSSPEC_CHAIN in env.storage_root:
            before = env.storage_root.split(FSSPEC_CHAIN, 1)[0]
            self._session.rollback()
            raise ConflictError(
                ROWS_PURGE_CHAINED_MESSAGE.format(name=name, root=env.storage_root, before=before)
            )
        if not root_never_resolves(env.storage_root):
            until = env.purge_after.astimezone(UTC).strftime("%Y-%m-%d %H:%M")
            self._session.rollback()
            raise ConflictError(
                fill_message(ROWS_PURGE_REACHABLE_MESSAGE, name=name, purge_after=until)
            )
        forgotten = purge_rows(self._session, p, env, now=db_now(self._session))
        self._session.commit()
        return forgotten

    def list_deleted_environments(self, p: PrincipalRef) -> list[Environment]:
        """List the deleted environments `p` may read, whose files are not deleted yet.

        Parameters
        ----------
        p
            The acting principal.

        Returns
        -------
        list of Environment
            Oldest deletion first, each with its ``deleted_at`` and ``purge_after``. Filtered
            through `permits` as `list_environments` is.
        """
        rows = self._session.execute(
            select(Environment)
            .where(Environment.deleted_at.is_not(None))
            .order_by(Environment.deleted_at, Environment.name)
        )
        return self._readable_environments(p, list(rows.scalars()))

    def list_raw(
        self,
        p: PrincipalRef,
        environment: str,
        *,
        path: str = RAW_PREFIX,
        cursor: str | None = None,
        limit: int = LIST_LIMIT_DEFAULT,
    ) -> RawPage:
        """List one page of a folder under `raw/`, to choose an external table's location.

        Reads one level of one folder and one page of it (`Storage.list_children_page`), in key
        order; the rules are `lakana_core.catalog.raw_browse`'s.

        Parameters
        ----------
        p
            The reader; needs `CREATE_TABLE` on some namespace of the environment.
        environment
            The environment's name.
        path
            The folder: ``"raw"`` or a folder below it (`parse_raw_folder`).
        cursor
            A previous page's `next_cursor`.
        limit
            Most entries, 1 to `LIST_LIMIT_MAX`.

        Returns
        -------
        RawPage
            The folder, its entries and the next page's cursor.

        Raises
        ------
        ValidationError
            For a path outside `raw/`, a limit out of range or a cursor of another list.
        PermissionDenied
            If `p` may register an external table in no existing namespace of the environment
            (`BROWSE_REFUSED`); nothing is read from storage.
        NotFoundError
            If the environment does not exist.
        StorageRefusedError
            If the storage refused the environment's credentials.
        StorageUnavailableError
            If the storage did not answer.
        AuditUnavailableError
            If the `ACTIVITY_VIEWED` row could not be written; nothing is returned.
        """
        folder = parse_raw_folder(path)
        check_list_limit(limit)
        after = decode_raw_cursor(cursor, folder) if cursor is not None else None
        if not may_browse_raw(self._session, self._authz, p, environment):
            # The refusal is recorded (`AUTHORIZATION_DENIED`) when the environment-wide right is
            # missing too; a holder of it in an environment without a namespace, or a task token
            # whose declared namespaces do not exist, may register nowhere and is refused all the
            # same.
            self._authz.authorize(p, Action.CREATE_TABLE, Securable.environment_scope(environment))
            self._find_environment(environment)
            raise PermissionDenied(BROWSE_REFUSED.format(environment=shown(environment)))
        env = self._find_environment(environment)
        claims = external_claims(self._session, env.id)
        resolved = self._storage.for_environment(environment)
        resolved.confine_to_root(f"{resolved.config.root.rstrip('/')}/{folder}")
        children = read_children(resolved.storage, environment, folder, after, limit + 1)
        more = len(children) > limit
        children = children[:limit]
        items = raw_entries(self._authz, p, environment, folder, children, claims)
        record_view(
            sessions_like(self._session),
            p,
            View.RAW_FILES,
            Securable.environment_scope(environment),
            {"path": folder},
            ViewDetail(
                filters={"path": folder}, rows_shown=len(items), others_shown=0, distinct_others=0
            ),
            config=self._view_audit,
        )
        next_cursor = encode_raw_cursor(children[-1].key) if more else None
        return RawPage(path=folder, items=items, next_cursor=next_cursor)

    def environment_usage(self, p: PrincipalRef, name: str) -> EnvironmentUsage:
        """Report how much storage an environment uses, from the catalog database alone.

        Reads nothing from object storage (`lakana_core.catalog.usage`): the sizes of managed
        tables are those the worker's housekeeping measured.

        Parameters
        ----------
        p
            The acting principal; needs ``MANAGE_ENVIRONMENT`` on the environment, because the
            figures cover tables and dropped tables the caller may not be allowed to see.
        name
            Environment name.

        Returns
        -------
        EnvironmentUsage
            Its tables, dropped tables, artifacts and code archives.

        Raises
        ------
        PermissionDenied
            If the principal may not manage the environment.
        NotFoundError
            If no environment has that name, or it is deleted.
        """
        self._authz.authorize(p, Action.MANAGE_ENVIRONMENT, Securable.environment_scope(name))
        return environment_usage(self._session, self._find_environment(name, p))

    def find_orphaned_locations(
        self, p: PrincipalRef, name: str, *, older_than_days: int = DEFAULT_OLDER_THAN_DAYS
    ) -> OrphanedLocations:
        """List the table directories under an environment's ``managed/`` that no record names.

        Directories older releases left behind (`lakana_core.catalog.orphaned_locations`).
        Deletes nothing and records no audit event. A deleted environment is accepted: its
        leftovers are what this is for.

        Parameters
        ----------
        p
            The acting principal; needs ``MANAGE_ENVIRONMENT`` on the instance, because the walk
            sees the files of every environment that shares the storage root.
        name
            Environment name, deleted or not.
        older_than_days
            A directory whose newest file is younger is listed as recent.

        Returns
        -------
        OrphanedLocations
            The directories, oldest found first; ``complete`` is false when the time limit
            stopped the walk.

        Raises
        ------
        PermissionDenied
            If the principal may not manage environments on the instance.
        ValidationError
            If `older_than_days` is not 1 to 3650.
        NotFoundError
            If no environment has that name.
        StorageRefusedError
            If the storage refused the environment's credentials (`_orphaned`).
        StorageUnavailableError
            If the storage did not answer.
        """
        self._authz.authorize(p, Action.MANAGE_ENVIRONMENT, Securable.instance_scope())
        return self._orphaned(name, older_than_days, find_orphaned_locations)

    def delete_orphaned_locations(
        self, p: PrincipalRef, name: str, *, older_than_days: int = DEFAULT_OLDER_THAN_DAYS
    ) -> OrphanedLocations:
        """Delete the table directories without a record whose newest file is old enough.

        Each one is checked again, reserved with a record, and purged under that record's lock
        as the location sweep purges (`lakana_core.catalog.orphaned_locations`). One
        `ORPHANED_LOCATIONS_DELETED` event records the call, also when nothing was deleted.

        The files cannot be restored, so a browser session needs a fresh passkey touch
        (`require_step_up`), checked right after the authorization and before storage is
        walked, as the purge of a deleted environment asks; a token is never asked.

        Parameters
        ----------
        p
            The acting principal; needs ``MANAGE_ENVIRONMENT`` on the instance.
        name
            Environment name, deleted or not.
        older_than_days
            Only directories whose newest file is older are deleted.

        Returns
        -------
        OrphanedLocations
            Each directory, deleted or with the reason it was kept; ``complete`` is false when
            the time limit stopped the call, and the next call continues.

        Raises
        ------
        PermissionDenied
            If the principal may not manage environments on the instance.
        ValidationError
            If `older_than_days` is not 1 to 3650.
        NotFoundError
            If no environment has that name.
        StorageRefusedError, StorageUnavailableError
            If the storage refused the credentials or did not answer during the walk, which
            comes before any deletion; nothing was deleted.
        StepUpRequired
            If a browser session's last passkey touch is not fresh; nothing was read or deleted.
        """
        self._authz.authorize(p, Action.MANAGE_ENVIRONMENT, Securable.instance_scope())
        require_step_up(p)
        report = self._orphaned(name, older_than_days, delete_orphaned_locations)
        deleted = [entry for entry in report.locations if entry.deleted]
        AuditService(self._session).record(
            p.id,
            AuditEventType.ORPHANED_LOCATIONS_DELETED,
            securable=Securable.environment_scope(name),
            detail={
                "environment": name,
                "older_than_days": older_than_days,
                "count": len(deleted),
                "files": sum(entry.files_deleted for entry in report.locations),
                "bytes": sum(entry.bytes_deleted for entry in report.locations),
                "locations": [entry.location for entry in deleted[:AUDITED_LOCATIONS]],
                "more_locations": max(0, len(deleted) - AUDITED_LOCATIONS),
                "kept": len(report.locations) - len(deleted),
                "complete": report.complete,
            },
        )
        self._session.commit()
        return report

    def _orphaned(
        self,
        name: str,
        older_than_days: int,
        work: Callable[..., OrphanedLocations],
    ) -> OrphanedLocations:
        """Check the age, find the environment, and run a listing or a deletion.

        The caller has authorized the principal first.

        Parameters
        ----------
        name
            Environment name, deleted or not.
        older_than_days
            The age asked for.
        work
            `find_orphaned_locations` or `delete_orphaned_locations`.

        Returns
        -------
        OrphanedLocations
            What `work` returned.

        Raises
        ------
        StorageRefusedError
            If the storage refused the environment's credentials while the directories were
            walked (`ORPHANED_STORAGE_REFUSED`, log code `storage_refused`).
        StorageUnavailableError
            If the storage did not answer while the directories were walked
            (`ORPHANED_STORAGE_UNREACHABLE`, log code `storage_unreachable`). The walk comes
            before any deletion, so nothing was deleted either way, and the log line has the
            error's class, never its text, which can name a host or a path.
        Exception
            Any other error (a missing file, for one), as it was raised (`storage_failure`).
        """
        check_days(older_than_days, "older_than_days")
        environment = target(self._session, name)
        resolved = self._storage.for_environment(name, include_deleted=True)
        now = db_now(self._session)
        self._session.rollback()
        try:
            return work(
                self._session,
                resolved.storage,
                environment=environment,
                now=now,
                older_than_days=older_than_days,
            )
        except Exception as exc:
            failure = storage_failure(exc)
            if failure is None:
                raise
            self._session.rollback()
            refused = failure == "refused"
            code = LogEvent.STORAGE_REFUSED if refused else LogEvent.STORAGE_UNREACHABLE
            logger.warning(
                "The storage of environment %s %s while its orphaned locations were walked (%s).",
                shown(name),
                "refused access" if refused else "could not be reached",
                type(exc).__name__,
                extra=log_event(code),
            )
            if refused:
                raise StorageRefusedError(
                    ORPHANED_STORAGE_REFUSED.format(environment=shown(name))
                ) from None
            raise StorageUnavailableError(
                ORPHANED_STORAGE_UNREACHABLE.format(environment=shown(name))
            ) from None

    def _lock_environment_row(self, name: str) -> Environment | None:
        """Lock an environment's row by name, deleted or not, and read it again.

        Parameters
        ----------
        name
            The environment's name.

        Returns
        -------
        Environment or None
            The locked row; `None` when no row has the name.
        """
        return self._session.execute(
            select(Environment)
            .where(Environment.name == name)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()

    def _lock_live_environment(self, name: str) -> Environment:
        """Lock an environment's row for a change of its settings, on SQLite too.

        ``FOR UPDATE`` makes the creation of a policy there wait on Postgres. SQLite ignores it;
        the no-op `UPDATE` of `lock_row` takes its write lock.

        Parameters
        ----------
        name
            The environment's name.

        Returns
        -------
        Environment
            The row as it is under the lock.

        Raises
        ------
        NotFoundError
            If no environment has that name, or it is deleted.
        """
        found = self._lock_environment_row(name)
        if found is not None:
            lock_row(self._session, Environment, found.id)
        return self._find_environment(name)

    def _missing_environment_message(self, p: PrincipalRef | None, env: Environment) -> str:
        """Word the `NotFoundError` of a deleted environment.

        Parameters
        ----------
        p
            The caller, when known.
        env
            The deleted environment.

        Returns
        -------
        str
            `DELETED_HINT_MESSAGE` for a deleted environment the caller may restore; otherwise
            the message of a missing one, so the deletion is not disclosed.
        """
        if (
            env.purge_after is None
            or p is None
            or not self._authz.permits(
                p, Action.MANAGE_ENVIRONMENT, Securable.environment_scope(env.name)
            )
        ):
            return f"No environment named {env.name!r}."
        return fill_message(
            DELETED_HINT_MESSAGE,
            name=env.name,
            purge_after=env.purge_after.isoformat(timespec="seconds"),
        )

    def update_environment_storage(
        self,
        p: PrincipalRef,
        name: str,
        *,
        options: Mapping[str, str] | None = None,
        secret_ref: str | None = None,
    ) -> Environment:
        """Update an environment's storage options and/or secret reference.

        Resolves the create-environment/create-secret ordering problem: a
        secret must reference an already-existing environment, so an
        environment needing secret-backed storage is created first (with
        `storage_secret_ref` left unset), then its secret is created, then
        this method attaches the reference.

        `options`/`secret_ref` are each "leave unchanged" when `None`, not
        "clear this field" — there is no way to un-set `storage_secret_ref`
        back to `None` through this method.

        Parameters
        ----------
        p
            The acting principal.
        name
            Environment name.
        options
            Replaces `storage_options` entirely if given.
        secret_ref
            Replaces `storage_secret_ref` if given.

        Returns
        -------
        Environment
            The updated environment.

        Raises
        ------
        NotFoundError
            If no environment has that name.
        ValidationError
            If the environment is protected.
        PermissionDenied
            If the principal may not manage environments, or may not manage
            secrets in this one when `secret_ref` is given.
        SecretBindingRefused
            (A `PermissionDenied`.) If `options` would change the options of
            an environment that has a storage secret and the principal may not
            manage secrets in it: the options decide where the secret is
            presented. Unchanged options need no extra right. The refusal is
            audited as `AUTHORIZATION_DENIED`.

        Notes
        -----
        `MANAGE_ENVIRONMENT` is checked at instance scope, not against this
        environment's own name: an environment-scoped
        grant used to be enough to repoint an environment's storage root at
        an attacker-controlled location, which is exactly the privilege a
        merely-environment-scoped principal must not have. `MANAGE_SECRET`
        stays environment-scoped, unchanged.
        StepUpRequired
            In a browser session whose last passkey touch is older than 15 minutes.
        """
        self._authz.authorize(p, Action.MANAGE_ENVIRONMENT, Securable.instance_scope())
        require_step_up(p)
        if secret_ref is not None:
            self._authz.authorize(p, Action.MANAGE_SECRET, Securable.environment_scope(name))
        env = self._lock_unprotected_environment(name)
        if options is not None:
            if dict(options) != env.storage_options:
                try:
                    require_secret_management_for_storage_change(self._authz, p, env)
                except SecretBindingRefused as refusal:
                    self._session.rollback()
                    record_refusal(self._authz, p, refusal)
                    raise
            env.storage_options = dict(options)
        if secret_ref is not None:
            env.storage_secret_ref = secret_ref
        AuditService(self._session).record(
            p.id,
            AuditEventType.ENVIRONMENT_STORAGE_UPDATED,
            securable=Securable.environment_scope(name),
            detail={
                "options_keys": sorted(options.keys()) if options is not None else None,
                "secret_ref_set": secret_ref is not None,
                **(
                    {"approved_options": approved_storage_options(env.storage_options)}
                    if secret_ref is not None
                    else {}
                ),
            },
        )
        self._session.commit()
        return env

    def environment_storage(self, p: PrincipalRef, name: str) -> EnvironmentStorage:
        """Say where an environment's data lives and which storage options are set.

        Names the options' keys, never their values: a value can be an inline credential.
        Reads the row only and records nothing but a denial.

        Parameters
        ----------
        p
            The acting principal; needs ``MANAGE_ENVIRONMENT`` on the instance, as changing
            the storage does.
        name
            Environment name.

        Returns
        -------
        EnvironmentStorage
            The root, the storage secret's name and the sorted option keys.

        Raises
        ------
        PermissionDenied
            If the principal may not manage environments on the instance.
        NotFoundError
            If no environment has that name, or it is deleted.
        """
        self._authz.authorize(p, Action.MANAGE_ENVIRONMENT, Securable.instance_scope())
        env = self._find_environment(name, p)
        return EnvironmentStorage(
            root=env.storage_root,
            secret_ref=env.storage_secret_ref,
            option_keys=tuple(sorted(env.storage_options)),
        )

    def set_environment_protection(
        self, p: PrincipalRef, name: str, protected: bool
    ) -> Environment:
        """Set or clear an environment's protected flag.

        A protected environment refuses `delete_environment` and
        `update_environment_storage`; this is the only
        way to change that flag once the environment already exists. Ending the protection needs
        the `ADMIN` role on the instance while a retention there would let go of a table with a row
        filter or column mask that applies to `p`: a protected environment's tables never expire.

        Parameters
        ----------
        p
            The acting principal.
        name
            Environment name.
        protected
            The new value of `is_protected`.

        Returns
        -------
        Environment
            The updated environment.

        Raises
        ------
        NotFoundError
            If no environment has that name.
        PermissionDenied
            If the principal may not manage environments; with the code
            ``policy_applies_to_you`` when only an administrator may end the protection.
        StepUpRequired
            In a browser session whose last passkey touch is older than 15 minutes.
        """
        self._authz.authorize(p, Action.MANAGE_ENVIRONMENT, Securable.instance_scope())
        require_step_up(p)
        self._find_environment(name)
        env = self._lock_live_environment(name)
        if env.is_protected and not protected:
            refuse_letting_go_of_own_policies(
                self._session,
                self._authz,
                p,
                Securable.environment_scope(name),
                Action.MANAGE_ENVIRONMENT,
                expirable_tables(env),
                message=UNPROTECT_WITH_OWN_POLICY,
            )
        env.is_protected = protected
        AuditService(self._session).record(
            p.id,
            AuditEventType.ENVIRONMENT_PROTECTION_CHANGED,
            securable=Securable.environment_scope(name),
            detail={"is_protected": protected},
        )
        self._session.commit()
        return env

    def _find_environment(self, name: str, p: PrincipalRef | None = None) -> Environment:
        """Fetch an environment row by name, without authorizing; a deleted one is not found.

        Parameters
        ----------
        name
            Environment name.
        p
            The caller, when the error may name the restore of a deleted environment.

        Returns
        -------
        Environment
            The environment.

        Raises
        ------
        NotFoundError
            If no environment has that name, or it is deleted
            (`_missing_environment_message`).
        """
        env = self._session.execute(
            select(Environment).where(Environment.name == name)
        ).scalar_one_or_none()
        if env is None or env.deleted_at is not None:
            if env is None:
                raise NotFoundError(f"No environment named {name!r}.")
            raise NotFoundError(self._missing_environment_message(p, env))
        return env

    def create_namespace(
        self,
        p: PrincipalRef,
        environment: str,
        path: NamespacePath,
        properties: Mapping[str, str] | None = None,
    ) -> Namespace:
        """Create a namespace in an environment.

        One `NAMESPACE_CREATED` audit event, in the transaction of the insert, records the
        dotted path.

        Parameters
        ----------
        p
            The acting principal.
        environment
            Environment name.
        path
            The namespace path to create.
        properties
            Free-form metadata.

        Returns
        -------
        Namespace
            The created namespace.

        Raises
        ------
        NotFoundError
            If the environment does not exist.
        AlreadyExistsError
            If the namespace already exists in this environment.
        ConflictError
            If the insert fails for a reason other than a path collision —
            for instance, the environment was dropped between the checks
            above and the insert.
        PermissionDenied
            If the principal may not create namespaces here.
        ValidationError
            If the new (last) component is invalid, including containing a
            ``.``. Every component is checked, since missing parents are not
            required to exist.
        """
        for part in path.parts:
            validate_path_component(part, what="Namespace component")
            check_new_name(part, what="Namespace component")
        self._authz.authorize(
            p, Action.CREATE_NAMESPACE, Securable.namespace_scope(environment, path)
        )
        self._guard.check(p, environment, WriteOperation.CREATE_NAMESPACE, path.parts)
        env = self._find_environment(environment)
        environment_id = env.id
        joined = path.joined()
        if self._lookup_namespace(env, path) is not None:
            raise AlreadyExistsError(f"Namespace {path} already exists in {environment!r}.")
        ns = Namespace(
            id=uuid.uuid4(),
            environment_id=environment_id,
            path=joined,
            properties=dict(properties or {}),
        )
        self._session.add(ns)
        AuditService(self._session).record(
            p.id,
            AuditEventType.NAMESPACE_CREATED,
            securable=Securable.namespace_scope(environment, path),
            detail={"namespace": str(path)},
        )
        try:
            self._guard.record_pending()
            self._session.commit()
        except IntegrityError as exc:
            self._session.rollback()
            # The same idiom `create_table` uses, for the same reason. The
            # check above only produces a good message in the common case;
            # on two servers against one Postgres the loser of a genuine
            # create/create race reaches here instead, and without this
            # would surface a raw SQLAlchemy `IntegrityError`. Not every
            # `IntegrityError` is that race, though -- the environment
            # could have been dropped between `_find_environment` and this
            # insert, which fails as a foreign-key violation -- so the row
            # is re-selected to tell the two apart. `environment_id` was
            # captured before the rollback so this re-check never touches
            # the possibly-expired `env` ORM object.
            conflicting = self._session.execute(
                select(Namespace).where(
                    Namespace.environment_id == environment_id, Namespace.path == joined
                )
            ).scalar_one_or_none()
            if conflicting is not None:
                raise AlreadyExistsError(
                    f"Namespace {path} already exists in {environment!r}."
                ) from exc
            # A fixed message, not `str(exc)`: SQLAlchemy's `IntegrityError`
            # string embeds the failed statement and its bound parameters,
            # and this exception is expected to reach a REST client once
            # Phase C maps `ConflictError` onto a response body.
            raise ConflictError(
                f"Could not create namespace {path} in {environment!r}: "
                "the write failed for a reason other than a path collision."
            ) from exc
        return ns

    def _lookup_namespace(self, env: Environment, path: NamespacePath) -> Namespace | None:
        """Look up a namespace row within an environment, without authorizing.

        Parameters
        ----------
        env
            The owning environment.
        path
            The namespace path.

        Returns
        -------
        Namespace or None
            The row, or `None` when it does not exist.
        """
        return self._session.execute(
            select(Namespace).where(
                Namespace.environment_id == env.id, Namespace.path == path.joined()
            )
        ).scalar_one_or_none()

    def _find_namespace(self, env: Environment, path: NamespacePath) -> Namespace:
        """Fetch a namespace row within an environment, without authorizing.

        Parameters
        ----------
        env
            The owning environment.
        path
            The namespace path.

        Returns
        -------
        Namespace
            The namespace row.

        Raises
        ------
        NotFoundError
            If the namespace does not exist in this environment.
        """
        ns = self._lookup_namespace(env, path)
        if ns is None:
            raise NotFoundError(f"Namespace {shown(str(path))} not found in {env.name!r}.")
        return ns

    def load_namespace(self, p: PrincipalRef, environment: str, path: NamespacePath) -> Namespace:
        """Fetch a namespace by path.

        Parameters
        ----------
        p
            The acting principal.
        environment
            Environment name.
        path
            The namespace path.

        Returns
        -------
        Namespace
            The namespace.

        Raises
        ------
        NotFoundError
            If the environment or the namespace does not exist.
        PermissionDenied
            If the principal may not read this namespace.
        """
        self._authz.authorize(
            p, Action.READ_NAMESPACE, Securable.namespace_scope(environment, path)
        )
        return self._find_namespace(self._find_environment(environment), path)

    def list_namespaces(
        self, p: PrincipalRef, environment: str, parent: NamespacePath | None = None
    ) -> list[NamespacePath]:
        r"""List namespaces, optionally only those below a parent.

        Parameters
        ----------
        p
            The acting principal.
        environment
            Environment name.
        parent
            When given, only strict descendants of this path are returned;
            the parent itself is excluded.

        Returns
        -------
        list of NamespacePath
            Matching paths, ordered by `parts` (tuple ordering, the natural
            hierarchical order). This is *not* the same as ordering by the
            stored separator-joined string in SQL: the unit separator
            (U+001F) is collation-ignorable under common Postgres
            collations such as `en_US.utf8`, so a database-side
            `ORDER BY path` can interleave a namespace with its own
            children (`gold`, `golda`, `gold\x1fsales` instead of `gold`,
            `gold\x1fsales`, `golda`). Sorting in Python on the parsed
            tuple sidesteps collation entirely and is identical across
            SQLite and Postgres.

        Raises
        ------
        NotFoundError
            If the environment does not exist.
        PermissionDenied
            If the principal may not read namespaces in this environment.
        """
        return [path for path, _ in self._listed_namespaces(p, environment, parent)]

    def _listed_namespaces(
        self, p: PrincipalRef, environment: str, parent: NamespacePath | None
    ) -> list[tuple[NamespacePath, Namespace]]:
        """Read the namespaces `list_namespaces` lists, each with its row.

        Parameters
        ----------
        p
            The acting principal.
        environment
            Environment name.
        parent
            When given, only its strict descendants.

        Returns
        -------
        list of (NamespacePath, Namespace)
            Ordered by the path's `parts`.
        """
        self._authz.authorize(p, Action.READ_NAMESPACE, Securable.environment_scope(environment))
        env = self._find_environment(environment, p)
        query = select(Namespace).where(Namespace.environment_id == env.id)
        if parent is not None:
            prefix = escape_like(parent.joined() + NAMESPACE_SEPARATOR)
            query = query.where(Namespace.path.like(prefix + "%", escape="\\"))
        rows = self._session.execute(query).scalars().all()
        found = [(NamespacePath.parse(row.path), row) for row in rows]
        return sorted(found, key=lambda pair: pair[0].parts)

    def list_namespace_page(
        self,
        p: PrincipalRef,
        environment: str,
        parent: NamespacePath | None = None,
        *,
        depth: int | None = None,
        limit: int = LIST_LIMIT_DEFAULT,
        cursor: str | None = None,
    ) -> Page[tuple[NamespacePath, Namespace]]:
        """List one page of the namespaces, optionally only those below a parent.

        A namespace the caller may not read is left out before the page is cut: a right on the
        environment does not reach every namespace for a task or CI token, whose scope may name
        some of them. So neither the page, its length nor its cursor tells of it. The rows and
        the rights are read in a number of statements that does not grow with the namespaces.

        Parameters
        ----------
        p
            The acting principal.
        environment
            Environment name.
        parent
            When given, only strict descendants of this path, at every depth (as
            `list_namespaces`); the parent itself is left out.
        depth
            ``1`` keeps only the direct children of `parent`, or the top-level namespaces
            when there is no `parent`; `None` keeps every depth.
        limit
            The page size, 1 to 1,000.
        cursor
            The `next_cursor` of the previous page.

        Returns
        -------
        Page of (NamespacePath, Namespace)
            In the order of `parts`, which is also the cursor's key; two namespaces never share
            a key, a legacy name with a dot in a part included.

        Raises
        ------
        NotFoundError
            If the environment does not exist.
        PermissionDenied
            If the principal may not read namespaces in this environment.
        ValidationError
            If `depth` is not 1, `limit` is out of range, or `cursor` is not one this list issued.
        """
        if depth is not None and depth != 1:
            raise ValidationError(f"depth must be 1 (direct children only); got {depth}.")
        found = self._listed_namespaces(p, environment, parent)
        if depth == 1:
            wanted = (len(parent.parts) if parent is not None else 0) + 1
            found = [pair for pair in found if len(pair[0].parts) == wanted]
        allowed = permits_each(
            self._authz,
            p,
            [
                (Action.READ_NAMESPACE, Securable.namespace_scope(environment, path))
                for path, _ in found
            ],
        )
        return page_in_order(
            [pair for pair, ok in zip(found, allowed, strict=True) if ok],
            kind="namespaces",
            key_of=lambda pair: pair[0].parts,
            limit=limit,
            cursor=cursor,
        )

    def drop_namespace(self, p: PrincipalRef, environment: str, path: NamespacePath) -> None:
        """Remove a namespace.

        Every active NAMESPACE-kind grant bound to exactly this namespace is
        soft-revoked first, in the same transaction, and one `NAMESPACE_DROPPED` audit event
        records the dotted path and how many grants went. A row filter
        or column mask is always table-scoped, so none applies here directly;
        the `ConflictError` checks below already guarantee no table remains
        underneath to worry about.

        Parameters
        ----------
        p
            The acting principal.
        environment
            Environment name.
        path
            The namespace path to remove.

        Raises
        ------
        NotFoundError
            If the environment or the namespace does not exist (also when a
            concurrent drop wins the row lock).
        ConflictError
            If the namespace still holds a table, an artifact or a child
            namespace. The message counts them ("silver still holds 2 tables.") only when
            the caller may read every table and artifact in it; otherwise it says only that
            the namespace is not empty (`NAMESPACE_NOT_EMPTY`).
            `Table.namespace_id` cascades on delete at the database level,
            so this check is the only thing standing between a drop and
            silently destroying every table underneath it. A namespace
            with a nested child is refused for the same reason a non-empty
            directory refuses `rmdir`: deleting `gold` while `gold.sales`
            still exists would orphan it under a namespace that no longer
            exists, and there is no namespace-to-namespace foreign key to
            catch that at the database level either.
        PermissionDenied
            If the principal may not drop this namespace.
        StepUpRequired
            If a browser session's last passkey touch is older than 15 minutes; a token never
            is asked. Checked before anything else is read.
        """
        securable = Securable.namespace_scope(environment, path)
        self._authz.authorize(p, Action.DROP_NAMESPACE, securable)
        require_step_up(p)
        self._guard.check(p, environment, WriteOperation.DROP_NAMESPACE, path.parts)
        env = self._find_environment(environment)
        ns = self._find_namespace(env, path)
        # Locked before the emptiness checks: a table or an artifact created
        # between a check and the delete would be removed by the database's
        # cascade, with an artifact's bytes left in storage. A creator of an
        # artifact takes this row `FOR SHARE` first (`ArtifactService._create`).
        locked = self._session.execute(
            select(Namespace.id).where(Namespace.id == ns.id).with_for_update()
        ).scalar_one_or_none()
        if locked is None:
            self._session.rollback()
            raise NotFoundError(f"Namespace {path} not found in {env.name!r}.")
        self._refuse_held(p, environment, ns, path)
        prefix = escape_like(path.joined() + NAMESPACE_SEPARATOR)
        children = self._session.execute(
            select(func.count())
            .select_from(Namespace)
            .where(
                Namespace.environment_id == env.id,
                Namespace.path.like(prefix + "%", escape="\\"),
            )
        ).scalar_one()
        if children:
            raise ConflictError(_holds(NAMESPACE_HOLDS_NAMESPACES, path, children))
        revoked = revoke_attached(self._session, p, namespace=(env.id, path.joined()))
        AuditService(self._session).record(
            p.id,
            AuditEventType.NAMESPACE_DROPPED,
            securable=securable,
            detail={"namespace": str(path), "revoked_grants": len(revoked)},
        )
        self._session.delete(ns)
        self._guard.record_pending()
        self._session.commit()

    def _refuse_held(
        self, p: PrincipalRef, environment: str, ns: Namespace, path: NamespacePath
    ) -> None:
        """Refuse to drop a namespace that holds a table or an artifact, telling what `p` may see.

        The counts are named only when `p` may read every table and artifact in it (one
        `permits_each` batch); otherwise the message says only that it is not empty, which
        neither discloses a hidden table nor gives a number that leaves some out.

        Parameters
        ----------
        p
            The caller.
        environment
            Environment name.
        ns
            The namespace, locked.
        path
            Its path.

        Raises
        ------
        ConflictError
            If the namespace holds a table, a view or an artifact.
        """
        held = self._session.execute(
            select(Table.name, Table.table_type).where(Table.namespace_id == ns.id)
        ).all()
        if not held:
            return
        readable = permits_each(
            self._authz,
            p,
            [
                (Action.READ_TABLE, Securable.table_scope(environment, path, row.name))
                for row in held
            ],
        )
        if not all(readable):
            raise ConflictError(NAMESPACE_NOT_EMPTY.format(namespace=path))
        artifacts = sum(row.table_type is TableType.ARTIFACT for row in held)
        if len(held) > artifacts:
            raise ConflictError(_holds(NAMESPACE_HOLDS_TABLES, path, len(held) - artifacts))
        raise ConflictError(_holds(NAMESPACE_HOLDS_ARTIFACTS, path, artifacts))

    def rename_namespace(
        self, p: PrincipalRef, environment: str, path: NamespacePath, new_name: str
    ) -> NamespacePath:
        """Give a namespace's last part a new name, with everything below it.

        Its child namespaces, tables, views and artifacts move with it; no data moves. Every
        grant, row filter and column mask of a table keeps its binding to the table's id, and
        only its display-only namespace column is rewritten. A namespace grant is bound by the
        path itself, so every live one on the namespace or below it is rewritten to the new
        path, and keeps applying there. A table dropped below it moves too: its tombstone's
        namespace is rewritten, so it is listed and restored under the new path. One
        `NAMESPACE_RENAMED` audit event records both dotted paths and how many namespace grants
        moved, in the transaction of the change.

        Authorized with `MANAGE_ENVIRONMENT`: the rename moves every table below the
        namespace and the namespace grants of other people with it. The new last part follows
        the rules of a new name.

        Parameters
        ----------
        p
            The acting principal.
        environment
            Environment name.
        path
            The namespace to rename. A path with no row of its own but namespaces below it is
            renamed too, since a namespace's parents need not exist.
        new_name
            The new last part.

        Returns
        -------
        NamespacePath
            The new path.

        Raises
        ------
        ValidationError
            If `new_name` breaks the rules of a new name (it holds a dot, for one).
        PermissionDenied
            Without `MANAGE_ENVIRONMENT` on the environment.
        NotFoundError
            If the environment does not exist, or no namespace has this path or lies below it.
        AlreadyExistsError
            If a namespace has the new path or lies below it.
        ConflictError
            If a deployed project builds a table below the namespace or declares one of the
            new names (`GIT_OWNED_RENAME`, `GIT_OWNED_CREATE`), or the write failed for another
            reason.
        """
        validate_path_component(new_name, what="Namespace component")
        check_new_name(new_name, what="Namespace component")
        destination = NamespacePath((*path.parts[:-1], new_name))
        self._authz.authorize(
            p, Action.MANAGE_ENVIRONMENT, Securable.environment_scope(environment)
        )
        self._guard.check(p, environment, WriteOperation.RENAME_NAMESPACE, path.parts)
        env = self._find_environment(environment)
        environment_id = env.id
        old, new = path.joined(), destination.joined()
        moved = list(
            self._session.execute(
                select(Namespace)
                .where(
                    Namespace.environment_id == environment_id, _at_or_below(Namespace.path, old)
                )
                .with_for_update()
            ).scalars()
        )
        if not moved:
            raise NotFoundError(f"Namespace {shown(str(path))} not found in {environment!r}.")
        taken = self._session.execute(
            select(func.count())
            .select_from(Namespace)
            .where(Namespace.environment_id == environment_id, _at_or_below(Namespace.path, new))
        ).scalar_one()
        if taken:
            raise AlreadyExistsError(
                f"Namespace {shown(str(destination))} already exists in {environment!r}; "
                "choose another name."
            )

        def renamed(joined: str) -> str:
            return new + joined[len(old) :]

        paths = {ns.id: ns.path for ns in moved}
        held = self._session.execute(
            select(Table.id, Table.name, Table.namespace_id, Table.table_type).where(
                Table.namespace_id.in_(list(paths))
            )
        ).all()
        for _table_id, name, namespace_id, table_type in held:
            source = TableRef(environment, NamespacePath.parse(paths[namespace_id]), name)
            refuse_owned_drop(
                self._session,
                self._authz,
                p,
                source,
                environment_id,
                table_kind(table_type),
                rename=True,
            )
            target = TableRef(environment, NamespacePath.parse(renamed(paths[namespace_id])), name)
            refuse_declared_name(self._session, self._authz, p, target, environment_id)
        for ns in moved:
            ns.path = renamed(ns.path)
        by_namespace: dict[uuid.UUID, list[uuid.UUID]] = {}
        for table_id, _name, namespace_id, _table_type in held:
            by_namespace.setdefault(namespace_id, []).append(table_id)
        for namespace_id, table_ids in by_namespace.items():
            for bound in (Grant, RowFilter, ColumnMask):
                self._session.execute(
                    update(bound)
                    .where(bound.table_id.in_(table_ids))
                    .values(namespace=renamed(paths[namespace_id]))
                )
        namespace_grants = list(
            self._session.execute(
                select(Grant).where(
                    Grant.kind == SecurableKind.NAMESPACE,
                    Grant.environment_id == environment_id,
                    Grant.revoked_at.is_(None),
                    _at_or_below(Grant.namespace, old),
                )
            ).scalars()
        )
        for grant in namespace_grants:
            # `at_or_below` matched it, so its namespace is set.
            grant.namespace = renamed(str(grant.namespace))
        # A table dropped below the namespace is found by the parts its tombstone stores, so
        # they move too: it is listed and restored under the new path until its undo period ends.
        moved_parts = len(path.parts)
        for record in self._session.scalars(
            select(TableLocation).where(
                TableLocation.environment_id == environment_id,
                TableLocation.state == TableLocationState.DROPPED,
            )
        ):
            snapshot = record.dropped_table
            if snapshot and snapshot["namespace"][:moved_parts] == list(path.parts):
                record.dropped_table = {
                    **snapshot,
                    "namespace": [*destination.parts, *snapshot["namespace"][moved_parts:]],
                }
        AuditService(self._session).record(
            p.id,
            AuditEventType.NAMESPACE_RENAMED,
            securable=Securable.namespace_scope(environment, destination),
            detail={
                "namespace": str(path),
                "renamed_to": str(destination),
                "moved_grants": len(namespace_grants),
            },
        )
        try:
            self._guard.record_pending()
            self._session.commit()
        except IntegrityError as exc:
            self._session.rollback()
            # Another writer took the new path between the check above and this write (the
            # unique constraint arbitrates), or a live namespace grant there collides with a
            # moved one.
            logger.warning(
                "A namespace rename failed on an integrity error: %s", type(exc).__name__
            )
            raise ConflictError(
                f"Could not rename namespace {shown(str(path))} to {shown(str(destination))} "
                f"in {environment!r}: the write failed. Check that the new name is free, then "
                "try again."
            ) from exc
        return destination

    def update_namespace_properties(
        self,
        p: PrincipalRef,
        environment: str,
        path: NamespacePath,
        updates: Mapping[str, str],
        removals: Sequence[str],
    ) -> PropertyUpdateSummary:
        """Set and unset properties on a namespace.

        Parameters
        ----------
        p
            The acting principal.
        environment
            Environment name.
        path
            The namespace path.
        updates
            Properties to set.
        removals
            Property keys to remove. Keys that are absent are reported in the
            summary rather than raising, and a key repeated in this sequence
            is removed, or reported, exactly once.

        Returns
        -------
        PropertyUpdateSummary
            What changed.

        Raises
        ------
        ValidationError
            If a key appears in both `updates` and `removals`.
        NotFoundError
            If the environment or the namespace does not exist.
        PermissionDenied
            If the principal may not manage this namespace.
        """
        self._authz.authorize(
            p, Action.MANAGE_NAMESPACE, Securable.namespace_scope(environment, path)
        )
        self._guard.check(p, environment, WriteOperation.UPDATE_NAMESPACE, path.parts)
        overlap = sorted(set(updates) & set(removals))
        if overlap:
            raise ValidationError(
                f"Keys appear in both updates and removals: {', '.join(overlap)}."
            )
        env = self._find_environment(environment)
        ns = self._find_namespace(env, path)

        properties = dict(ns.properties)
        # De-duplicated first: `removals` is a plain JSON list, so a client
        # can send the same key twice. Both comprehensions run against the
        # pre-mutation dictionary, so a duplicated present key would appear
        # twice in `removed` and the second `del` would raise a builtin
        # `KeyError` -- which, being nothing this method documents, would
        # fall through to the transport as a 500. Order is preserved, so the
        # summary still reports keys in the order the caller sent them.
        unique_removals = list(dict.fromkeys(removals))
        removed = [key for key in unique_removals if key in properties]
        missing = [key for key in unique_removals if key not in properties]
        for key in removed:
            del properties[key]
        properties.update(updates)

        # Reassigning rather than mutating in place: the column is a JSON type,
        # and SQLAlchemy does not track in-place mutation of a plain dict.
        ns.properties = properties
        self._guard.record_pending()
        self._session.commit()
        return PropertyUpdateSummary(updated=list(updates), removed=removed, missing=missing)

    def create_table(
        self,
        p: PrincipalRef,
        ref: TableRef,
        *,
        schema: Schema,
        partition_spec: PartitionSpec | None = None,
        sort_order: SortOrder | None = None,
        properties: Mapping[str, str] | None = None,
        location: str | None = None,
    ) -> LoadedTable:
        """Create an Iceberg table.

        The location's claim is committed first (`claim_location`), then the metadata file is
        written to object storage, then the catalog row is inserted (architecture Constraint 3)
        behind the publish fence (`publish_location`). If the insert then loses a race on the
        ``(namespace_id, name)`` unique constraint, or fails before its commit was sent, the
        file and the claim are deleted (`_release_location`); the opposite order would leave a
        row pointing at a file that does not exist, which is not recoverable. A commit that
        raised is settled as a write's is (`_settle_failed_write`): landed, the table is
        returned; in doubt, the claim and the file stay for the sweep. The pre-existence check
        exists only to produce a good error message in the common case — the unique constraint
        is what actually arbitrates a concurrent create.

        Parameters
        ----------
        p
            The acting principal.
        ref
            Where to create the table.
        schema
            The table's schema.
        partition_spec
            Partitioning, or `None` for unpartitioned.
        sort_order
            Sort order, or `None` for unsorted.
        properties
            Table properties.
        location
            Must be `None`. Lakana assigns every managed table's location
            itself (:meth:`lakana_core.storage.resolver.ResolvedStorage.table_location`,
            id-suffixed); a non-`None` value — including
            the Iceberg REST `CreateTableRequest.location` a client can
            send — is refused rather than honoured, since it would
            otherwise be handed straight to `file_io`, bypassing that
            choke point entirely.

        Returns
        -------
        LoadedTable
            The created table.

        Raises
        ------
        NotFoundError
            If the environment or namespace does not exist.
        AlreadyExistsError
            If a table, view or artifact of that name already exists in the
            namespace (an artifact gets its own message naming how to drop it).
        ValidationError
            If `ref.name` is not a valid table name; if `properties` is
            refused by
            :meth:`lakana_core.storage.resolver.ResolvedStorage.validate_table_properties`;
            if `properties` holds a `lakana.*` key (Lakana's own, #428);
            if `location` is not `None`; if the metadata location computed
            from the assigned table location does not resolve to somewhere
            inside the environment's storage root; or if `ref.namespace`'s
            top-level component is not `bronze`, `silver`, or `gold`.
        ConflictError
            If a deployed project declares the name, whatever it declares there: only git
            may take it (`lakana_core.catalog.git_owned.GIT_OWNED_CREATE`, or
            `GIT_OWNED_HIDDEN` to a caller who may not read the name); nothing is claimed.
            If the insert fails for a reason other than a name collision —
            for instance, the namespace was dropped between the checks above
            and the insert — or the sweep released the claim before the
            insert (`CLAIM_RELEASED_MESSAGE`).
        PermissionDenied
            If the principal may not create tables here.
        WriteOutcomeUnknownError
            If the commit failed and the table could not be shown to exist; the
            file and the claim are kept.
        """
        self._authz.authorize(
            p,
            Action.CREATE_TABLE,
            Securable.table_scope(ref.environment, ref.namespace, ref.name),
        )
        reserved = _reserved_property(properties or {})
        if reserved is not None:
            raise ValidationError(
                f"The table property {reserved} is reserved for Lakana: a table may not be "
                f"created with a {LAKANA_PROPERTY_PREFIX}* property. Leave it out of the request."
            )
        self._guard.check(p, ref.environment, WriteOperation.CREATE_TABLE, table_target(ref))
        prepared = self._prepare_table(
            ref,
            schema=schema,
            partition_spec=partition_spec,
            sort_order=sort_order,
            properties=properties,
            location=location,
            holder_run_id=claim_holder(p, None),
            refuse_declared_for=p,
            creator=p,
        )
        self._commit_sent = False
        try:
            return self._publish_table(
                prepared, prepared.metadata, owner_id=p.id, run=p.run_context
            )
        except Exception as exc:
            if not self._settle_failed_write(
                exc,
                ref,
                table_id=prepared.table_id,
                snapshot_id=None,
                new_table=True,
                commit_sent=self._commit_sent,
                clean_up=lambda: self._release_location(prepared),
            ):
                raise
        _, row = self._find_table(ref)
        return self._to_loaded_table(ref, row)

    def _prepare_table(
        self,
        ref: TableRef,
        *,
        schema: Schema,
        partition_spec: PartitionSpec | None,
        sort_order: SortOrder | None,
        properties: Mapping[str, str] | None,
        location: str | None,
        holder_run_id: uuid.UUID | None,
        refuse_declared_for: PrincipalRef | None,
        creator: PrincipalRef,
        lakana_table: bool = False,
    ) -> _PreparedTable:
        """Validate a new managed table, build its metadata and claim its location.

        The first half of `create_table`: a create-mode write
        needs the table's id and location to write its data files before
        the row exists, so the two halves are separable. The caller must
        already have authorized `Action.CREATE_TABLE` on `ref`. No file is
        written here; the last step inserts and commits the location's
        `CLAIMED` record (`claim_location`), so the claim exists before the
        first file does. A create that is refused claims nothing.

        Parameters
        ----------
        ref
            Where to create the table.
        schema
            The table's schema.
        partition_spec
            Partitioning, or `None` for unpartitioned.
        sort_order
            Sort order, or `None` for unsorted.
        properties
            Table properties.
        location
            Must be `None`; see `create_table`.
        holder_run_id
            The run that makes the create, recorded on the claim (`claim_holder`).
        refuse_declared_for
            The caller to refuse when a deployed project declares `ref`
            (`refuse_declared_name`), or `None` for a project's own run, which creates the
            tables its project declares.
        creator
            Who creates the table: a run of the project that declares it may take a reserved
            name that existed before the rule (`_check_new_table_name`).
        lakana_table
            The model commit creates one of the model's tables of params and metrics
            (`WriteOperation.MODEL_TRACKING`, which the guard allows only on the model's own
            `tracking_names`), so the name may end in two underscores and a word.

        Returns
        -------
        _PreparedTable
            The table, ready for `_publish_table`.

        Raises
        ------
        NotFoundError
            If the environment or namespace does not exist.
        AlreadyExistsError
            If a table, view or artifact of that name already exists.
        ValidationError
            As `create_table` documents.
        ConflictError
            If `refuse_declared_for` is given and a deployed project declares the name
            (`lakana_core.catalog.git_owned.GIT_OWNED_CREATE`); nothing is claimed.
        """
        if location is not None:
            raise ValidationError("Lakana assigns table locations; do not supply one.")
        resolved = self._storage.for_environment(ref.environment)
        resolved.validate_table_properties(properties or {})
        check_listed(properties or {}, "table property")
        env = self._find_environment(ref.environment)
        ns = self._find_namespace(env, ref.namespace)
        top_level = ref.namespace.parts[0]
        if top_level not in _MEDALLION_TOP_LEVEL_NAMESPACES:
            raise ValidationError(
                f"Iceberg tables may only be created under a top-level namespace of "
                f"bronze, silver, or gold; got {top_level!r}."
            )
        taken = self._lookup_table(ns, ref.name)
        if taken is not None:
            raise AlreadyExistsError(_name_taken_message(taken, ref.name, ref.namespace))
        if refuse_declared_for is not None:
            refuse_declared_name(self._session, self._authz, refuse_declared_for, ref, env.id)

        # `table_location` validates `ref.name` itself; it is now the only
        # path a location can be derived from, `location=` above having
        # already been refused unconditionally, so no separate validation
        # call is needed here the way one was while `location=` could
        # bypass it.
        table_id = uuid.uuid4()
        stored = self._stored_dropped_names(
            env, ref, schema, creator=creator, lakana_table=lakana_table
        )
        table_location = resolved.table_location(ref.namespace, ref.name, table_id)
        metadata = build_table_metadata(
            schema=schema,
            location=table_location,
            partition_spec=partition_spec,
            sort_order=sort_order,
            properties=dict(properties or {}),
            table_uuid=table_id,
            stored_columns=stored or frozenset(),
        )
        claim_location(
            self._session,
            environment_id=env.id,
            location=table_location,
            holder_run_id=holder_run_id,
        )
        return _PreparedTable(
            ref=ref,
            table_id=table_id,
            namespace_id=ns.id,
            environment_id=env.id,
            location=table_location,
            resolved=resolved,
            metadata=metadata,
        )

    def _publish_table(
        self,
        prepared: _PreparedTable,
        metadata: TableMetadata,
        *,
        owner_id: uuid.UUID,
        run: RunContext | None = None,
        files_read: FilesReadReport | None = None,
    ) -> LoadedTable:
        """Write a prepared table's metadata file and insert its catalog row.

        The second half of `create_table`. `metadata` is the prepared
        metadata, or — for a create-mode write — that metadata with the
        first snapshot already applied, so the table appears with its data
        in one step. Anything already added to the session (an audit event,
        lineage edges) commits with the row or not at all, and so does the
        move of the location's claim to `LIVE` (`publish_location`): when the
        claim is no longer `CLAIMED` (the sweep abandoned it), nothing commits.

        A commit that makes a new snapshot current records its health signals (`health_record`)
        in the same transaction, and queues the messages of the fired ones (`_queue_health`);
        computing them never fails the commit.

        Parameters
        ----------
        prepared
            From `_prepare_table`.
        metadata
            The metadata to publish.
        owner_id
            The principal who creates the table, who owns it.
        run
            The writing run's context (`PrincipalRef.run_context`); `None` outside a run.
        files_read
            The files the write's run read (#344), recorded with the first snapshot after the
            row, for their foreign key; nothing when `metadata` has no snapshot.

        Returns
        -------
        LoadedTable
            The created table.

        Raises
        ------
        AlreadyExistsError
            If a concurrent create won the ``(namespace_id, name)`` race.
        ConflictError
            If the insert failed for another reason, or the location's claim was
            released before the insert (`CLAIM_RELEASED_MESSAGE`).
        NotFoundError
            If the environment was deleted before the commit (`ENVIRONMENT_GONE_MESSAGE`); the
            commit takes the environment's row lock first (`lock_live_environment`).
        ValidationError
            If the computed metadata location escapes the storage root.
        """
        ref = prepared.ref
        target = next_metadata_location(
            table_location=prepared.location,
            current_location=None,
            properties=metadata.properties,
        )
        # Belt and braces. `validate_table_properties` has already confined
        # every property pyiceberg is known to read as a location, but the
        # location provider is free to derive a path any way it likes and
        # may gain new inputs in a future release. Confining what it
        # actually produced catches those without this method having to
        # learn about them first.
        target = prepared.resolved.confine_to_root(target)
        written = write_metadata(prepared.resolved.file_io, metadata, target)
        stats = stored_stats(metadata, {s.snapshot_id for s in metadata.snapshots})
        row = Table(
            id=prepared.table_id,
            namespace_id=prepared.namespace_id,
            name=ref.name,
            table_type=TableType.ICEBERG,
            metadata_location=written,
            previous_metadata_location=None,
            owner_id=owner_id,
            row_count=stats.row_count,
            size_bytes=stats.size_bytes,
            size_metadata_location=written,
            last_write_at=stats.last_write_at,
            history_bytes=stats.history_bytes,
            bytes_written_total=stats.added_bytes,
        )
        self._session.add(row)
        sync_created_table(self._session, prepared.environment_id, row, ref.dotted())
        # Read now: after the commit the row is expired, and reading it would cost a statement.
        text_language = row.text_language
        health = (
            self._health_rows(
                ref,
                table_id=prepared.table_id,
                environment_id=prepared.environment_id,
                before=None,
                after=metadata,
                snapshots=metadata.snapshots,
                file_io=prepared.resolved.file_io,
                effects=_stored_effects(row, ref.dotted()),
                new_table=True,
                # Only this service's own writes create a table with a snapshot
                # (`_write_new_table`); an Iceberg client's create has none.
                own_summaries=True,
            )
            if metadata.current_snapshot_id is not None
            else []
        )
        messages = self._queue_health(ref, prepared.environment_id, health, run)
        # None without a snapshot, as `health` is empty then.
        marker = self._drift_marker(
            row, stored_drift(row.drift_config), prepared.environment_id, metadata, run
        )
        sync_table_columns(self._session, row.id, from_iceberg_schema(metadata.schema()))
        try:
            self._session.flush()  # a name collision raises here, and SQLite's write lock is held
            self._add_health(health, messages)  # after the table row, for their foreign key
            if marker is not None:
                self._session.add(marker)
            refresh_health_key(self._session, prepared.table_id)
            if files_read is not None and metadata.current_snapshot_id is not None:
                record_files_read(
                    self._session, prepared.table_id, metadata.current_snapshot_id, files_read
                )
            if not lock_live_environment(self._session, prepared.environment_id):
                self._session.rollback()
                raise NotFoundError(
                    ENVIRONMENT_GONE_MESSAGE.format(table=ref.dotted(), environment=ref.environment)
                )
            # The fence's UPDATE flushes the row first, so a name collision raises here.
            # The location as the sweep and the backfill derive it from the metadata file, so
            # the record that goes LIVE is the one they would find for this table.
            if not publish_location(
                self._session,
                location=table_root_from_metadata_location(written) or prepared.location,
                table_id=prepared.table_id,
            ):
                self._session.rollback()
                raise ConflictError(CLAIM_RELEASED_MESSAGE.format(table=ref.dotted()))
            self._guard.record_pending()
            self._commit_sent = True
            self._session.commit()
        except IntegrityError as exc:
            forget_frames(exc)
            self._session.rollback()
            # Not every IntegrityError here is the name collision this
            # method exists to report: the namespace could have been
            # dropped by another writer between `_prepare_table`'s lookup
            # and this insert, which fails the same way but for an
            # unrelated reason (a foreign-key violation, not the
            # unique-constraint violation Constraint 3 relies on to
            # arbitrate a genuine create/create race). `prepared.namespace_id`
            # is a plain value captured in `_prepare_table`, so this
            # re-check never touches a namespace ORM object that a real
            # drop would have turned into an `ObjectDeletedError` on
            # attribute access.
            conflicting = self._session.execute(
                select(Table).where(
                    Table.namespace_id == prepared.namespace_id, Table.name == ref.name
                )
            ).scalar_one_or_none()
            if conflicting is not None:
                raise AlreadyExistsError(
                    _name_taken_message(conflicting, ref.name, ref.namespace)
                ) from exc
            # A fixed message, not `str(exc)`: SQLAlchemy's `IntegrityError`
            # string includes the failed statement and its bound parameters
            # (`[SQL: INSERT INTO tables ...] [parameters: ...]`), and this
            # exception is expected to reach a REST client once Phase C maps
            # `ConflictError` onto a response body. `exc` is still chained
            # via `from exc`, so it remains visible in logs and tracebacks.
            raise ConflictError(
                f"Could not create table {ref.name!r} in {ref.namespace}: "
                "the write failed for a reason other than a name collision."
            ) from exc
        return LoadedTable(
            ref=ref,
            uuid=metadata.table_uuid,
            metadata_location=written,
            metadata=metadata,
            text_language=text_language,
        )

    def create_external_table(
        self,
        p: PrincipalRef,
        ref: TableRef,
        *,
        location_pattern: str,
        format: str,
        properties: Mapping[str, str] | None = None,
    ) -> Table:
        """Register a raw-zone table backed by files already on storage.

        Unlike `create_table`, this never writes Iceberg metadata: the table's
        location, format, and inferred schema are the whole of its catalog
        entry. One `TABLE_CREATED` audit event, in the transaction of the insert, records the
        table's id, its kind, its location pattern (relative to the environment's storage
        root) and its format. Not subject to the medallion naming rule `create_table`
        enforces — raw is exempt from that convention (architecture design,
        Decision 2).

        Parameters
        ----------
        p
            The acting principal.
        ref
            Where to register the table.
        location_pattern
            A pattern shaped `"raw/<dir...>/<basename-glob>"`, confined to
            the raw zone and exclusive to this table: the
            directory part is this table's claim, and no other active
            external table in this environment may claim an overlapping
            directory. The final component is a basename-only glob, matched
            against direct children of the claim only — never a
            subdirectory (for example `"raw/events/*.parquet"`). See
            `lakana_core.catalog.external_location`.
        format
            `"parquet"`, `"csv"`, or `"json"`.
        properties
            Free-form metadata. Reserved for parity with `create_table`; not
            yet interpreted.

        Returns
        -------
        Table
            The created catalog row, with `table_type` `EXTERNAL`.

        Raises
        ------
        NotFoundError
            If the environment or namespace does not exist, or no file
            matches `location_pattern`.
        AlreadyExistsError
            If a table, view or artifact of that name already exists in the
            namespace (an artifact gets its own message naming how to drop it).
        ValidationError
            If `ref.name` contains a ``.``, if `location_pattern` is not shaped
            `"raw/<dir...>/<basename-glob>"`, if its claim overlaps another active external
            table's claim in this environment, if it escapes the environment's storage root,
            if `format` is unsupported, if the sample file is too large to read
            (`lakana_core.catalog.schema_inference.read_sample`), or if a column name of the
            sample file holds an invisible or line-breaking character, starts or ends with a
            space, holds a look-alike character or is not in NFC (`check_new_column_name`),
            or if the names and types of its columns take more than `MAX_STORED_COLUMNS_BYTES`.
        ConflictError
            If a deployed project declares the name, whatever it declares there
            (`lakana_core.catalog.git_owned.GIT_OWNED_CREATE`); checked before any storage
            is read. If the insert fails for a reason other than a name collision —
            for instance, the namespace was dropped between the checks above
            and the insert.
        PermissionDenied
            If the principal may not create tables here.
        """
        validate_path_component(ref.name, what="Table name")
        self._check_new_table_name(p, ref)
        self._authz.authorize(
            p, Action.CREATE_TABLE, Securable.table_scope(ref.environment, ref.namespace, ref.name)
        )
        self._guard.check(
            p, ref.environment, WriteOperation.CREATE_EXTERNAL_TABLE, table_target(ref)
        )
        env = self._find_environment(ref.environment)
        ns = self._find_namespace(env, ref.namespace)
        namespace_id = ns.id
        taken = self._lookup_table(ns, ref.name)
        if taken is not None:
            raise AlreadyExistsError(_name_taken_message(taken, ref.name, ref.namespace))
        refuse_declared_name(self._session, self._authz, p, ref, env.id)
        loc = parse_external_location(location_pattern)
        # Checked unlocked, before any storage I/O: listing and reading the claimed directory first
        # — as
        # this method used to — is both an existence oracle (a 404 "no file
        # matches" versus a 422 "claim taken" tells an unprivileged caller
        # whether a directory exists at all) and a cross-table read (the
        # sample file read to infer schema would be *another* table's own
        # data, before the caller is ever confirmed to have a claim of
        # their own on it). This unlocked check can still race a concurrent
        # create; the locked re-check below, immediately before the
        # insert, is what actually serialises that race.
        check_claim_free(self._session, env.id, loc.claim)
        resolved = self._storage.for_environment(ref.environment)
        resolved.confine_to_root(f"{resolved.config.root.rstrip('/')}/{loc.claim}")
        matches = [
            found for found in resolved.storage.list_objects(loc.claim) if loc.matches(found.path)
        ]
        if not matches:
            raise NotFoundError(f"No file matches {location_pattern!r}.")
        sample = min(matches, key=lambda found: found.path)
        schema = infer_schema(read_sample(resolved.storage, sample, format), format)
        # First, because checking a long name's characters is slow.
        _check_stored_columns(
            ref, schema, "Store the files with fewer columns, or with shorter names."
        )
        # The column names come from the caller's own files: new names, under the same rule.
        for column in schema:
            check_new_column_name(column)
        # The lock is taken as late as possible, around only the claim
        # re-check and the insert: everything above only reads storage and
        # never touches the environment row, so holding the lock around a
        # slow listing/read would serialise every other create in this
        # environment behind it for no benefit. Serialises concurrent
        # creates so two callers racing on overlapping claims cannot both
        # pass `check_claim_free`. On Postgres,
        # `SELECT ... FOR UPDATE` is what actually serialises this; on
        # SQLite it is a no-op (no row-level locking), so the
        # SELECT-then-INSERT here is not serialised there and two
        # concurrent creates in the same environment can still both pass
        # this check and race on the insert — a real gap on SQLite, not one
        # this comment used to claim SQLite closed on its own.
        locked = self._session.execute(
            select(Environment)
            .where(Environment.id == env.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one()
        if locked.deleted_at is not None:
            self._session.rollback()
            raise NotFoundError(f"No environment named {ref.environment!r}.")
        check_claim_free(self._session, env.id, loc.claim)
        row = Table(
            id=uuid.uuid4(),
            namespace_id=namespace_id,
            name=ref.name,
            table_type=TableType.EXTERNAL,
            metadata_location=None,
            previous_metadata_location=None,
            external_config={
                "location_pattern": location_pattern,
                "format": format,
                "schema": schema,
            },
            external_claim=loc.claim,
        )
        self._session.add(row)
        sync_table_columns(
            self._session,
            row.id,
            [ColumnSpec(name=n, type=t, nullable=True) for n, t in schema.items()],
        )
        AuditService(self._session).record(
            p.id,
            AuditEventType.TABLE_CREATED,
            securable=Securable.table_scope(ref.environment, ref.namespace, ref.name),
            detail={
                "table_id": str(row.id),
                "kind": TableType.EXTERNAL.value,
                "location": location_pattern,
                "format": format,
            },
        )
        try:
            self._guard.record_pending()
            self._session.commit()
        except IntegrityError as exc:
            self._session.rollback()
            # Not every IntegrityError here is the name collision this
            # method exists to report: the namespace could have been
            # dropped by another writer between `_find_namespace` above and
            # this insert, which fails the same way but for an unrelated
            # reason (a foreign-key violation, not the unique-constraint
            # violation that arbitrates a genuine create/create race).
            # `namespace_id` was captured before the rollback specifically
            # so this re-check never touches the now-possibly-expired `ns`
            # ORM object, which a real dropped namespace would turn into an
            # `ObjectDeletedError` on any attribute access.
            conflicting = self._session.execute(
                select(Table).where(Table.namespace_id == namespace_id, Table.name == ref.name)
            ).scalar_one_or_none()
            if conflicting is not None:
                raise AlreadyExistsError(
                    _name_taken_message(conflicting, ref.name, ref.namespace)
                ) from exc
            # A fixed message, not `str(exc)`: SQLAlchemy's `IntegrityError`
            # string includes the failed statement and its bound parameters,
            # and this exception is expected to reach a REST client once
            # an endpoint is wired on top of this method.
            raise ConflictError(
                f"Could not create table {ref.name!r} in {ref.namespace}: "
                "the write failed for a reason other than a name collision."
            ) from exc
        return row

    def _check_new_table_name(
        self, p: PrincipalRef, ref: TableRef, environment_id: uuid.UUID | None = None
    ) -> None:
        """Apply the rules of a new table, view or external table name (`check_new_table_name`).

        A name that ends in two underscores and a word (#963) is let through, with a warning in
        the log (`recreated_warning`), only for a run of a project that a current deployment
        declares the name for: a deploy from #963 on refuses such a new name, so a declared one
        existed, or was declared before the rule, and a rebuild keeps working. A person, a
        rename and an undrop never take it.

        Parameters
        ----------
        p
            Who creates the table.
        ref
            The new table.
        environment_id
            Its environment's id, when the caller has it.

        Raises
        ------
        ValidationError
            From `check_new_name`.
        NameReservedError
            From `refuse_reserved_suffix`, unless the exception above applies.
        """
        check_new_name(ref.name, what="Table name")
        try:
            refuse_reserved_suffix(ref.name, what="Table name")
        except NameReservedError:
            if p.run_context is None:
                raise
            if environment_id is None:
                environment_id = self._find_environment(ref.environment).id
            if definition_for(deployed_definitions(self._session, environment_id), ref) is None:
                raise
            logger.warning("%s", recreated_warning(ref))

    def _stored_dropped_names(
        self,
        env: Environment,
        ref: TableRef,
        schema: Schema,
        *,
        creator: PrincipalRef,
        lakana_table: bool = False,
    ) -> frozenset[str] | None:
        """Find out whether a new table takes a name the catalog still holds for a dropped one.

        A table re-created under the name of a dropped table the catalog still holds (a
        rebuild's re-create, or one within its undo period) may keep the reserved suffix its
        name had (#963) and the columns that table had (#609); every other rule for new names
        applies. The tombstones are read only when one of the two is refused; a refusal stands
        when there is none.

        Parameters
        ----------
        env
            The environment.
        ref
            The new table.
        schema
            Its schema.
        creator
            Who creates it (`_check_new_table_name`).
        lakana_table
            The table is one Lakana names itself, a model's table of params or metrics, so a
            name ending in two underscores and a word is not refused (`check_new_name` instead
            of `_check_new_table_name`).

        Returns
        -------
        frozenset of str or None
            The dropped table's column names; `None` when the name and the columns meet the
            rules for new names.

        Raises
        ------
        ValidationError
            From `validate_path_component`, or from `_check_new_table_name` (`check_new_name`
            for `lakana_table`) or `refuse_hidden_column_names` when no dropped table holds
            the name.
        """
        validate_path_component(ref.name, what="Table name")
        check_new_name(ref.name, what="Table name")
        try:
            if not lakana_table:
                self._check_new_table_name(creator, ref, env.id)
            refuse_hidden_column_names(schema)
        except ValidationError as refused:
            stored = dropped_columns(self._session, env.id, ref.namespace, ref.name)
            if stored is None:
                raise
            if isinstance(refused, NameReservedError) and self._dropped_tracking_table(env, ref):
                raise
            return stored
        return None

    def _dropped_tracking_table(
        self, env: Environment, ref: TableRef, *, resolved: ResolvedStorage | None = None
    ) -> bool:
        """Say whether the newest dropped table of a name was a model's table of params or metrics.

        Such a name was Lakana's, not one a person named before #963, so its tombstone does not
        let anyone but the model commit take it again (`_stored_dropped_names`), nor a deploy
        (`DeployService._dropped_tracking_name`).

        Parameters
        ----------
        env
            The environment.
        ref
            The name.
        resolved
            The environment's storage, already resolved; `None` resolves it.

        Returns
        -------
        bool
            `True` when the dropped table's metadata carries a model's mark
            (`TRACKING_OF_PROPERTY`).

        Raises
        ------
        LakanaError
            In words, when the metadata cannot be read (`_tracking_metadata`).
        """
        row = dropped_row(self._session, env.id, ref.namespace, ref.name)
        location = None if row is None else row.get("metadata_location")
        if not isinstance(location, str):
            return False
        if resolved is None:
            resolved = self._storage.for_environment(ref.environment)
        metadata = self._tracking_metadata(ref, resolved.file_io, location)
        return TRACKING_OF_PROPERTY in metadata.properties

    @staticmethod
    def _tracking_metadata(ref: TableRef, file_io: FileIO, location: str) -> TableMetadata:
        """Read the metadata file of a table that may be a model's, every failure in words.

        The one place that words what goes wrong for the readers of a tracking table: the
        deploy, which stores the text, and the model commit. No text or log line has a path, a
        host or any of the file's content.

        Parameters
        ----------
        ref
            The table, for the message and the log line.
        file_io
            Reads the environment's storage.
        location
            The metadata file.

        Returns
        -------
        TableMetadata
            The metadata.

        Raises
        ------
        StorageUnavailableError
            If the storage did not answer (`TABLE_STORAGE_UNREACHABLE`).
        StorageRefusedError
            If it refused the environment's credentials (`TABLE_STORAGE_REFUSED`).
        LakanaError
            If the file is missing or broken (`TABLE_METADATA_UNREADABLE`).
        """
        try:
            return read_metadata(file_io, location)
        except Exception as exc:
            environment, cause = shown(ref.environment), type(exc).__name__
            failure = storage_failure(exc)
            if failure is None:
                logger.warning(
                    "The metadata of table %s in environment %s is missing or broken (%s).",
                    shown(ref.dotted()),
                    environment,
                    cause,
                )
                raise LakanaError(
                    TABLE_METADATA_UNREADABLE.format(
                        table=shown(ref.dotted()), environment=environment
                    )
                ) from None
            refused = failure == "refused"
            logger.warning(
                "The storage of environment %s %s while table %s was read (%s).",
                environment,
                "refused access" if refused else "could not be reached",
                shown(ref.name),
                cause,
                extra=log_event(
                    LogEvent.STORAGE_REFUSED if refused else LogEvent.STORAGE_UNREACHABLE
                ),
            )
            if refused:
                raise StorageRefusedError(
                    TABLE_STORAGE_REFUSED.format(environment=environment)
                ) from None
            raise StorageUnavailableError(
                TABLE_STORAGE_UNREACHABLE.format(environment=environment)
            ) from None

    def _lookup_table(self, ns: Namespace, name: str) -> Table | None:
        """Look up a table row within a namespace, without authorizing.

        Parameters
        ----------
        ns
            The owning namespace.
        name
            Table name.

        Returns
        -------
        Table or None
            The row, or `None` when it does not exist.
        """
        return self._session.execute(
            select(Table).where(Table.namespace_id == ns.id, Table.name == name)
        ).scalar_one_or_none()

    def _lock_unprotected_environment(self, name: str) -> Environment:
        """Lock an environment's row for a change and refuse a protected one.

        Parameters
        ----------
        name
            The environment's name.

        Returns
        -------
        Environment
            The locked row, refreshed from the database.

        Raises
        ------
        NotFoundError
            If no environment has that name (also when a concurrent delete wins the row lock).
        ValidationError
            If the environment is protected.
        """
        env = self._session.execute(
            select(Environment)
            .where(Environment.name == name)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        if env is None or env.deleted_at is not None:
            self._session.rollback()
            raise NotFoundError(f"No environment named {name!r}.")
        if env.is_protected:
            self._session.rollback()
            raise ValidationError(f"Environment {name!r} is protected.")
        return env

    def _release_session(self) -> None:
        """Give the session's database connection back to the pool before slow storage reads.

        The transaction must have held only reads: a rollback would drop a write silently.
        The session's write tracker (`_track_writes`) says whether anything was flushed or
        executed as a statement that writes since the transaction began, and any change still
        pending counts too.

        Raises
        ------
        RuntimeError
            If the transaction wrote. That is a bug in the caller, which must commit its
            writes before it asks for the release; nothing is rolled back.
        """
        session = self._session
        if session.info.get(_WROTE_KEY) or session.new or session.dirty or session.deleted:
            raise RuntimeError(
                "The database session was released for a slow storage read, but something was "
                "written in the transaction and a rollback would lose it. Commit the write "
                "before the call, or do not ask for the release."
            )
        session.rollback()

    def _track_writes(self) -> None:
        """Note on the session whether its transaction has written, once per session.

        Flushes and statements that write (Core `insert`, `update`, `delete`) set the note;
        the end of the session's outermost transaction clears it.
        """
        info = self._session.info
        if _TRACKED_KEY in info:
            return
        info[_TRACKED_KEY] = True

        def flushed(_session: Session, _context: object) -> None:
            info[_WROTE_KEY] = True

        def executed(state: ORMExecuteState) -> None:
            if state.statement.is_dml:
                info[_WROTE_KEY] = True

        def ended(_session: Session, transaction: SessionTransaction) -> None:
            if transaction.parent is None:
                info[_WROTE_KEY] = False

        event.listen(self._session, "after_flush", flushed)
        event.listen(self._session, "do_orm_execute", executed)
        event.listen(self._session, "after_transaction_end", ended)

    def _find_table(self, ref: TableRef) -> tuple[Namespace, Table]:
        """Resolve a table row from a reference, without authorizing.

        Parameters
        ----------
        ref
            The table reference.

        Returns
        -------
        tuple of (Namespace, Table)
            The owning namespace and the table row.

        Raises
        ------
        NotFoundError
            If the environment, namespace or table does not exist.
        """
        _, ns, row = self._find_table_in(ref)
        return ns, row

    def _find_table_in(self, ref: TableRef) -> tuple[Environment, Namespace, Table]:
        """Resolve a table row and its environment from a reference, without authorizing.

        Parameters
        ----------
        ref
            The table reference.

        Returns
        -------
        tuple of (Environment, Namespace, Table)
            The environment, the owning namespace and the table row.

        Raises
        ------
        NotFoundError
            If the environment, namespace or table does not exist.
        """
        found = self._session.execute(
            select(Environment, Namespace, Table)
            .join(Namespace, Namespace.environment_id == Environment.id)
            .join(Table, Table.namespace_id == Namespace.id)
            .where(
                Environment.name == ref.environment,
                LIVE_ENVIRONMENT,
                Namespace.path == ref.namespace.joined(),
                Table.name == ref.name,
            )
        ).one_or_none()
        if found is not None:
            env, ns, row = found
            return env, ns, row
        # Only for the message, which names the first part that is missing.
        self._find_namespace(self._find_environment(ref.environment), ref.namespace)
        raise NotFoundError(f"Table '{shown(ref.name)}' not found in {shown(str(ref.namespace))}.")

    def _find_tables(
        self, refs: Sequence[TableRef]
    ) -> list[tuple[TableRef, Environment, Namespace, Table]]:
        """Resolve many table rows: one lookup per environment and namespace, one per namespace.

        Parameters
        ----------
        refs
            The table references.

        Returns
        -------
        list of tuple
            ``(ref, environment, namespace, row)`` per reference that names a table, in order;
            a name that holds no table (dropped since it was listed) is left out.

        Raises
        ------
        NotFoundError
            If an environment or a namespace does not exist.
        """
        environments: dict[str, Environment] = {}
        namespaces: dict[tuple[str, NamespacePath], Namespace] = {}
        for ref in refs:
            if ref.environment not in environments:
                environments[ref.environment] = self._find_environment(ref.environment)
            key = (ref.environment, ref.namespace)
            if key not in namespaces:
                namespaces[key] = self._find_namespace(environments[ref.environment], ref.namespace)
        rows: dict[tuple[str, NamespacePath, str], Table] = {}
        for (environment, path), ns in namespaces.items():
            names = [
                ref.name for ref in refs if (ref.environment, ref.namespace) == (environment, path)
            ]
            for row in self._session.scalars(
                select(Table).where(Table.namespace_id == ns.id, Table.name.in_(names))
            ):
                rows[environment, path, row.name] = row
        return [
            (
                ref,
                environments[ref.environment],
                namespaces[ref.environment, ref.namespace],
                rows[ref.environment, ref.namespace, ref.name],
            )
            for ref in refs
            if (ref.environment, ref.namespace, ref.name) in rows
        ]

    def load_table(self, p: PrincipalRef, ref: TableRef) -> LoadedTable:
        """Load a table and its current Iceberg metadata.

        Parameters
        ----------
        p
            The acting principal.
        ref
            The table reference.

        Returns
        -------
        LoadedTable
            The table.

        Raises
        ------
        NotFoundError
            If the table does not exist, has no metadata pointer, or is a
            view or an artifact.
        NotPublishedError
            If the table's first build did not finish, or failed a blocking check, and no
            later run has published it. Raised only after the read grant passed, so it tells nobody
            who may not read the table that it exists.
        KeptAfterCheckError
            If the table was kept after a failed check and has not passed its checks since, and
            the reader is a task whose run is not one of the project that builds the table, or
            that is neither the table's own task, nor downstream of it in its run, nor the
            count of a check. Raised after the read grant passed and after the refusal above;
            never for a reader without a run context.
        PermissionDenied
            If the principal may not read this table.

        Notes
        -----
        The two entry points that read a table for a reader, the query path (through the
        worker's source resolution) and the Iceberg REST load, go through this method, so
        the refusal sits here. Code that reads a table's metadata without it does so for
        a reason: `describe_table` shows the state instead of refusing; writers and
        maintenance (`append`, `write_batches`, `commit_table`, `maintain`,
        `read_watermark`, `rename_table`) and the worker's own bookkeeping
        (`resolve_lineage_sources`, `python_tasks` reading its target) need the table to
        write or account for it, and return metadata, never rows or file locations.
        `load_table_at_check` is the one other reader: it reads the single snapshot that a
        stored check result recorded and states there why it does not refuse a table that is
        not published.
        """
        self._authz.authorize(
            p, Action.READ_TABLE, Securable.table_scope(ref.environment, ref.namespace, ref.name)
        )
        env, ns, row = self._find_table_in(ref)
        if row.table_type is TableType.VIEW:
            raise NotFoundError(
                f"{ref.dotted()} is a view; views have no Iceberg metadata and are not "
                "exposed over the Iceberg REST catalog."
            )
        if row.table_type is TableType.ARTIFACT:
            raise NotFoundError(_not_exposed_artifact_message(ref.dotted()))
        self._require_published(p, ref, row)
        self._require_not_kept(p, ref, ns, row)
        resolved = self._storage.for_environment(ref.environment, row=env)
        return self._to_loaded_table(ref, row, resolved=resolved)

    def load_table_at_check(
        self, p: PrincipalRef, ref: TableRef, *, check_result_id: uuid.UUID
    ) -> LoadedAt:
        """Load a table to read it at the snapshot a stored check result recorded.

        For showing the rows a check found, to a person. The table and the snapshot are read
        from the check result itself, never taken from the caller, so nothing but a snapshot a
        check read can be reached this way.

        Parameters
        ----------
        p
            The acting principal: the reader, never the run that checked.
        ref
            The table as the reader addresses it. The grant is decided for this name, and the
            name must hold the table the result is of.
        check_result_id
            The check result whose snapshot is to be read.

        Returns
        -------
        LoadedAt
            The table's current metadata with the snapshot to read and the columns of that
            snapshot.

        Raises
        ------
        PermissionDenied
            If the principal may not read the table `ref` names; decided before anything is
            looked up, so nothing below tells a caller without the grant whether the table,
            the result or the snapshot exists. Or, with the grant, if the principal has a run
            context or authenticated with a task token, bound to a task or not: the text is
            `CHECK_ROWS_NOT_FOR_A_TASK`.
        NotFoundError
            If the environment does not exist.
        CheckResultGoneError
            If the result is not bound to the named table: the environment of `ref` has no
            check result with this id, or the result names no table, or the name does not hold
            the table the result is of (it was dropped, or dropped and built again; or the
            result is of another table), or the name holds an artifact. One text for all of
            them, which names only the table as addressed.
        NoCheckedSnapshotError
            If the table's own result names no snapshot: nothing was checked that can be read.
        CheckedSnapshotGoneError
            If the table's own result names a snapshot that cannot be read: the row is not a
            managed table with metadata, or the metadata no longer holds the snapshot or the
            schema it names. The text names the table as addressed, the result's run and the
            environment.
        KeptAfterCheckError
            As `load_table` raises it. No caller can meet it today, because a principal with a
            run context is refused before; it stays so that the kept refusal does not depend
            on that.

        Notes
        -----
        The one reader of a table that does not go through `load_table`, and the one that does
        not refuse a table that is not published. Row filters and column masks are not applied
        here, as they are not in `load_table`: the query path resolves them for the reader, by
        the table's id, for this read as for any other.
        """
        self._authz.authorize(
            p, Action.READ_TABLE, Securable.table_scope(ref.environment, ref.namespace, ref.name)
        )
        # A blocking check keeps failing rows from everything downstream. A task that holds
        # the read grant on the table would get them here after all, so this read is for a
        # person's own query only. Refused before the result is looked up: a task learns
        # nothing about it.
        if p.run_context is not None or p.task_scope is not None:
            raise PermissionDenied(CHECK_ROWS_NOT_FOR_A_TASK)
        env = self._find_environment(ref.environment)
        ns = self._lookup_namespace(env, ref.namespace)
        row = None if ns is None else self._lookup_table(ns, ref.name)
        # Looked up in the environment of the name: a result of another environment is no
        # result here, whatever table id it carries.
        result = self._session.execute(
            select(CheckResult).where(
                CheckResult.id == check_result_id, CheckResult.environment_id == env.id
            )
        ).scalar_one_or_none()
        # Bound first, before anything of the result is told. The id says which table a check
        # read, and the grant above was decided for the name: both must mean one table. The
        # result's own table name is not compared, it goes stale with a rename. A table
        # dropped and created again under the name is another table, and so is any table the
        # result is not of. Every way of not being bound gets one answer that names only what
        # the caller named: whoever may read this table and holds the id of another table's
        # result learns neither its run, nor whether it has a snapshot, nor that it exists.
        # An artifact is never bound, whatever a result says: a check reads a table or a
        # view, so no result is an artifact's, and the answer for a name that holds one is
        # the answer for a name that holds no table.
        if (
            result is None
            or result.table_id is None
            or ns is None
            or row is None
            or row.id != result.table_id
            or row.table_type is TableType.ARTIFACT
        ):
            raise CheckResultGoneError(check_result_gone_message(ref.dotted()))
        # From here on the result is this table's own, and a text may name its run.
        if result.checked_snapshot_id is None:
            raise NoCheckedSnapshotError(no_checked_snapshot_message(result.run_id))
        gone = CheckedSnapshotGoneError(
            checked_snapshot_gone_message(ref.dotted(), result.run_id, ref.environment)
        )
        # A row without Iceberg metadata (a view, an external table, a table whose creation
        # has not finished) has no snapshot at all.
        if row.table_type is not TableType.ICEBERG or row.metadata_location is None:
            raise gone
        # No `_require_published` here, and only here. That refusal exists because a table
        # without a current snapshot would read as empty, which a consumer cannot tell from
        # "no data". This read never shows the table's current state: it shows the one
        # snapshot that a stored check result of this very table recorded, so it cannot be
        # mistaken for the table as published, and a snapshot no check read (a build that
        # failed before its checks, say) cannot be reached. Nothing is published by it
        # either: the row and the metadata are only read.
        self._require_not_kept(p, ref, ns, row)
        metadata = self._to_loaded_table(ref, row).metadata
        schema = _schema_of(metadata, result.checked_snapshot_id)
        if schema is None:
            raise gone
        return LoadedAt(
            ref=ref,
            metadata=metadata,
            snapshot_id=result.checked_snapshot_id,
            columns=schema.fields,
        )

    def _require_published(self, p: PrincipalRef, ref: TableRef, row: Table) -> None:
        """Refuse a read of a table that is not published (its first build failed).

        Parameters
        ----------
        p
            The reader: the text names only the checks it may see (`result_hider`).
        ref
            How the caller addressed the table.
        row
            The resolved catalog row; the caller already authorized `READ_TABLE` on it.

        Raises
        ------
        NotPublishedError
            If `row.unpublished_run_id` is set; the text names the failed checks and the run.
        """
        if row.unpublished_run_id is not None:
            raise NotPublishedError(
                not_published_message(
                    self._session,
                    ref.dotted(),
                    row.id,
                    row.unpublished_run_id,
                    ref.environment,
                    result_hider(self._session, self._authz, p, ref.environment),
                )
            )

    def _require_not_kept(self, p: PrincipalRef, ref: TableRef, ns: Namespace, row: Table) -> None:
        """Refuse a task a table that was kept after a failed check and has not passed since.

        A reader without a run context is never refused, unless it authenticated with a task
        token that is bound to no task: that is a task with no run, refused outright. The table
        keeps the failing data so that people can look at it. A task is one whose principal has a
        run context, in either form; both name the reading task run, and the note is the only
        thing that makes this method read it, its run's manifest and, for the worker's form, its
        query run. A
        context is not checked for being live here: it only ever narrows what its principal
        may read, so a stale one gains nothing.

        Parameters
        ----------
        p
            The acting principal; the caller already authorized `READ_TABLE` for it.
        ref
            How the caller addressed the table.
        ns
            The table's namespace.
        row
            The resolved catalog row.

        Raises
        ------
        KeptAfterCheckError
            If the row carries the note and the reader is a task without standing
            (`lakana_core.runs.kept.task_may_read`): its run is not one of the project that
            builds the table, or it is neither the table's own task, nor downstream of it in
            its run, nor the count of a check. The text names the check, the run and the way
            out.
        """
        if row.kept_run_id is None:
            return
        context = p.run_context
        if context is None and p.task_scope is None:
            return
        if context is not None and task_may_read(
            self._session,
            context.task_run_id,
            context.query_run_id,
            ns.environment_id,
            table_target(ref),
        ):
            return
        # Only tasks are refused, and a task's error reaches every reader of its run: the text
        # names no generated reference check (`result_hider`).
        check = shown_kept_check(
            self._session, row, result_hider(self._session, self._authz, p, ref.environment)
        )
        refused = refused_message(row, ref.dotted(), ref.environment, check)
        if context is None:
            # A task token bound to no task has no run to stand on: refused like a task that
            # has no standing, and told what a person who holds one does instead.
            raise KeptAfterCheckError(f"{refused} {_KEPT_ADVICE_FOR_A_PERSON}")
        raise KeptAfterCheckError(refused)

    def load_table_row(self, p: PrincipalRef, ref: TableRef) -> Table:
        """Fetch a table's raw catalog row: ICEBERG, EXTERNAL, VIEW or ARTIFACT.

        Unlike `load_table`, this never reads Iceberg metadata, so it works
        for `EXTERNAL` tables too, which have none. Exists for a caller that
        needs to know `table_type` before deciding how to read a table at
        all — `load_table` remains the right call once a caller already
        knows a table is `ICEBERG` and wants its parsed metadata.

        Parameters
        ----------
        p
            The acting principal.
        ref
            The table reference.

        Returns
        -------
        Table
            The raw catalog row.

        Raises
        ------
        NotFoundError
            If the table does not exist.
        PermissionDenied
            If the principal may not read this table.
        """
        self._authz.authorize(
            p, Action.READ_TABLE, Securable.table_scope(ref.environment, ref.namespace, ref.name)
        )
        _, row = self._find_table(ref)
        return row

    def describe_table(
        self,
        p: PrincipalRef,
        ref: TableRef,
        *,
        languages: Sequence[str] = (),
        view_sql_window_minutes: int | None = None,
        with_actions: bool = True,
    ) -> TableDescription:
        """Describe a table, an external table or a view for the platform API.

        Parameters
        ----------
        p
            The acting principal.
        ref
            The table reference.
        languages
            The reader's languages, most wanted first; empty: the main language.
        view_sql_window_minutes
            `LAKANA_AUDIT__VIEW_WINDOW_MINUTES`, from a route that shows a view's SQL. `None`
            (an internal caller that needs only the columns) never returns a view's SQL and
            records nothing.
        with_actions
            Fill `defined_by` and `actions` (one read of the deployed definitions, one rights
            batch). `False` leaves them empty: for a caller that needs only the columns, and for
            a list that fills every row at once with `with_row_actions`.

        Returns
        -------
        TableDescription
            Its kind, columns, and — per kind — its metadata location or its
            SQL and references.

        Raises
        ------
        NotFoundError
            If it does not exist.
        PermissionDenied
            If `p` may not read it.
        AuditUnavailableError
            If a view's SQL passed the content gate but its `SOURCE_VIEWED` row could not be
            written; nothing is returned.

        Notes
        -----
        A view's SQL is the text of the asset that defines it, so it is shown only under the
        content gate of "Defined in" (#587): READ_ENVIRONMENT, read on every table it
        references, none of them a view, no row filter or column mask on any of them, and no
        file read. A refused reader gets `content_reason` ``"restricted"``; a shown text is
        recorded as `SOURCE_VIEWED` first (`record_view_sql_view`).

        A view's `sql` and `references` name every table it reads, so
        READ_TABLE on the view alone is not enough to show them: a
        principal can hold READ on a view without READ on what it
        references (grants are per-securable; only the *creator* is
        required to hold READ on every reference, and only at creation
        time). Showing the SQL text to such a reader would disclose a
        table's existence and exact name — the same class of leak the
        lineage API guards against for the lineage API. `sql`/`references` are
        included only if `p` holds READ_TABLE on every reference right
        now; otherwise both are empty and `hidden_references` reports how
        many were withheld.

        The glossary terms need ``READ_ENVIRONMENT`` besides the table's
        ``READ_TABLE``; without it they are left out.
        """
        self._authz.authorize(
            p, Action.READ_TABLE, Securable.table_scope(ref.environment, ref.namespace, ref.name)
        )
        env, namespace, row = self._find_table_in(ref)
        (described,) = self._describe_found(
            p,
            [(ref, env, namespace, row)],
            languages=languages,
            view_sql_window_minutes=view_sql_window_minutes,
        )
        if not with_actions:
            return described
        ((defined_by, actions),) = self._row_actions(
            p, [(ref, described.kind, row.owner_id, namespace.environment_id)]
        )
        return replace(described, defined_by=defined_by, actions=actions)

    def columns_at_snapshot(
        self, p: PrincipalRef, ref: TableRef, snapshot_id: int
    ) -> list[str] | None:
        """Name the top-level columns a table had at one of its snapshots.

        For a reader that must judge what a read of that snapshot returned (a model's training
        read), not the table as it is now: the columns come from the schema the snapshot was
        written with.

        Parameters
        ----------
        p
            The acting principal; needs `READ_TABLE`.
        ref
            The table.
        snapshot_id
            The snapshot.

        Returns
        -------
        list of str or None
            The columns in order; `None` for a row without Iceberg metadata (a view, an external
            table) and when the metadata no longer holds the snapshot or its schema.

        Raises
        ------
        NotFoundError
            If the table does not exist.
        PermissionDenied
            If `p` may not read it.
        """
        self._authz.authorize(
            p, Action.READ_TABLE, Securable.table_scope(ref.environment, ref.namespace, ref.name)
        )
        _, _, row = self._find_table_in(ref)
        if row.table_type is not TableType.ICEBERG or row.metadata_location is None:
            return None
        schema = _schema_of(self._to_loaded_table(ref, row).metadata, snapshot_id)
        return None if schema is None else [field.name for field in schema.fields]

    def describe_tables(
        self,
        p: PrincipalRef,
        refs: Sequence[TableRef],
        *,
        languages: Sequence[str] = (),
        view_sql_window_minutes: int | None = None,
    ) -> list[TableDescription]:
        """Describe the rows of a list at once: what `describe_table` gives each, in a batch.

        The rights (`READ_TABLE` per row, `READ_ENVIRONMENT` per environment) are asked in one
        `permits_each` batch each, without an audit event, and a row `p` may not read is left
        out, as if it did not exist. The rows, their texts, translations, models, glossary terms,
        facts, retentions (one read of the deployed manifests per environment) and actions (one
        read of the definitions and one rights batch) are read once per request, so the
        statements of a list of plain tables do not grow with its rows (#622). What still costs
        per row: a view's references and its content gate, the message of a table that is not
        published or kept, and the read rights and newest checks of a table that declares a
        model.

        Parameters
        ----------
        p
            The reader.
        refs
            The rows, as the list names them.
        languages
            The reader's languages, most wanted first; empty: the main language.
        view_sql_window_minutes
            As for `describe_table`.

        Returns
        -------
        list of TableDescription
            One per row `p` may read that still exists, in order, with `defined_by` and
            `actions`; equal to what `describe_table` gives each.

        Raises
        ------
        NotFoundError
            If an environment or a namespace of `refs` does not exist.
        AuditUnavailableError
            If a view's SQL passed the content gate but its `SOURCE_VIEWED` row could not be
            written; nothing is returned.
        """
        if not refs:
            return []
        readable = permits_each(
            self._authz,
            p,
            [
                (Action.READ_TABLE, Securable.table_scope(ref.environment, ref.namespace, ref.name))
                for ref in refs
            ],
        )
        found = self._find_tables([ref for ref, ok in zip(refs, readable, strict=True) if ok])
        described = self._describe_found(
            p, found, languages=languages, view_sql_window_minutes=view_sql_window_minutes
        )
        filled = self._row_actions(
            p,
            [
                (d.ref, d.kind, row.owner_id, ns.environment_id)
                for d, (_, _, ns, row) in zip(described, found, strict=True)
            ],
        )
        return [
            replace(d, defined_by=defined_by, actions=actions)
            for d, (defined_by, actions) in zip(described, filled, strict=True)
        ]

    def _describe_found(
        self,
        p: PrincipalRef,
        found: Sequence[tuple[TableRef, Environment, Namespace, Table]],
        *,
        languages: Sequence[str],
        view_sql_window_minutes: int | None,
    ) -> list[TableDescription]:
        """Describe rows `p` may read, without their actions, reading what they share once.

        Parameters
        ----------
        p
            The reader, who may read every row.
        found
            ``(ref, environment, namespace, row)`` per row.
        languages
            The reader's languages, most wanted first.
        view_sql_window_minutes
            As for `describe_table`.

        Returns
        -------
        list of TableDescription
            In order, with `defined_by` and `actions` empty.
        """
        if not found:
            return []
        session = self._session
        now = db_now(session)
        environments = {env.name: env for _, env, _, _ in found}
        storages: dict[str, ResolvedStorage] = {}
        hiders = {name: result_hider(session, self._authz, p, name) for name in environments}
        withheld = {
            name: ReferenceCheckFilter(session, self._authz, p, name) for name in environments
        }
        sees_terms = dict(
            zip(
                environments,
                permits_each(
                    self._authz,
                    p,
                    [
                        (Action.READ_ENVIRONMENT, Securable.environment_scope(name))
                        for name in environments
                    ],
                ),
                strict=True,
            )
        )
        rows = [row for *_, row in found]
        translations = translations_of(session, rows)
        stored_columns = stored_column_texts(session, [row.id for row in rows])
        models = read_table_models(session, rows)
        expiries: dict[uuid.UUID, datetime | None] = {}
        terms: dict[tuple[str, str], TableTerms] = {}
        for name, env in environments.items():
            managed = [
                (row, ref)
                for ref, _, _, row in found
                if ref.environment == name and row.table_type is TableType.ICEBERG
            ]
            if managed:
                for (row, _), retention in zip(
                    managed, describe_retentions(session, env, managed), strict=True
                ):
                    expiries[row.id] = retention.expires_at
            if sees_terms[name]:
                dotted = [
                    ".".join((*ref.namespace.parts, ref.name))
                    for ref, *_ in found
                    if ref.environment == name
                ]
                for key, value in tables_terms(
                    session, env.id, dotted, languages, self._main_language
                ).items():
                    terms[name, key] = value
        facts = table_facts(
            session, self._authz, p, [(ref.environment, row) for ref, _, _, row in found], now=now
        )
        warning = now + timedelta(days=self._expiry_warning_days)

        def in_storage(row: Table) -> bool:
            """Say whether a row is described from a metadata file.

            Parameters
            ----------
            row
                The row.

            Returns
            -------
            bool
                Whether it is a managed table that has one.
            """
            return row.table_type is TableType.ICEBERG and row.metadata_location is not None

        files: list[tuple[FileIO, str]] = []
        for ref, _, _, row in found:
            if row.table_type is TableType.ICEBERG and ref.environment not in storages:
                storages[ref.environment] = self._storage.for_environment(ref.environment)
            if row.metadata_location is not None and in_storage(row):
                files.append((storages[ref.environment].file_io, row.metadata_location))
        described_rows: list[TableDescription] = []
        with contextlib.closing(read_metadata_ahead(files)) as reads:
            for ref, _, _, row in found:
                read = next(reads) if in_storage(row) else None
                described = self._gate_view_sql(
                    p,
                    ref,
                    row,
                    self._describe_row(
                        p,
                        ref,
                        row,
                        resolved=storages.get(ref.environment),
                        hides=hiders[ref.environment],
                        read=read,
                    ),
                    view_sql_window_minutes,
                )
                described_rows.append(
                    self._assemble_description(
                        p,
                        ref,
                        row,
                        described,
                        chooser=TextChooser(
                            row.text_language or self._main_language,
                            languages,
                            translations[row.id],
                        ),
                        stored_columns=stored_columns[row.id],
                        model=models[row.id],
                        withheld=withheld[ref.environment],
                        expires_at=expiries.get(row.id),
                        warning=warning,
                        terms=terms.get(
                            (ref.environment, ".".join((*ref.namespace.parts, ref.name))),
                            TableTerms(),
                        ),
                        facts=facts[row.id],
                    )
                )
        return described_rows

    def _assemble_description(
        self,
        p: PrincipalRef,
        ref: TableRef,
        row: Table,
        described: TableDescription,
        *,
        chooser: TextChooser,
        stored_columns: Mapping[str, ColumnDescription],
        model: TableModel | None,
        withheld: ReferenceCheckFilter,
        expires_at: datetime | None,
        warning: datetime,
        terms: TableTerms,
        facts: TableFacts,
    ) -> TableDescription:
        """Complete one row's description from what `_describe_found` read for every row.

        Parameters
        ----------
        p
            The reader.
        ref
            The table reference.
        row
            Its row.
        described
            What `_describe_row` gave, after the view's content gate.
        chooser
            The reader's chooser over the row's own texts.
        stored_columns
            The row's stored column texts.
        model
            Its model, or `None`.
        withheld
            The reference check filter of its environment.
        expires_at
            When a managed table expires, or `None`.
        warning
            The end of the expiry warning window.
        terms
            Its glossary terms; empty for a reader without `READ_ENVIRONMENT`.
        facts
            Its owner, readers and health word.

        Returns
        -------
        TableDescription
            The description, with `defined_by` and `actions` empty.
        """
        description = chooser.choose(
            "table", "", "description", row.description_project, row.description_edited
        )
        label = chooser.choose("table", "", "label", row.label_project, row.label_edited)
        columns = column_texts(
            self._session,
            row.id,
            (c.name for c in described.columns),
            chooser,
            stored=stored_columns,
        )
        model_shown = model_view_of(
            self._session,
            model,
            row,
            ref,
            lambda target: self.can_read_table(p, target),
            withheld.hides,
            texts=chooser,
        )
        keys = [
            ("table", "", field)
            for field, project, edited in (
                ("label", row.label_project, row.label_edited),
                ("description", row.description_project, row.description_edited),
                ("grain", row.model_grain, None),
            )
            if project is not None or edited is not None
        ]
        keys += columns.keys
        keys += list(model_shown.measure_keys) if model_shown is not None else []
        # 0 turns the warning off, also for a table already due.
        expires_soon = (
            self._expiry_warning_days > 0 and expires_at is not None and expires_at <= warning
        )
        return replace(
            described,
            owner=facts.owner,
            created_at=row.created_at,
            last_read_at=facts.last_read_at,
            readers_7d=facts.readers_7d,
            health_summary=facts.health_summary,
            # The API shows no size without a write, as the list does.
            size_bytes=None if described.last_write_at is None else described.size_bytes,
            terms=terms.table,
            column_terms=dict(terms.columns),
            description=None if description is None else description.text,
            description_source=None if description is None else description.source,
            description_language=None if description is None else description.language,
            label=None if label is None else label.text,
            label_source=None if label is None else label.source,
            label_language=None if label is None else label.language,
            column_descriptions=columns.descriptions,
            column_labels=columns.labels,
            language=chooser.requested,
            main_language=chooser.main,
            translations=chooser.coverage(keys),
            expires_at=expires_at,
            expires_soon=expires_soon,
            model=model_shown,
        )

    def with_row_actions(
        self, p: PrincipalRef, described: Sequence[TableDescription]
    ) -> list[TableDescription]:
        """Fill `defined_by` and `actions` of many descriptions at once.

        For a list that describes its rows with ``with_actions=False``: one read of the rows'
        owners, one read of the deployed definitions per environment, and one rights batch,
        however many rows there are.

        Parameters
        ----------
        p
            The reader; each description must be one `describe_table` gave `p`.
        described
            The descriptions.

        Returns
        -------
        list of TableDescription
            The same descriptions, filled, in order. A table dropped since it was described is
            returned as it was, without `defined_by` and `actions`.
        """
        rows = {
            table_id: (owner_id, environment_id)
            for table_id, owner_id, environment_id in self._session.execute(
                select(Table.id, Table.owner_id, Namespace.environment_id)
                .join(Namespace, Namespace.id == Table.namespace_id)
                .where(Table.id.in_([d.id for d in described]))
            )
        }
        present = [d for d in described if d.id in rows]
        filled = self._row_actions(
            p, [(d.ref, d.kind, rows[d.id][0], rows[d.id][1]) for d in present]
        )
        fill = {
            d.id: (defined_by, actions)
            for d, (defined_by, actions) in zip(present, filled, strict=True)
        }
        # A table dropped since it was described keeps its bare row: nothing to offer on it.
        return [
            replace(d, defined_by=fill[d.id][0], actions=fill[d.id][1]) if d.id in fill else d
            for d in described
        ]

    def row_actions(
        self, p: PrincipalRef, ref: TableRef
    ) -> tuple[DefiningFile | None, tuple[str, ...]]:
        """Say which file owns a table and what `p` may do with it, for a create or a restore.

        The answer of a create or an undrop is the only one given to a caller who may not read
        the table, so the file is left out unless `p` holds `READ_TABLE` on it (ruling 2).

        Parameters
        ----------
        p
            The caller.
        ref
            The table, as it is now.

        Returns
        -------
        tuple
            The owning file (or `None`) and the action words.

        Raises
        ------
        NotFoundError
            If the table does not exist.
        """
        namespace, row = self._find_table(ref)
        ((defined_by, actions),) = self._row_actions(
            p, [(ref, table_kind(row.table_type), row.owner_id, namespace.environment_id)]
        )
        return defined_by, actions

    def _row_actions(
        self,
        p: PrincipalRef,
        rows: Sequence[tuple[TableRef, str, uuid.UUID | None, uuid.UUID]],
    ) -> list[tuple[DefiningFile | None, tuple[str, ...]]]:
        """Read the definitions once per environment and ask every row's rights in one batch.

        Parameters
        ----------
        p
            The reader.
        rows
            ``(ref, kind, owner_id, environment_id)`` per row.

        Returns
        -------
        list of tuple
            Per row, the owning file (`owned_by_git`, else `None`) and the action words.
        """
        definitions = {
            environment_id: deployed_definitions(self._session, environment_id)
            for environment_id in dict.fromkeys(env for *_, env in rows)
        }
        found = [definition_for(definitions[env], ref) for ref, _, _, env in rows]
        answers = readable_table_actions_each(
            self._authz,
            p,
            [
                (ref, kind, owner_id, file is not None)
                for (ref, kind, owner_id, _), file in zip(rows, found, strict=True)
            ],
        )
        # The file is named only to a reader of the row (ruling 2), whoever calls this.
        return [
            (file if readable and owned_by_git(file, kind) else None, allowed)
            for (_, kind, _, _), file, (readable, allowed) in zip(rows, found, answers, strict=True)
        ]

    def table_references(self, p: PrincipalRef, ref: TableRef) -> TableReferences:
        """Show what a table's header says it references, and which tables reference it.

        These are the references the model declares, not lineage. A reference whose target, or
        whose referencing table, `p` may not read is counted, never named; a missing target is
        counted the same way for such a reader, so the answer never says whether it exists.

        Parameters
        ----------
        p
            The acting principal.
        ref
            The table reference.

        Returns
        -------
        TableReferences
            Both directions, as `p` may see them.

        Raises
        ------
        NotFoundError
            If the table does not exist.
        PermissionDenied
            If `p` may not read it.
        """
        self._authz.authorize(
            p, Action.READ_TABLE, Securable.table_scope(ref.environment, ref.namespace, ref.name)
        )
        _, row = self._find_table(ref)
        return references_view(
            self._session, row, ref, lambda target: self.can_read_table(p, target)
        )

    def table_retention(self, p: PrincipalRef, ref: TableRef) -> TableRetention:
        """Show a managed table's retention, where it comes from and when the table expires.

        Parameters
        ----------
        p
            The acting principal.
        ref
            The table reference.

        Returns
        -------
        TableRetention
            The retention.

        Raises
        ------
        NotFoundError
            If the table does not exist.
        PermissionDenied
            If `p` may not read it.
        ValidationError
            If it is not a managed table.
        """
        self._authz.authorize(
            p, Action.READ_TABLE, Securable.table_scope(ref.environment, ref.namespace, ref.name)
        )
        _, row = self._find_table(ref)
        if row.table_type is not TableType.ICEBERG:
            raise ValidationError(NOT_MANAGED_MESSAGE.format(table=shown(ref.dotted())))
        return describe_retention(self._session, self._find_environment(ref.environment), row, ref)

    def set_table_retention(
        self,
        p: PrincipalRef,
        ref: TableRef,
        *,
        days: int | None = None,
        on: date | None = None,
        never: bool = False,
    ) -> TableRetention:
        """Set when a managed table expires: `days` after its last activity, `on` a day, or `never`.

        Who may: the table's owner always. Anyone else needs `DROP_TABLE` to set a retention
        that makes the table expire earlier than it would now (or at all, when it would not),
        and `WRITE_TABLE` to make it expire later or never. Whoever a row filter or column mask on
        the table applies to, the owner included, also needs the `ADMIN` role on the instance for a
        retention that lets the table go earlier (`lets_go_earlier`), as they do to drop it. The
        change is the table's activity,
        so a retention by days counts from now. One `TABLE_RETENTION_SET` (or, for `never`,
        `TABLE_RETENTION_CLEARED`) audit event records it.

        Parameters
        ----------
        p
            The acting principal.
        ref
            The table reference.
        days
            Expire this many days (1 to 3,650) after the table's last activity.
        on
            Expire from midnight UTC of this day on; it must be after today.
        never
            Never expire, whatever the environment's retention says.

        Returns
        -------
        TableRetention
            The retention now.

        Raises
        ------
        NotFoundError
            If the table does not exist and `p` may write where it would be.
        PermissionDenied
            Without the right the change needs; with the code ``policy_applies_to_you`` when a
            policy on the table applies to `p` and only an administrator may make the change.
        ValidationError
            Unless exactly one valid rule is given; for anything but a managed table; and for
            `days` or `on` in a protected environment, whose tables never expire.
        """
        now = db_now(self._session)
        check_rule(days=days, on=on, never=never, today=now.date())
        scope = Securable.table_scope(ref.environment, ref.namespace, ref.name)
        try:
            _, row = self._find_table(ref)
        except NotFoundError:
            self._authz.authorize(p, Action.WRITE_TABLE, scope)
            raise
        env = self._find_environment(ref.environment)
        after = None if never else expiry_time(days=days, on=on, activity=now, floor=None)
        shortened = self._expires_earlier(row, env, after)
        if row.owner_id != p.id:
            self._authz.authorize(p, Action.DROP_TABLE if shortened else Action.WRITE_TABLE, scope)
        if row.table_type is not TableType.ICEBERG:
            raise ValidationError(NOT_MANAGED_MESSAGE.format(table=shown(ref.dotted())))
        if env.is_protected and not never:
            raise ValidationError(PROTECTED_TABLE_MESSAGE.format(environment=shown(env.name)))
        row = self._lock_table_row(ref, row.id)
        allowed_for, shortened = shortened, self._expires_earlier(row, env, after)
        if shortened and not allowed_for and row.owner_id != p.id:
            self._authz.authorize(p, Action.DROP_TABLE, scope)
        if lets_go_earlier(row, env, days=days, on=on, shortened=shortened):
            refuse_letting_go_of_own_policies(
                self._session, self._authz, p, scope, Action.DROP_TABLE, row.id
            )
        previous = {
            "days": row.retention_days,
            "on": None if row.retention_on is None else row.retention_on.isoformat(),
            "never": row.retention_never,
        }
        row.retention_days, row.retention_on, row.retention_never = days, on, never
        row.retention_set_by, row.retention_set_at = p.id, now
        AuditService(self._session).record(
            p.id,
            AuditEventType.TABLE_RETENTION_CLEARED if never else AuditEventType.TABLE_RETENTION_SET,
            securable=scope,
            detail={
                "table_id": str(row.id),
                "days": days,
                "on": None if on is None else on.isoformat(),
                "shortened": shortened,
                "previous": previous,
                "expires_at": None if after is None else after.isoformat(),
            },
        )
        self._session.commit()
        return describe_retention(self._session, env, row, ref)

    def _expires_earlier(self, row: Table, env: Environment, after: datetime | None) -> bool:
        """Say whether a table would expire earlier than it does now.

        Parameters
        ----------
        row
            The table, with the retention in force.
        env
            Its environment.
        after
            The new expiry; `None` for never.

        Returns
        -------
        bool
            Whether `after` comes before the expiry now, or is the first one.
        """
        if after is None:
            return False
        before = planned_expiry(row, env, last_reads(self._session, [row.id]).get(row.id))
        return before is None or after < before

    def set_environment_retention(
        self, p: PrincipalRef, name: str, days: int | None
    ) -> Environment:
        """Set the retention of an environment's tables that set none of their own, or turn it off.

        Needs `MANAGE_ENVIRONMENT` on the environment, and the `ADMIN` role on the instance to
        set or shorten it while a row filter or column mask on a table it applies to applies to
        `p`. A table then expires `days` after its last activity, and never earlier than `days`
        after this change. One
        `ENVIRONMENT_RETENTION_SET` audit event records it, with `days: null` for off.

        Parameters
        ----------
        p
            The acting principal.
        name
            Environment name.
        days
            1 to 3,650 days, or `None` to turn it off.

        Returns
        -------
        Environment
            The environment.

        Raises
        ------
        NotFoundError
            If no environment has that name.
        PermissionDenied
            Without `MANAGE_ENVIRONMENT` on it; with the code ``policy_applies_to_you`` when only
            an administrator may set or shorten it.
        ValidationError
            If `days` is out of range, or the environment is protected (turning it off is
            allowed there).
        """
        scope = Securable.environment_scope(name)
        self._authz.authorize(p, Action.MANAGE_ENVIRONMENT, scope)
        self._find_environment(name)
        if days is not None:
            check_days(days, "An environment's retention")
        env = self._lock_live_environment(name)
        if days is not None and env.is_protected:
            self._session.rollback()
            raise ValidationError(
                fill_message(PROTECTED_ENVIRONMENT_MESSAGE, environment=shown(name))
            )
        previous = env.retention_days
        if days is not None and (previous is None or days < previous):
            refuse_letting_go_of_own_policies(
                self._session,
                self._authz,
                p,
                scope,
                Action.MANAGE_ENVIRONMENT,
                governed_tables(env.id),
            )
        env.retention_days = days
        env.retention_set_by, env.retention_set_at = p.id, db_now(self._session)
        AuditService(self._session).record(
            p.id,
            AuditEventType.ENVIRONMENT_RETENTION_SET,
            securable=Securable.environment_scope(name),
            detail={"days": days, "previous_days": previous},
        )
        self._session.commit()
        return env

    def list_expiring_tables(
        self,
        p: PrincipalRef,
        environment: str,
        *,
        within_days: int,
        namespace: NamespacePath | None = None,
        limit: int = LIST_LIMIT_DEFAULT,
        cursor: str | None = None,
        sort: str | None = None,
        order: str | None = None,
    ) -> Page[TableRetention]:
        """List the managed tables of an environment that expire within some days, soonest first.

        Parameters
        ----------
        p
            The acting principal.
        environment
            Environment name.
        within_days
            The window, 1 to 3,650 days from now; a table already due is listed too.
        namespace
            When given, only the tables of this namespace and of the ones beneath it.
        limit
            The page size, 1 to 1,000.
        cursor
            The `next_cursor` of the previous page; send the same sort with every page.
        sort
            What the list is sorted by: ``expires`` (the default, then by dotted name) or
            ``name`` (the table's name in any letter case, then its namespace).
        order
            ``asc`` or ``desc``; ``asc`` by default.

        Returns
        -------
        Page of TableRetention
            The tables `p` may read whose expiry falls within the window; a table that never
            expires (a protected environment, a deployed project's asset) is not listed. What
            `p` may not read is left out before the cursor applies, so a forged cursor reveals
            nothing more.

        Raises
        ------
        NotFoundError
            If no environment has that name.
        PermissionDenied
            Without `READ_ENVIRONMENT` on it.
        ValidationError
            If `within_days` or `limit` is out of range, `sort` or `order` is unknown, or
            `cursor` is not one this list issued in this sort.
        """
        check_days(within_days, "The window")
        self._authz.authorize(p, Action.READ_ENVIRONMENT, Securable.environment_scope(environment))
        chosen = parse_sort(sort, order, EXPIRING_SORTS, "expires")
        env = self._find_environment(environment)
        until = db_now(self._session) + timedelta(days=within_days)
        found = describe_retentions(self._session, env, retention_candidates(self._session, env))
        due = [
            entry
            for entry in found
            if entry.expires_at is not None
            and entry.expires_at <= until
            and (
                namespace is None
                or entry.ref.namespace.parts[: len(namespace.parts)] == namespace.parts
            )
            and self.can_read_table(p, entry.ref)
        ]
        return page_sorted_in_python(
            due,
            kind="expiring_tables",
            sort=chosen,
            default=ListSort("expires", descending=False),
            keys=_EXPIRING_KEYS,
            limit=limit,
            cursor=cursor,
        )

    def table_health(
        self,
        p: PrincipalRef,
        ref: TableRef,
        *,
        days: int,
        now: datetime,
        with_readers: bool = True,
    ) -> TableHealth:
        """Show a table's last maintenance, newest check results, readers and health signals.

        The signals' values are hidden as `health_read` says.

        Parameters
        ----------
        p
            The acting principal.
        ref
            The table reference.
        days
            The window of the readers in days, already checked against the kept period.
        now
            The present time.
        with_readers
            `False` leaves the readers out: no lookup, no `ACTIVITY_VIEWED` row, whoever `p` is.

        Returns
        -------
        TableHealth
            The health. `readers` is `None` unless `with_readers` and `p` may see grants
            (`MANAGE_GRANT` and the `ADMIN` role, as for the grants listing).

        Raises
        ------
        NotFoundError
            If the table does not exist.
        PermissionDenied
            If `p` may not read it.
        AuditUnavailableError
            If the readers name someone other than `p` and the `ACTIVITY_VIEWED` row could not
            be written; nothing is returned.
        """
        scope = Securable.table_scope(ref.environment, ref.namespace, ref.name)
        self._authz.authorize(p, Action.READ_TABLE, scope)
        _, row = self._find_table(ref)
        shown = None
        if with_readers and may_see_grants(self._session, self._authz, p):
            shown = readers(self._session, row.id, days=days, now=now)
            others = sum(1 for reader in shown if reader.principal != p.name)
            record_view(
                sessions_like(self._session),
                p,
                View.TABLE_READERS,
                scope,
                None,
                ViewDetail(
                    filters={"days": days},
                    rows_shown=len(shown),
                    others_shown=others,
                    distinct_others=others,
                ),
                config=self._view_audit,
            )
        withheld = ReferenceCheckFilter(self._session, self._authz, p, ref.environment)
        every = latest_checks(self._session, row.id)
        checks = [c for c in every if not withheld.hides(c.run_id, c.name, c.generated)]
        maintenance, compaction = last_runs(self._session, row.id)
        return TableHealth(
            days=days,
            last_maintenance=maintenance,
            last_compaction=compaction,
            checks=checks,
            readers=shown,
            hidden_checks=len(every) - len(checks),
            signals=current_signals(
                self._session,
                row.id,
                ref.dotted(),
                self._health_visibility(p, ref, row),
                drift=row.drift_config is not None,
            ),
        )

    def table_health_signals(
        self,
        p: PrincipalRef,
        ref: TableRef,
        *,
        days: int,
        signal: str | None,
        column: str | None,
        limit: int,
        cursor: str | None,
        now: datetime,
    ) -> Page[SignalView]:
        """List the history of a table's health signals, newest first.

        Parameters
        ----------
        p
            The acting principal.
        ref
            The table reference.
        days
            How far back, already checked against the kept period.
        signal
            Only this signal.
        column
            Only this column.
        limit
            The most rows of the page.
        cursor
            Where the previous page ended.
        now
            The present time.

        Returns
        -------
        Page of SignalView
            One page; values hidden as `health_read` says.

        Raises
        ------
        PermissionDenied
            If `p` may not read the table; checked before anything is read.
        NotFoundError
            If the table does not exist.
        ValidationError
            If `signal` is not a signal, or the cursor is not one of this list.
        """
        scope = Securable.table_scope(ref.environment, ref.namespace, ref.name)
        self._authz.authorize(p, Action.READ_TABLE, scope)
        if signal is not None and signal not in SIGNALS:
            raise ValidationError(UNKNOWN_SIGNAL_MESSAGE.format(signal=shown(signal)))
        _, row = self._find_table(ref)
        return signal_history(
            self._session,
            row.id,
            ref.dotted(),
            self._health_visibility(p, ref, row),
            since=now - timedelta(days=days),
            signal=signal,
            column=column,
            limit=limit,
            cursor=cursor,
        )

    def table_profiles(
        self, p: PrincipalRef, ref: TableRef, *, limit: int, cursor: str | None
    ) -> Page[TableProfileView]:
        """List a table's drift profiles, newest snapshot first, without their columns.

        Parameters
        ----------
        p
            The acting principal.
        ref
            The table reference.
        limit
            The most profiles of the page.
        cursor
            Where the previous page ended.

        Returns
        -------
        Page of TableProfileView
            One page.

        Raises
        ------
        PermissionDenied
            If `p` may not read the table; checked before anything is read.
        NotFoundError
            If the table does not exist.
        ValidationError
            If the cursor is not one of this list.
        """
        scope = Securable.table_scope(ref.environment, ref.namespace, ref.name)
        self._authz.authorize(p, Action.READ_TABLE, scope)
        _, row = self._find_table(ref)
        return list_table_profiles(self._session, row.id, limit=limit, cursor=cursor)

    def table_profile(self, p: PrincipalRef, ref: TableRef, snapshot_id: int) -> TableProfileView:
        """Show a table's drift profile of one snapshot, the values `p` may not see left out.

        Parameters
        ----------
        p
            The acting principal.
        ref
            The table reference.
        snapshot_id
            The snapshot.

        Returns
        -------
        TableProfileView
            The profile with its columns; hidden as `health_read` hides a ``drift`` signal.

        Raises
        ------
        PermissionDenied
            If `p` may not read the table; checked before anything is read, so a missing and
            an existing profile are refused alike.
        NotFoundError
            If the table does not exist, or has no profile of the snapshot
            (``table_profile_not_found``).
        """
        scope = Securable.table_scope(ref.environment, ref.namespace, ref.name)
        self._authz.authorize(p, Action.READ_TABLE, scope)
        _, row = self._find_table(ref)
        return get_table_profile(
            self._session,
            row.id,
            snapshot_id,
            self._health_visibility(p, ref, row),
            table=shown(ref.dotted()),
            environment=shown(ref.environment),
        )

    def _health_visibility(self, p: PrincipalRef, ref: TableRef, row: Table) -> Visibility:
        """Find which health signal values `p` may not see on a table.

        Parameters
        ----------
        p
            The reader.
        ref
            The table reference.
        row
            The table's row.

        Returns
        -------
        Visibility
            As `health_read.visibility_for` says; the current metadata is read only when a mask
            applies, from the row's pointer (a table without one has no column to rename).
        """

        def metadata() -> TableMetadata | None:
            """Read the table's current metadata.

            Returns
            -------
            TableMetadata or None
                `None` for a table without a metadata pointer.

            Raises
            ------
            StorageUnavailableError
                If the environment's storage did not answer.
            """
            if row.metadata_location is None:
                return None
            return self._to_loaded_table(ref, row).metadata

        return visibility_for(self._session, p, ref, row.id, metadata=metadata)

    def policy_fields(self, p: PrincipalRef, table_id: uuid.UUID) -> tuple[NestedField, ...] | None:
        """Read a table's current top-level fields, to show the policies on it.

        Parameters
        ----------
        p
            The acting principal; needs `MANAGE_POLICY` on the instance, as listing policies does.
        table_id
            The table's id.

        Returns
        -------
        tuple of NestedField or None
            The fields; `None` for a table that is not an Iceberg table, one without
            metadata, or one whose metadata cannot be read (logged with the error's class only).

        Raises
        ------
        PermissionDenied
            If `p` may not manage policies.
        """
        self._authz.authorize(p, Action.MANAGE_POLICY, Securable.instance_scope())
        return current_fields(self._session, self._storage, table_id)

    def _gate_view_sql(
        self,
        p: PrincipalRef,
        ref: TableRef,
        row: Table,
        described: TableDescription,
        window_minutes: int | None,
    ) -> TableDescription:
        """Keep a view's SQL only for a reader who passes the content gate, and record the read.

        Parameters
        ----------
        p
            The reader, who may read the view.
        ref
            The view.
        row
            Its row.
        described
            What `_describe_row` gave; its `sql` is set only when `p` may read every reference.
        window_minutes
            The audit window; `None` withholds the SQL without a reason or an audit row.

        Returns
        -------
        TableDescription
            `described`, with its SQL, or without it and with the reason. Each value of the SQL
            that looks like a credential is shown as ``••••`` (`credential_texts.hide_once`: the
            stored spans, or a scan of this SQL the first time it is shown, stored for the next
            reads), unless the declaring version's ``secrets_scan: allow:`` names its file. The
            audit row's digest is of the SQL as shown.

        Raises
        ------
        AuditUnavailableError
            If the `SOURCE_VIEWED` row could not be written.
        """
        sql = described.sql
        if sql is None:
            return described
        if window_minutes is None:
            return replace(described, sql=None)
        # Each reference by its id, as a `TableRef`: its dotted name read again would split a
        # namespace part that holds a "." and miss the table and its policies.
        # `_describe_row` gave the SQL only after it found every reference by its id in this
        # session, so each lookup finds its row (`one`: a row gone meanwhile fails the request).
        current_refs: list[object] = []
        for reference_id, _ in described.references:
            name, path = self._session.execute(
                select(Table.name, Namespace.path)
                .join(Namespace, Namespace.id == Table.namespace_id)
                .where(Table.id == uuid.UUID(reference_id))
            ).one()
            current_refs.append(TableRef(ref.environment, NamespacePath.parse(path), name))
        stored = [name for _, name in described.references]
        if not passes_content_gate(
            self._session,
            self._authz,
            p,
            ref.environment,
            ref,
            current_refs,
            bool(sql_file_references(sql, stored)),
        ):
            return self._restricted_view_sql(described)
        environment_id = self._session.execute(
            select(Namespace.environment_id).where(Namespace.id == row.namespace_id)
        ).scalar_one()
        found = defining_scan(self._session, environment_id, ref)
        path, record = found if found is not None else (None, None)
        shown_sql, hidden = hide_once(
            self._session,
            self._store_spans,
            sql,
            path,
            () if record is None else record.allow,
        )
        record_view_sql_view(
            sessions_like(self._session),
            p,
            Securable.table_scope(ref.environment, ref.namespace, ref.name),
            sql_sha256=hashlib.sha256(shown_sql.encode()).hexdigest(),
            window_minutes=window_minutes,
        )
        return replace(
            described,
            sql=shown_sql,
            hidden_credentials=hidden,
            credential_message=hidden_message(hidden),
        )

    def _store_spans(self, key: str, spans: list[Span]) -> None:
        """Store the spans of a view's SQL scanned on its first read, in a session of its own.

        A failure is logged and does not stop the answer: the SQL is shown hidden all the same,
        and the next read scans it again.

        Parameters
        ----------
        key
            The SQL's `text_key`.
        spans
            What the scan found (empty when nothing).
        """
        try:
            with sessions_like(self._session)() as session:
                store_spans(session, {key: spans})
                session.commit()
        except Exception:
            logger.warning(
                "The credential scan of a view's SQL could not be stored.", exc_info=True
            )

    @staticmethod
    def _restricted_view_sql(described: TableDescription) -> TableDescription:
        """Withhold a view's SQL with the content gate's reason.

        Parameters
        ----------
        described
            The view's description.

        Returns
        -------
        TableDescription
            Without `sql`, with `content_reason` ``"restricted"`` and its sentence.
        """
        return replace(
            described,
            sql=None,
            content_reason=DefinitionReason.RESTRICTED.value,
            content_message=REASON_MESSAGES[DefinitionReason.RESTRICTED],
        )

    def _describe_row(
        self,
        p: PrincipalRef,
        ref: TableRef,
        row: Table,
        *,
        resolved: ResolvedStorage | None = None,
        hides: Callable[[CheckResult], bool],
        read: Callable[[], TableMetadata] | None = None,
    ) -> TableDescription:
        """Describe a table row by kind, without its descriptions.

        Parameters
        ----------
        p
            The acting principal, who has been authorized to read the table.
        ref
            The table reference.
        row
            Its row.
        resolved
            Its environment's storage, already resolved for a batch; `None` resolves it.
        hides
            The environment's `result_hider` for `p`, shared by the rows of a batch.
        read
            As for `_to_loaded_table`.

        Returns
        -------
        TableDescription
            Its kind, columns, and per kind its metadata location or SQL and references.
        """
        if row.table_type is TableType.VIEW:
            definition = row.view_definition or {}
            references = definition.get("references", [])
            columns = [ColumnSpec(**column) for column in definition.get("columns", [])]
            hidden = sum(
                0 if self._can_read_reference(p, ref.environment, reference) else 1
                for reference in references
            )
            if hidden:
                return TableDescription(
                    ref=ref,
                    id=row.id,
                    kind=row.kind,
                    metadata_location=None,
                    columns=columns,
                    hidden_references=hidden,
                )
            return TableDescription(
                ref=ref,
                id=row.id,
                kind=row.kind,
                metadata_location=None,
                columns=columns,
                sql=definition.get("sql"),
                references=tuple((r["id"], r["name"]) for r in references),
            )
        if row.table_type is TableType.ARTIFACT:
            return TableDescription(
                ref=ref, id=row.id, kind=row.kind, metadata_location=None, columns=[]
            )
        if row.table_type is TableType.EXTERNAL:
            schema = (row.external_config or {}).get("schema", {})
            return TableDescription(
                ref=ref,
                id=row.id,
                kind=row.kind,
                metadata_location=None,
                columns=[ColumnSpec(name=n, type=t, nullable=True) for n, t in schema.items()],
                file_format=(row.external_config or {}).get("format"),
            )
        loaded = self._to_loaded_table(ref, row, resolved=resolved, read=read)
        unpublished = row.unpublished_run_id
        state: Literal["published", "not_published", "kept"] = "published"
        message = None
        if unpublished is not None:
            state = "not_published"
            message = not_published_message(
                self._session, ref.dotted(), row.id, unpublished, ref.environment, hides
            )
        elif row.kept_run_id is not None:
            state, message = "kept", kept_message(row, shown_kept_check(self._session, row, hides))
        stats = snapshot_stats(loaded.metadata)
        health = _stored_effects(row, ref.dotted()).flat()
        names = {f.name for f in loaded.metadata.schema().fields}
        return TableDescription(
            ref=ref,
            id=row.id,
            kind=row.kind,
            metadata_location=loaded.metadata_location,
            columns=from_iceberg_schema(loaded.metadata.schema()),
            health=health,
            health_missing=tuple(
                key for key in health if "." in key and key.partition(".")[2] not in names
            ),
            health_never_judged=never_judged(health, loaded.metadata.schema()),
            drift=drift_settings(row.drift_config),
            snapshot_id=loaded.metadata.current_snapshot_id,
            state=state,
            state_message=message,
            schema_id=loaded.metadata.current_schema_id,
            field_ids={f.name: f.field_id for f in loaded.metadata.schema().fields},
            last_write_at=stats.last_write_at,
            row_count=stats.row_count,
            size_bytes=stats.size_bytes,
            file_count=stats.file_count,
        )

    def _authorize_describe(self, p: PrincipalRef, ref: TableRef, row: Table) -> None:
        """Allow the table's owner, or a principal who may manage it, to change a description.

        Managing a table is the right to drop it (`DROP_TABLE`), which the data engineer role
        and the admin role hold; there is no separate action for it.

        Parameters
        ----------
        p
            The acting principal.
        ref
            The table reference.
        row
            Its row.

        Raises
        ------
        PermissionDenied
            If `p` neither owns the table nor holds `DROP_TABLE` on it.
        ValidationError
            If the row is an artifact, which has no description.
        """
        if row.owner_id != p.id:
            self._authz.authorize(
                p,
                Action.DROP_TABLE,
                Securable.table_scope(ref.environment, ref.namespace, ref.name),
            )
        if row.table_type is TableType.ARTIFACT:
            raise ValidationError(artifact_refusal(ref.dotted(), "a description"))

    def _find_table_to_describe(self, p: PrincipalRef, ref: TableRef) -> Table:
        """Find the table whose description `p` wants to change, and check `p` may.

        A name that holds no table is answered as a refusal when `p` could not have changed
        the description of a table of that name, so the answer does not tell what exists.

        Parameters
        ----------
        p
            The acting principal.
        ref
            The table reference.

        Returns
        -------
        Table
            The row.

        Raises
        ------
        NotFoundError
            If the table does not exist and `p` holds `DROP_TABLE` where it would be.
        PermissionDenied
            If `p` neither owns the table nor holds `DROP_TABLE` on it.
        ValidationError
            If the row is an artifact, which has no description.
        """
        try:
            _, row = self._find_table(ref)
        except NotFoundError:
            self._authz.authorize(
                p,
                Action.DROP_TABLE,
                Securable.table_scope(ref.environment, ref.namespace, ref.name),
            )
            raise
        self._authorize_describe(p, ref, row)
        return row

    def set_table_description(
        self,
        p: PrincipalRef,
        ref: TableRef,
        description: str | Keep | None = KEEP,
        *,
        label: str | Keep | None = KEEP,
        language: str | None = None,
        label_language: str | None = None,
    ) -> None:
        """Set or reset the edits of a table's description and label.

        An edit is shown instead of the project's text in its language. `None` removes the
        edit, so the project's text shows again; `KEEP` leaves a field as it is. Both fields are
        edited in `language` unless `label_language` names another one for the label. One
        `TABLE_DESCRIBED` audit event records the change with the language (and the label's,
        when it differs) and the lengths of the edits before and after, never the text.

        Parameters
        ----------
        p
            The acting principal.
        ref
            The table reference.
        description
            The new description, `None` to reset its edit, or `KEEP`.
        label
            The new label, `None` to reset its edit, or `KEEP`.
        language
            The canonical or any-case tag of the language edited; `None` for the table's main
            language.
        label_language
            The tag of the label's language, any case, when it is not `language`; `None` for
            `language`. Needs a `label`.

        Raises
        ------
        NotFoundError
            If the table does not exist.
        PermissionDenied
            If `p` neither owns the table nor holds `DROP_TABLE` on it, or may not read it.
        ValidationError
            If both fields are `KEEP`, a text is blank or too long, a label has more than one
            line, `language` or `label_language` is not a tag Lakana takes, `label_language` comes
            without a `label`, the edit would add a language past `MAX_EDIT_LANGUAGES`, or the
            row is an artifact.
        """
        row = self._find_table_to_describe(p, ref)
        self._authz.authorize(
            p, Action.READ_TABLE, Securable.table_scope(ref.environment, ref.namespace, ref.name)
        )
        self._record_texts(
            p, ref, row, None, _TextEdit(description, label, language, label_language)
        )

    def _record_texts(
        self, p: PrincipalRef, ref: TableRef, row: Table, column: str | None, edit: _TextEdit
    ) -> None:
        """Store the edits of a table's or column's texts, audit them and commit.

        Parameters
        ----------
        p
            The acting principal.
        ref
            The table reference.
        row
            The table, already authorized.
        column
            The column's name, already checked; `None` for the table itself.
        edit
            The fields and their languages.
        """
        detail = self._edit_texts(
            p,
            row,
            ref.dotted(),
            column,
            edit.description,
            edit.label,
            edit.language,
            edit.label_language,
        )
        named = {"table": ref.dotted()} | ({} if column is None else {"column": column})
        AuditService(self._session).record(
            p.id,
            AuditEventType.TABLE_DESCRIBED if column is None else AuditEventType.COLUMN_DESCRIBED,
            securable=Securable.table_scope(ref.environment, ref.namespace, ref.name),
            detail=named | detail,
        )
        self._session.commit()

    def set_column_description(
        self,
        p: PrincipalRef,
        ref: TableRef,
        column: str,
        description: str | Keep | None = KEEP,
        *,
        label: str | Keep | None = KEEP,
        language: str | None = None,
        label_language: str | None = None,
    ) -> None:
        """Set or reset the edits of a column's description and label.

        Like `set_table_description`, with a `COLUMN_DESCRIBED` event that also names the column.
        The column must be in the table's schema now, and `p` must be able to read the table.

        Parameters
        ----------
        p
            The acting principal.
        ref
            The table reference.
        column
            The column's name, which must be in the schema.
        description
            The column's new description; `None` removes its edit, `KEEP` leaves it.
        label
            The column's new label; `None` removes its edit, `KEEP` leaves it.
        language
            The language of the edit, as a tag in any case; the table's main language when `None`.
        label_language
            The label's own language, as a tag in any case, when the label is edited in another
            language than `language`; only with a `label`.

        Raises
        ------
        NotFoundError
            If the table, or the column in its schema, does not exist.
        PermissionDenied
            If `p` neither owns the table nor holds `DROP_TABLE` on it, or may not read it.
        ValidationError
            For the same texts and tags `set_table_description` refuses.
        """
        row = self._find_table_to_describe(p, ref)
        names = [c.name for c in self.describe_table(p, ref, with_actions=False).columns]
        if column not in names:
            have = ", ".join(names) if names else "none"
            raise NotFoundError(
                f"Table {ref.dotted()} has no column {shown(column)!r}. Its columns: {have}."
            )
        self._record_texts(
            p, ref, row, column, _TextEdit(description, label, language, label_language)
        )

    def _edit_texts(
        self,
        p: PrincipalRef,
        row: Table,
        dotted: str,
        column: str | None,
        description: str | Keep | None,
        label: str | Keep | None,
        language: str | None,
        label_language: str | None = None,
    ) -> dict[str, object]:
        """Check and store the edits of a table's or column's texts.

        Everything is checked before anything is written. Each field is edited in its own
        language: the label in `label_language` when given, else both in `language`. An edit in
        the table's main language goes onto the table or column row; one in another language is a
        translation edit.

        Parameters
        ----------
        p
            The acting principal, recorded as the editor.
        row
            The table, already authorized.
        dotted
            The table's dotted name, for the messages.
        column
            The column's name, already checked; `None` for the table itself.
        description
            The new description, `None` to reset its edit, or `KEEP`.
        label
            The new label, `None` to reset its edit, or `KEEP`.
        language
            The tag of the language edited, any case; `None` for the table's main language.
        label_language
            The tag of the label's language, any case; `None` for `language`.

        Returns
        -------
        dict
            The audit detail: `language`, `label_language` when the label was edited in another
            language, the lengths of each field sent, and `reset`.

        Raises
        ------
        ValidationError
            If both fields are `KEEP`, `label_language` comes without a label, a text fails its
            rules, a language is not a tag, or the edit would give the table a language past
            `MAX_EDIT_LANGUAGES`.
        """
        if isinstance(description, Keep) and isinstance(label, Keep):
            raise ValidationError("send `description`, `label` or both; null removes an edit")
        if label_language is not None and isinstance(label, Keep):
            raise ValidationError(
                "label_language names the language of `label`; send `label` with it, or leave "
                "label_language out"
            )
        what = f"table {dotted}" if column is None else f"column {column} of table {dotted}"
        asked = None if language is None else self._edit_language(language)
        asked_label = (
            asked
            if label_language is None
            else self._edit_language(label_language, "label_language")
        )
        if not isinstance(description, Keep):
            description = check_text(description, what)
        if not isinstance(label, Keep):
            label = check_label(label, what)
        # Read again under the lock: the main language, the list and the table's edits as they
        # are now, not as the row was loaded.
        lock_table(self._session, row)
        main = row.text_language or self._main_language
        lang = asked or main
        label_lang = asked_label or main
        listed = row.text_languages or []
        adding = sorted(
            {
                tag
                for tag, sent in ((lang, description), (label_lang, label))
                if isinstance(sent, str) and tag != main and tag not in listed
            }
        )
        if adding and len(listed) + len(adding) > MAX_EDIT_LANGUAGES:
            added = " and ".join(f"`{tag}`" for tag in adding)
            has = (
                f"has texts in {MAX_EDIT_LANGUAGES} languages besides its main language, the most "
                "a table may have."
                if len(listed) >= MAX_EDIT_LANGUAGES
                else f"has texts in {len(listed)} languages besides its main language and may "
                f"have {MAX_EDIT_LANGUAGES} at most."
            )
            raise ValidationError(
                f"Table {shown(dotted)} {has} To add {added}, first remove another language's "
                "texts: reset its edits "
                f"(`lakana table describe {command_word(shown(dotted))} --lang TAG --reset`, "
                "also with "
                "`--column` for each column that has one) and remove its file from translations/."
            )
        detail: dict[str, object] = {"language": lang}
        if not isinstance(label, Keep) and label_lang != lang:
            detail["label_language"] = label_lang
        given: list[str | None] = []
        fields: tuple[tuple[Literal["description", "label"], str | Keep | None, str, str], ...] = (
            ("description", description, "", lang),
            ("label", label, "label_", label_lang),
        )
        for field, value, prefix, field_lang in fields:
            if isinstance(value, Keep):
                continue
            if field_lang != main:
                old, new = edit_translation(
                    self._session,
                    row,
                    subject="table" if column is None else "column",
                    name=column or "",
                    language=field_lang,
                    field=field,
                    text=value,
                    by=p.id,
                )
            elif column is not None:
                old, new = edit_column(self._session, row.id, column, value, p.id, field=field)
            elif field == "description":
                old, new = edit_table(row, value)
            else:
                old, new = edit_table_label(row, value)
            detail[f"{prefix}old_length"], detail[f"{prefix}new_length"] = old, new
            given.append(value)
        detail["reset"] = all(sent is None for sent in given)
        return detail

    def _edit_language(self, language: str, name: str = "lang") -> str:
        """Read the language an edit names.

        Parameters
        ----------
        language
            The tag, any case.
        name
            The name of the parameter that carried it, for the message.

        Returns
        -------
        str
            The canonical tag.

        Raises
        ------
        ValidationError
            With the tag text, for a tag outside the subset.
        """
        canonical = canonical_language(language.strip())
        if canonical is None:
            raise ValidationError(f"{name}: {language_problem(language.strip())}")
        return canonical

    def can_read_table(self, p: PrincipalRef, ref: TableRef) -> bool:
        """Whether `p` holds READ_TABLE on a table, view or artifact, right now.

        The question a listing asks before it names an object: the same check
        `describe_table` and `ArtifactService.list_artifacts` make, asked as a
        yes or no instead of a refusal, so a listing leaves out what the caller
        may not read and never fails on it.

        Parameters
        ----------
        p
            The acting principal.
        ref
            The object.

        Returns
        -------
        bool
            `True` if `p` may read it; nothing is looked up, so `False` says
            nothing about whether it exists.
        """
        return self._authz.permits(
            p, Action.READ_TABLE, Securable.table_scope(ref.environment, ref.namespace, ref.name)
        )

    def commit_answer(self, p: PrincipalRef, loaded: LoadedTable) -> dict[str, Any]:
        """Return the table metadata that the answer to a commit or a create may carry for `p`.

        The whole metadata names every snapshot with its manifest list and summary, every ref
        (a failed check's tag among them) and the table's properties. It goes only to a caller
        who could load the table now: one who holds READ_TABLE and whom neither
        `_require_published` nor `_require_not_kept` would refuse. A bound task token is no
        exception: it may write its own asset and not read it, so it gets what every writer
        without READ gets. That is the fields in `_ANSWER_WITHOUT_HISTORY`, with only the
        current schema, the default partition spec and the default sort order, which still
        parse as table metadata with no snapshot. The commit itself is decided elsewhere;
        this decides only what its answer shows.

        Parameters
        ----------
        p
            The caller who committed or created the table.
        loaded
            The table as the commit or the create left it.

        Returns
        -------
        dict
            The metadata in the JSON form of the Iceberg REST catalog: whole, or without the
            table's history.
        """
        metadata = json.loads(loaded.metadata.model_dump_json(by_alias=True, exclude_none=True))
        if self._may_see_state(p, loaded.ref):
            return metadata
        reduced = {key: value for key, value in metadata.items() if key in _ANSWER_WITHOUT_HISTORY}
        # Earlier schemas name columns the table no longer has, and earlier specs and orders
        # tell how it was laid out; a client parses the answer with the current ones alone.
        for listed, field, current in (
            ("schemas", "schema-id", "current-schema-id"),
            ("partition-specs", "spec-id", "default-spec-id"),
            ("sort-orders", "order-id", "default-sort-order-id"),
        ):
            reduced[listed] = [
                entry
                for entry in reduced.get(listed, [])
                if entry.get(field) == reduced.get(current)
            ]
        return reduced

    def _may_see_state(
        self, p: PrincipalRef, ref: TableRef, *, publication_only: bool = False
    ) -> bool:
        """Say whether `p` may see a table's state in what a commit tells it.

        The one rule for the answer's errors: the refused requirement and the refused update
        show their detail only to a caller who could load the table now. Whether the table is
        published, or has a current snapshot, is what the load itself tells every holder of
        READ_TABLE (its refusal of a table that is not published says so), so for that alone
        the grant is enough.

        Parameters
        ----------
        p
            The caller.
        ref
            The table.
        publication_only
            The detail is only whether the table is published or has a current snapshot.

        Returns
        -------
        bool
            `True` for a caller who holds READ_TABLE and whom the load would not refuse, or,
            with `publication_only`, who holds READ_TABLE.
        """
        readable = self._authz.permits(
            p, Action.READ_TABLE, Securable.table_scope(ref.environment, ref.namespace, ref.name)
        )
        if publication_only:
            return readable
        return self._may_see_history(p, ref, readable=readable)

    @contextlib.contextmanager
    def _state_withheld(
        self,
        p: PrincipalRef,
        ref: TableRef,
        kind: type[LakanaError],
        text: str,
        *,
        publication_only: bool = False,
    ) -> Generator[None, None, None]:
        """Replace the text of a refusal by a fixed one for a caller who may not see the state.

        Parameters
        ----------
        p
            The caller.
        ref
            The table.
        kind
            The refusal to catch; the fixed one is of the same kind, so the status stays.
        text
            The fixed text.
        publication_only
            Passed to `_may_see_state`.

        Yields
        ------
        None
            Control, for the checks whose texts may print the table's state.

        Raises
        ------
        LakanaError
            The refusal of `kind`: as it was for a caller who may see the state, else with
            `text`.
        """
        try:
            yield
        except kind:
            if not self._may_see_state(p, ref, publication_only=publication_only):
                raise kind(text) from None
            raise

    def _may_see_history(self, p: PrincipalRef, ref: TableRef, *, readable: bool) -> bool:
        """Say whether `p` may see a table's history in the answer to its commit or create.

        Parameters
        ----------
        p
            The caller.
        ref
            The table.
        readable
            Whether `p` holds READ_TABLE on it.

        Returns
        -------
        bool
            `True` for a caller who holds READ_TABLE and could load the table now; `False`
            otherwise, also when the table is gone.
        """
        if not readable:
            return False
        try:
            ns, row = self._find_table(ref)
            self._require_published(p, ref, row)
            self._require_not_kept(p, ref, ns, row)
        except (NotFoundError, NotPublishedError, KeptAfterCheckError):
            return False
        return True

    def _can_read_reference(
        self, p: PrincipalRef, environment: str, reference: Mapping[str, str]
    ) -> bool:
        """Whether `p` holds READ_TABLE on a view's stored reference, right now.

        Checked by the reference's *current* location (the
        approach of lineage pruning), not its recorded name: a stale
        reference — dropped or renamed since the view was created — is
        treated as unreadable rather than raising, since `describe_table`
        only describes, it does not expand or execute the view.

        Parameters
        ----------
        p
            The acting principal.
        environment
            The view's environment; every reference lives in it too.
        reference
            One `{"id", "name"}` entry from a view's stored `references`.

        Returns
        -------
        bool
            `True` if the referenced table or view still exists and `p`
            currently holds `READ_TABLE` on it; `False` if it was dropped
            or `p` may not read it.
        """
        current = self._session.get(Table, uuid.UUID(reference["id"]))
        if current is None:
            return False
        path = self._session.execute(
            select(Namespace.path).where(Namespace.id == current.namespace_id)
        ).scalar_one()
        securable = Securable.table_scope(environment, NamespacePath.parse(path), current.name)
        return self._authz.permits(p, Action.READ_TABLE, securable)

    def _to_loaded_table(
        self,
        ref: TableRef,
        row: Table,
        *,
        resolved: ResolvedStorage | None = None,
        read: Callable[[], TableMetadata] | None = None,
    ) -> LoadedTable:
        """Build a `LoadedTable` for an already-resolved row, without authorizing.

        Factored out of `load_table` so that `rename_table` can return the
        table at its new reference without a second, redundant
        authorization: it already authorized `DROP_TABLE` on the source and
        `CREATE_TABLE` on the destination, and reading the row it just
        renamed does not need `READ_TABLE` on top of those.

        Parameters
        ----------
        ref
            How the table is addressed.
        row
            The resolved catalog row.
        resolved
            The environment's storage, already resolved; `None` resolves it.
        read
            Gives the row's metadata where a list reads many ahead; `None` reads it here.

        Returns
        -------
        LoadedTable
            The table and its current metadata.

        Raises
        ------
        NotFoundError
            If the row has no metadata pointer.
        StorageUnavailableError
            If the environment's storage did not answer while the metadata was read
            (`TABLE_STORAGE_UNREACHABLE`, which names the environment and the next step). The
            log line has the store's code or the error's class, never its text, which can name a
            host or a path.
        """
        if row.metadata_location is None:
            raise NotFoundError(f"Table {ref.name!r} has no metadata yet.")
        if resolved is None:
            resolved = self._storage.for_environment(ref.environment)
        try:
            metadata = (
                read_metadata(resolved.file_io, row.metadata_location) if read is None else read()
            )
        except Exception as exc:
            if not is_storage_unavailable(exc):
                raise
            logger.warning(
                "The storage of environment %s could not be reached while table %s was read (%s).",
                shown(ref.environment),
                shown(ref.name),
                shown(storage_error_code(exc) or type(exc).__name__),
                extra=log_event(LogEvent.STORAGE_UNREACHABLE),
            )
            raise StorageUnavailableError(
                TABLE_STORAGE_UNREACHABLE.format(environment=shown(ref.environment))
            ) from None
        return LoadedTable(
            ref=ref,
            uuid=row.id,
            metadata_location=row.metadata_location,
            metadata=metadata,
            text_language=row.text_language,
        )

    def commit_table(
        self,
        p: PrincipalRef,
        ref: TableRef,
        *,
        requirements: Sequence[TableRequirement],
        updates: Sequence[TableUpdate],
        action: Action = Action.WRITE_TABLE,
        expected_metadata_location: str | None = None,
        internal_rollback: bool = False,
        after_swap: Callable[[], None] | None = None,
        own_data_files: bool = False,
        release_session: bool = False,
        guard_as: WriteOperation | None = None,
        compaction: uuid.UUID | None = None,
    ) -> LoadedTable:
        """Apply Iceberg updates to a table and publish them atomically.

        The order is mandatory (architecture Constraint 3): the new metadata
        file is written to object storage *before* the pointer is moved. A
        writer that loses the compare-and-swap has written a file nobody
        references, which is recoverable garbage; a writer that moved the
        pointer first would have published a reference to a file that may
        not exist, which is corruption.

        `updates` can include a `SetPropertiesUpdate` that sets
        `write.metadata.path`, `write.data.path`, `write.object-storage.path`,
        or `write.py-location-provider.impl`, exactly as a `properties=`
        argument to `create_table` can, so `updated.properties` is validated
        with the same
        :meth:`lakana_core.storage.resolver.ResolvedStorage.validate_table_properties`
        guard `create_table` uses — all four are refused outright (the first three used to be merely
        confined to the storage root, which was not enough to stop one
        redirecting a table's metadata or data to a location colliding with
        another table's own). A `SetLocationUpdate` is likewise refused
        outright: a table's location is immutable once created,
        so there is no legitimate value for it to move to. An
        `AddSnapshotUpdate` whose `snapshot.manifest_list` does not lie
        under the table's own (immutable) location is refused for the same
        reason — a committed snapshot is itself Iceberg metadata pointing at
        further metadata, so it is exactly as capable of naming a location
        outside the table's own as any of the properties above.

        Two rules hold. No commit, maintenance included, may leave a table that has a
        current snapshot without one (readers would see an empty table); `roll_back` is the
        one caller exempt. And a commit that is not maintenance may give a not-published
        table (`Table.unpublished_run_id`) a current snapshot only by adding that snapshot,
        never by pointing `main` at one that exists (the snapshot a failed check kept under
        its tag). A commit that does leave the table with a current snapshot clears the
        not-published marker in the same statement that moves the pointer.

        A writer that loses the compare-and-swap surfaces as `ConflictError`
        on SQLite as elsewhere in the common case, but is not guaranteed to:
        a winner that holds its transaction open past the
        connection's busy timeout (`lakana_core.db`) instead surfaces `OperationalError: database is
        locked` to the loser. `ConflictError` is not the only possible
        outcome of a lost race.

        A commit that makes a new snapshot current records its health signals (`health_record`)
        in the same transaction; computing them never fails the commit.

        Parameters
        ----------
        p
            The acting principal.
        ref
            The table reference.
        requirements
            Conditions the caller asserts hold, checked before anything is
            written.
        updates
            Iceberg updates to apply.
        action
            `Action.WRITE_TABLE` (the default) or `Action.MAINTAIN_TABLE`
            for maintenance.

        expected_metadata_location
            When given, the commit only proceeds if the table's current
            metadata file is exactly this one, so updates derived from a
            particular snapshot of the metadata (snapshot expiry) can't
            apply to anything newer. `None` accepts whatever is current.
        internal_rollback
            Only `CatalogService.roll_back` passes `True`: the commit may then remove the
            table's current snapshot. No request, route or token reaches this parameter.
        after_swap
            Only `CatalogService.roll_back` and a history write that adds columns pass one:
            called right after the pointer swap and before the guard's last check, so their own
            statements run in the swap's transaction, after the metadata file was uploaded and in
            the lock order of a write (`tables`, then `task_runs`); a commit that loses the swap
            never runs it. No request, route or token reaches it.
        own_data_files
            Only `CatalogService.append`, `merge` and `write_batches` pass `True`: this service
            wrote the commit's data files through pyiceberg, which always writes field ids, so
            their footers are not read again. No request, route or token reaches this parameter.
        release_session
            Only the Iceberg REST commit route passes `True`: the database transaction is
            ended before the field-id check reads manifests and footers, so that no pooled
            connection sits idle for up to a minute. The session must not have written anything
            in its transaction (see `_release_session`).
        guard_as
            The operation the protected-write guard judges the commit as; `None` for
            `COMMIT`. Only `write_batches` passes one on (see there).
        compaction
            The maintenance run that writes the table's rows into other files; only with
            `MAINTAIN_TABLE`. The commit must then be exactly that (`compaction.check_compaction`),
            its snapshot gets the mark, and it gives way: a load of the table that is queued or
            runs refuses it (`_settle_compaction`). It is no use of the table and no new data, so
            the retention's clock, the health signals and the drift profiles leave it out. No
            request, route or token reaches this parameter.

        Returns
        -------
        LoadedTable
            The table at its new metadata location.

        Raises
        ------
        NotFoundError
            If the table does not exist or has no metadata yet.
        ValidationError
            If `updates` includes a `SetLocationUpdate` or an `AssignUUIDUpdate` with another uuid;
            if a caller who may not read the table makes an earlier schema, partition spec or
            sort order current; if `updates` add a schema, partition spec or sort order
            under an id the table already has; if `updates` set a
            table property that `ResolvedStorage.validate_table_properties`
            refuses; if `updates` set or remove a `lakana.*` table property (Lakana's own,
            #428); if `updates` includes an `AddSnapshotUpdate` whose
            `snapshot.manifest_list` does not lie under the table's own
            location, whose snapshot id or sequence number lies outside 0 to 2^63-1, or
            whose sequence number on a format v2 or later table is not above the table's
            last or is above it by more than one per snapshot the commit adds; if a
            snapshot the commit adds names a data file that is not Parquet, cannot be read, or
            has no Iceberg field ids
            (`field_ids.check_added_files_have_field_ids`; also if there are more than 2,000 such
            files or the check takes over a minute), or has the fields inside a nested column
            elsewhere than the schema of the snapshot that adds it, unless `own_data_files`; if the
            metadata location computed from the table's
            (unchanged) location falls outside the environment's storage
            root; if applying `updates` produces metadata pyiceberg
            rejects as invalid; if the commit would remove the table's current snapshot
            (`internal_rollback` off); if the table is not published and the commit leaves
            it a current snapshot that the commit does not add; or if `action` is
            `MAINTAIN_TABLE` and
            `updates` holds anything but `RemoveSnapshotsUpdate` or the removal of a tag
            named like `failed_snapshot_tag`'s (the protected-environment lockdown's
            maintenance exemption is structural); with `compaction`, if `updates` are anything
            but one snapshot that keeps every row, or the table is not published or kept after a
            failed check.
        StorageUnavailableError
            If storage failed while the field-id check read a manifest or a footer.
        RuntimeError
            If `release_session` is set and the session wrote in its transaction: a programming
            error, nothing is released and nothing applied.
        ConflictError
            If a requirement fails, or another writer committed first; with `compaction`, if a
            load of the table is queued or runs.
        PermissionDenied
            If the principal may not write to this table, or the environment
            is protected and this write has neither a covering run context
            nor an authorized break-glass; or, outside maintenance and the internal
            rollback, if `updates` removes snapshots, removes or sets a ref named like the tag
            of a failed check, or removes schemas or partition specs.
        ValueError
            If `action` is not one a commit may be authorized under.
        """
        maintenance = action is Action.MAINTAIN_TABLE
        if compaction is not None and not maintenance:
            raise ValueError("A compaction is maintenance: pass Action.MAINTAIN_TABLE.")
        if (
            maintenance
            and compaction is None
            and not all(_is_maintenance_update(u) for u in updates)
        ):
            raise ValidationError(
                "A maintenance commit may only expire snapshots or remove the tag of a failed "
                "check; it cannot carry a data or schema change."
            )
        if action not in _COMMIT_ACTIONS:
            raise ValueError(f"commit_table authorizes a write, not {action.value}.")
        self._authz.authorize(
            p, action, Securable.table_scope(ref.environment, ref.namespace, ref.name)
        )
        if not maintenance and not internal_rollback:
            for refused in map(_refusal_before_lookup, updates):
                if refused is not None:
                    raise PermissionDenied(refused)
        # Lakana writes its own properties only when it creates a table (`_prepare_table`);
        # no commit, whoever sends it, sets or removes one (#428).
        reserved = _reserved_property_in_commit(updates)
        if reserved is not None:
            raise ValidationError(
                f"The table property {reserved} is reserved for Lakana: an Iceberg commit may "
                f"not set or remove a {LAKANA_PROPERTY_PREFIX}* property. Leave it out of the "
                "commit."
            )
        if not maintenance:
            self._guard.check(
                p,
                ref.environment,
                guard_as or WriteOperation.COMMIT,
                table_target(ref),
                rollback=internal_rollback,
            )
        environment, namespace, row = self._find_table_in(ref)
        if row.table_type is TableType.ARTIFACT:
            raise NotFoundError(_not_exposed_artifact_message(ref.dotted()))
        if row.metadata_location is None:
            raise NotFoundError(f"Table {ref.name!r} has no metadata yet.")
        # Captured before the CAS and used for everything after it,
        # including the final `LoadedTable`. This is what `_publish_table`
        # does with `namespace_id` around its own commit, for the same
        # reason: `expire_on_commit` means any attribute read on `row`
        # after `self._session.commit()` issues a refresh `SELECT`, which
        # raises a raw `ObjectDeletedError` if the row was dropped between
        # the CAS and the return -- for a commit that already succeeded.
        # It also means `row.metadata_location` is never assigned before
        # `commit_metadata_pointer` runs, which is what keeps this clear of
        # the autoflush trap: nothing here can flush a pending write ahead
        # of the CAS's own `UPDATE` for it to compare against.
        table_id = row.id
        environment_id = namespace.environment_id
        unpublished = row.unpublished_run_id is not None
        effects = _stored_effects(row, ref.dotted())
        drift = stored_drift(row.drift_config)
        expected = row.metadata_location
        if expected_metadata_location is not None and expected != expected_metadata_location:
            raise ConflictError(f"{ref.dotted()} changed since the update was prepared.")

        resolved = self._storage.for_environment(ref.environment, row=environment)
        with _storage_errors_as_lakana(internal_rollback):
            current = read_metadata(resolved.file_io, expected)
        with self._state_withheld(p, ref, ConflictError, _CHANGED_SINCE_YOUR_METADATA):
            check_requirements(current, requirements)
        mark: dict[str, str] | None = None
        if compaction is not None:
            check_compaction(current, updates)
            mark = compaction_stamp(current, compaction, updates)
        # A table's location is assigned once, at `create_table`, and never
        # moves again: the id suffix `table_location` gives it
        # is what lets the worker trust that every data file under it
        # belongs to this table, and a `SetLocationUpdate` would invalidate
        # that trust for every file already committed under the old
        # location. Refused outright, before `updates` is even applied, so
        # this never depends on where the new location would have pointed.
        #
        # `AddSnapshotUpdate` is checked in the same pass: its `snapshot`
        # carries a `manifest_list` pointing at Iceberg's own metadata, not
        # the catalog's, and nothing about the location guard above inspects
        # it. A `manifest_list` outside the table's own (immutable) location
        # would let a committed snapshot vouch for manifests -- and, through
        # them, data files -- that live anywhere the credential can reach.
        # This is a shallow check on the pointer itself, not a walk of what
        # it points to: the worker (`lakana_worker.pipeline`) re-checks it at
        # query time, along with every manifest and data file the manifest
        # list leads to, which is the authoritative, defence-in-depth check
        # .
        known_schemas = {schema.schema_id for schema in current.schemas}
        known_specs = {spec.spec_id for spec in current.partition_specs}
        known_orders = {order.order_id for order in current.sort_orders}
        added_layouts: set[tuple[str, int]] = set()
        last_sequence = getattr(current, "last_sequence_number", 0)  # format v1 has none: 0
        ceiling, added_count = last_sequence, 0
        for table_update in updates:
            if isinstance(table_update, SetLocationUpdate):
                raise ValidationError("A table's location cannot change.")
            if (
                isinstance(table_update, AssignUUIDUpdate)
                and table_update.uuid != current.table_uuid
            ):
                raise ValidationError(_UUID_CANNOT_CHANGE)
            if isinstance(table_update, AddSchemaUpdate):
                if table_update.schema_.schema_id in known_schemas:
                    raise ValidationError(_SCHEMA_ID_TAKEN)
                known_schemas.add(table_update.schema_.schema_id)
            if isinstance(table_update, AddPartitionSpecUpdate):
                if table_update.spec.spec_id in known_specs:
                    raise ValidationError(_SPEC_ID_TAKEN)
                known_specs.add(table_update.spec.spec_id)
            if isinstance(table_update, AddSortOrderUpdate):
                if table_update.sort_order.order_id in known_orders:
                    raise ValidationError(_SORT_ORDER_ID_TAKEN)
                known_orders.add(table_update.sort_order.order_id)
            added_layouts.update(_layouts_added(table_update))
            switch = _layout_switch(table_update)
            if (
                switch is not None
                and not internal_rollback
                and switch not in added_layouts
                and switch[1] != -1
                and not self._may_see_state(p, ref)
            ):
                raise ValidationError(_EARLIER_SCHEMA_NEEDS_READ)
            if isinstance(table_update, AddSnapshotUpdate):
                if not is_within_location(current.location, table_update.snapshot.manifest_list):
                    raise ValidationError(
                        "A committed snapshot's manifest list must lie under the table's own "
                        "location."
                    )
                added_count += 1
                last_sequence = _snapshot_numbers_checked(
                    current.format_version,
                    snapshot_id=table_update.snapshot.snapshot_id,
                    sequence_number=table_update.snapshot.sequence_number,
                    last=last_sequence,
                    at_most=ceiling + added_count,
                    parented=table_update.snapshot.parent_snapshot_id is not None,
                )
        checked_files: list[DataFile] | None = None
        if not maintenance and not internal_rollback and not own_data_files:
            # A file without field ids would read as NULL in every column: refused here, at
            # the one commit path other clients reach, after the manifest list is known to lie
            # under the table's location.
            added_snapshots = [u.snapshot for u in updates if isinstance(u, AddSnapshotUpdate)]
            if added_snapshots:
                # The reads can take a minute: no pooled connection sits idle in a transaction
                # meanwhile. The pointer swap below compares against `expected`, so a table
                # that changed meanwhile fails it like any concurrent commit. (It does not
                # compare `unpublished_run_id`, which the set-back of a first build without
                # rows clears without moving the pointer; that window existed before, and
                # such a table has no earlier snapshot for a ref to be pointed at.)
                if release_session:
                    self._release_session()
                # The health signals below reuse the files, so they are not read twice. Reads
                # trust the schema that the commit states for its files, also for the fields
                # inside a nested column, which are read by name.
                checked_files = check_added_files_have_field_ids(
                    added_snapshots,
                    current,
                    resolved.file_io,
                    ref.dotted(),
                    [u.schema_ for u in updates if isinstance(u, AddSchemaUpdate)],
                )
        if any(isinstance(u, RemovePropertiesUpdate) for u in updates) and not (
            self._may_see_state(p, ref)
        ):
            # pyiceberg refuses to remove a key the table does not have, which would tell this
            # caller which keys it has; for it, such a removal changes nothing, as in Iceberg.
            updates = [_present_removals(u, current.properties) for u in updates]
        # Only the catalog says which task attempt made a snapshot (#49): a caller's own claim
        # is removed, and a bound task token's write is stamped.
        updates = stamp_snapshots(
            updates,
            p.run_context,
            own_write=own_data_files,
            engine_version=self.engine_version,
            compaction=mark,
        )
        added = {u.snapshot.snapshot_id for u in updates if isinstance(u, AddSnapshotUpdate)}
        with self._state_withheld(p, ref, ValidationError, _UPDATE_DOES_NOT_FIT):
            updated = apply_updates(current, updates)
        # A write of this service found and recorded its own column change (`write_batches`);
        # every other commit (an Iceberg client's) is looked at here.
        schema_change = (
            None
            if maintenance or internal_rollback or own_data_files
            else self._commit_schema_change(p, ref, table_id, current, updated)
        )
        had, has = current.current_snapshot_id, updated.current_snapshot_id
        with self._state_withheld(
            p, ref, ValidationError, _UPDATE_DOES_NOT_FIT, publication_only=True
        ):
            if had is not None and has is None and not internal_rollback:
                raise ValidationError(
                    fill_message(_NO_UNPUBLISHING, table=ref.dotted(), environment=ref.environment)
                )
            if not maintenance and unpublished and has is not None and has not in added:
                raise ValidationError(_NO_SIDE_DOOR.format(table=ref.dotted()))

        # Same guard `create_table` applies to `properties=`: a commit
        # update can set the same properties, reaching the same
        # `next_metadata_location` call with the same power to escape the
        # storage root or import an arbitrary class.
        resolved.validate_table_properties(updated.properties)
        # Belt and braces: `updated.location` can now only ever equal
        # `current.location` (a `SetLocationUpdate` is refused above), which
        # was itself confined when the table was created. Confining it again
        # here costs nothing and catches a future update type that changes
        # `location` by some path this method does not yet know about.
        with self._state_withheld(p, ref, ValidationError, _UPDATE_DOES_NOT_FIT):
            location = resolved.confine_to_root(updated.location)
            target = next_metadata_location(
                table_location=location,
                current_location=expected,
                properties=updated.properties,
            )
            # Belt and braces, as in `create_table`: confine what the location
            # provider actually produced, not just the property that fed it.
            target = resolved.confine_to_root(target)
        with _storage_errors_as_lakana(internal_rollback):
            written = write_metadata(resolved.file_io, updated, target)
        # Read before the swap: after it the `tables` row is locked until the commit.
        health = (
            self._health_rows(
                ref,
                table_id=table_id,
                environment_id=environment_id,
                before=current,
                after=updated,
                snapshots=[u.snapshot for u in updates if isinstance(u, AddSnapshotUpdate)],
                file_io=resolved.file_io,
                effects=effects,
                files=checked_files,
                own_summaries=own_data_files,
            )
            if not maintenance
            and not internal_rollback
            and has is not None
            and has in added
            and has != had
            else []
        )
        messages = self._queue_health(ref, environment_id, health, p.run_context)
        marker = (
            self._drift_marker(row, drift, environment_id, updated, p.run_context)
            # Only a commit that changed rows records its volume.
            if any(signal.signal == "volume" for signal in health)
            else None
        )

        # Noted after every refusal above, so a commit that is refused leaves no note behind on
        # the guard for a later commit of the same target to take as its own.
        if (
            not maintenance
            and not internal_rollback
            and has is not None
            and has in added
            and has != had
        ):
            self._guard.note_own_commit(
                p,
                ref.environment,
                table_target(ref),
                rows=_added_records(updated.snapshot_by_id(has)),
                snapshot_id=has,
                table_id=table_id,
                snapshot_before=had,
                publishes=unpublished,
            )
        if schema_change is not None:
            AuditService(self._session).record(
                p.id,
                AuditEventType.TABLE_SCHEMA_CHANGED,
                securable=Securable.table_scope(ref.environment, ref.namespace, ref.name),
                detail={
                    "target": ref.dotted(),
                    "principal": p.name,
                    "broken_policies": list(schema_change[0]),
                },
            )
            self._guard.note_schema_change(
                ref.environment,
                table_target(ref),
                table=ref.dotted(),
                policies=schema_change[0],
                impact=schema_change[1],
            )
        commit_metadata_pointer(
            self._session,
            table_id,
            expected_location=expected,
            new_location=written,
            publish=not maintenance and updated.current_snapshot_id is not None,
            stats=stored_stats(updated, added),
            keep_updated_at=compaction is not None,
        )
        if compaction is not None and had is not None and has is not None:
            self._settle_compaction(
                p, ref, table_id, environment_id, run_id=compaction, before=had, after=has
            )
        self._add_health(health, messages)
        if marker is not None:
            self._session.add(marker)
        sync_table_columns(self._session, table_id, from_iceberg_schema(updated.schema()))
        if after_swap is not None:
            after_swap()
        # After `after_swap`, so one call covers the commit's own rows and a set-back's marks.
        refresh_health_key(self._session, table_id)
        # A maintenance commit never passed the guard's `check`, so whatever
        # is pending belongs to an earlier, unfinished write and must not land.
        if not maintenance:
            self._guard.record_pending()
        self._commit_sent = True
        self._session.commit()
        return LoadedTable(ref=ref, uuid=table_id, metadata_location=written, metadata=updated)

    def _settle_compaction(
        self,
        p: PrincipalRef,
        ref: TableRef,
        table_id: uuid.UUID,
        environment_id: uuid.UUID,
        *,
        run_id: uuid.UUID,
        before: int,
        after: int,
    ) -> None:
        """Let a compaction give way, or carry over what is known of the rows, after its swap.

        Asked while the swap holds the table's row, so a write that is not seen here commits
        after the compaction, finds it and runs again (`_again_after_a_compaction`).

        Parameters
        ----------
        p
            The acting principal.
        ref
            The table.
        table_id
            Its id.
        environment_id
            Its environment.
        run_id
            The maintenance run.
        before
            The snapshot that was current.
        after
            The compaction.

        Raises
        ------
        ConflictError
            If a load or maintenance of the table, or a compaction asked for before this one, is
            queued or runs.
        ValidationError
            If the table is not published, or kept after a failed check: what becomes of it
            depends on the very snapshot it holds.
        """
        row = self._session.scalars(
            select(Table).where(Table.id == table_id).execution_options(populate_existing=True)
        ).one()
        if row.unpublished_run_id is not None or row.kept_run_id is not None:
            self._session.rollback()
            raise ValidationError(self._waits_for_checks(p, ref))
        first = comes_before_a_compaction(self._session, row, ref, environment_id, run_id)
        if first is not None:
            self._session.rollback()
            raise ConflictError(_COMPACTION_GIVES_WAY.format(what=first, table=ref.dotted()))
        carry_verdict(self._session, table_id, before=before, after=after)

    def _lost_commit(
        self, ref: TableRef, table_id: uuid.UUID, current: TableMetadata
    ) -> ConflictError:
        """Build the error of a write whose table changed before it could commit.

        Parameters
        ----------
        ref
            The table.
        table_id
            Its id.
        current
            The metadata the write was staged on.

        Returns
        -------
        ConflictError
            `_CompactedMeanwhileError` when only compactions changed the table since, for
            `_again_after_a_compaction`.
        """
        kind = (
            ConflictError
            if self._compacted_since(ref, table_id, current) is None
            else _CompactedMeanwhileError
        )
        return kind(target_changed_message(ref.dotted()))

    def _compacted_since(
        self, ref: TableRef, table_id: uuid.UUID, before: TableMetadata
    ) -> LoadedTable | None:
        """Load a table again if nothing but compactions changed it.

        Ends the session's transaction, so that it sees what others committed.

        Parameters
        ----------
        ref
            The table.
        table_id
            Its id.
        before
            The metadata somebody read.

        Returns
        -------
        LoadedTable or None
            The table as it is now; `None` when it was not compacted, or its rows or columns
            changed too, or it cannot be read.
        """
        self._rollback_quietly()
        try:
            _, row = self._find_table(ref)
            if row.id != table_id or row.table_type is not TableType.ICEBERG:
                return None
            loaded = self._to_loaded_table(ref, row)
        except LakanaError:
            return None
        now = loaded.metadata
        if (
            now.current_snapshot_id == before.current_snapshot_id
            or now.current_schema_id != before.current_schema_id
            or not only_compacted_since(now, before.current_snapshot_id)
        ):
            return None
        return loaded

    def _drift_marker(
        self,
        row: Table,
        drift: DriftConfig | None,
        environment_id: uuid.UUID,
        metadata: TableMetadata,
        run: RunContext | None,
    ) -> DriftProfile | None:
        """Queue the drift profile of the snapshot a commit makes current (#341), before the swap.

        Parameters
        ----------
        row
            The table's row.
        drift
            Its `drift:`; `None` queues nothing.
        environment_id
            Its environment.
        metadata
            The metadata the commit makes current.
        run
            The writing run's context; its task run profiles the snapshot after the task.

        Returns
        -------
        DriftProfile or None
            The due row to add after the swap (`drift.queue.mark_table_due`).
        """
        snapshot = metadata.current_snapshot()
        if drift is None or snapshot is None:
            return None
        return mark_table_due(
            self._session,
            row,
            snapshot,
            config=drift,
            now=db_now(self._session),
            environment_id=environment_id,
            # A format v1 table has no sequence numbers, as in `_health_rows`.
            sequence_number=0 if metadata.format_version == 1 else snapshot.sequence_number or 0,
            task_run_id=None if run is None else run.task_run_id,
        )

    def _add_health(
        self, rows: Sequence[TableHealthSignal], messages: Sequence[NotificationDelivery]
    ) -> None:
        """Add a commit's health signal rows and their messages, after the pointer swap.

        The rows are flushed first when there are messages: nothing tells the session that a
        delivery's ``health_signal_id`` needs its signal row inserted before it.

        Parameters
        ----------
        rows
            From `_health_rows`.
        messages
            From `_queue_health`.
        """
        self._session.add_all(rows)
        if messages:
            self._session.flush()
            self._session.add_all(messages)

    def _queue_health(
        self,
        ref: TableRef,
        environment_id: uuid.UUID,
        rows: Sequence[TableHealthSignal],
        run: RunContext | None,
    ) -> list[NotificationDelivery]:
        """Build the messages of a commit's fired health signals (#340), before the swap.

        Everything they need is read here, without flushing, so the pointer swap that locks the
        table's row is followed only by adding them. A ``block`` signal that the writing run's
        own check judges is left to the run's ``failed`` message (`rows_to_tell`). An error that
        is not the database's (a damaged manifest) is logged and queues nothing: it never fails
        the write.

        Parameters
        ----------
        ref
            The table.
        environment_id
            Its environment.
        rows
            The commit's signal rows, not yet added.
        run
            The writing run's context; `None` outside a run.

        Returns
        -------
        list of NotificationDelivery
            To add after `rows`.

        Raises
        ------
        sqlalchemy.exc.SQLAlchemyError
            If the database failed: the commit fails, as for the signal rows themselves.
        """
        fired = [row for row in rows if row.state == "fired"]
        if not fired:  # the usual commit: no statement at all
            return []
        table = ref.dotted()
        task_run_id = None if run is None else run.task_run_id
        try:
            with self._session.no_autoflush:
                blocks = any(row.effect == "block" for row in fired)
                judged = judged_by_run(self._session, task_run_id if blocks else None, table)
                return queue_health_notifications(
                    self._session,
                    environment_id=environment_id,
                    table=table,
                    rows=rows_to_tell(fired, judged=judged),
                    now=fired[0].observed_at,
                )
        except SQLAlchemyError:
            raise
        except Exception as exc:  # a bad manifest must not fail the write
            logger.warning(
                "The health notifications of %s could not be queued (%s).",
                shown(table),
                type(exc).__name__,
            )
            return []

    def _health_rows(
        self,
        ref: TableRef,
        *,
        table_id: uuid.UUID,
        environment_id: uuid.UUID,
        before: TableMetadata | None,
        after: TableMetadata,
        snapshots: Sequence[Snapshot],
        file_io: FileIO,
        effects: HealthEffects,
        files: Sequence[DataFile] | None = None,
        new_table: bool = False,
        own_summaries: bool = False,
    ) -> list[TableHealthSignal]:
        """Observe the health signals of a snapshot this commit makes current (#340).

        Read without flushing, so nothing pending lands ahead of the pointer swap.

        Parameters
        ----------
        ref
            The table.
        table_id
            Its id.
        environment_id
            Its environment.
        before
            The metadata before the commit; `None` for a table being created.
        after
            The metadata the commit makes current.
        snapshots
            Every snapshot the commit adds, in commit order.
        file_io
            Reads the table's storage.
        effects
            The table's effects.
        files
            The data files the commit adds, when the field-id check read them; `None` reads
            them.
        new_table
            Whether the table is being created: it has no history to read.
        own_summaries
            Whether this service wrote the snapshots through pyiceberg (`commit_observations`).

        Returns
        -------
        list of TableHealthSignal
            The rows to add after the swap.
        """
        with self._session.no_autoflush:
            now = db_now(self._session)
            # The weekday of the volume band is the writing jobs' (#565); a new table has no
            # history to compare with, and volume off needs no band.
            zone = (
                UTC
                if new_table or effects.of("volume") == "off"
                else writing_zone(deployed_manifests(self._session, environment_id), ref.dotted())
            )
            pairs = commit_observations(
                self._session,
                table=ref.dotted(),
                table_id=None if new_table else table_id,
                before=before,
                after=after,
                snapshots=snapshots,
                file_io=file_io,
                effects=effects,
                files=files,
                own_summaries=own_summaries,
                now=now,
                zone=zone,
            )
        snapshot = after.current_snapshot()
        return signal_rows(
            pairs,
            environment_id=environment_id,
            table_id=table_id,
            snapshot_id=after.current_snapshot_id,
            # A format v1 table has no sequence numbers: Iceberg reads them as 0, whatever a
            # client wrote into the snapshot.
            sequence_number=None
            if snapshot is None
            else 0
            if after.format_version == 1
            else snapshot.sequence_number or 0,
            now=now,
        )

    def _commit_schema_change(
        self,
        p: PrincipalRef,
        ref: TableRef,
        table_id: uuid.UUID,
        current: TableMetadata,
        updated: TableMetadata,
    ) -> tuple[tuple[dict[str, str], ...], tuple[dict[str, object], ...]] | None:
        """Find the column change of an Iceberg commit, its broken policies and retypes' uses.

        The uses are what other repositories use the columns it retypes for (#446).

        Parameters
        ----------
        p
            The committer; only a write in a task run asks what other repositories use.
        ref
            The table.
        table_id
            The table's id.
        current
            The metadata before the commit.
        updated
            The metadata the commit makes current.

        Returns
        -------
        tuple or None
            The policies and the uses, as stored (possibly none), when the commit removes or
            replaces a column; `None` when it does not.
        """
        if updated.current_schema_id == current.current_schema_id:
            return None
        changed = changed_columns(current.schema(), updated.schema())
        if not changed:
            return None
        broken = broken_policies(
            self._session,
            table_id,
            ref.dotted(),
            changed,
            before=current.schema(),
            after=updated.schema(),
        )
        impact = self._retype_impact(p, ref, current.schema(), changed)
        return tuple(warning.to_json() for warning in broken), impact

    def _retype_impact(
        self, p: PrincipalRef, ref: TableRef, before: Schema, changed: Mapping[str, str]
    ) -> tuple[dict[str, object], ...]:
        """Find what other repositories use the columns a write in a task run retypes for (#446).

        Parameters
        ----------
        p
            The writer; nothing is asked outside a task run.
        ref
            The table.
        before
            Its schema before the write.
        changed
            `changed_columns` of the write.

        Returns
        -------
        tuple of dict
            The uses as stored (`retype_impact`); empty outside a run or without a retype.
        """
        if p.run_context is None:
            return ()
        # Imported here: the metadata graph imports the projects package, which imports this one.
        from lakana_core.catalog.retype_impact import retype_impact, retyped_columns

        columns = retyped_columns((f.name for f in before.fields), changed, REPLACED)
        return retype_impact(self._session, p, ref.environment, ref.dotted(), columns)

    def roll_back(
        self,
        p: PrincipalRef,
        ref: TableRef,
        *,
        run_id: uuid.UUID,
        task_run_id: uuid.UUID,
        written: Written,
        failed_checks: Sequence[str],
        foreign_change: bool = False,
    ) -> Rollback:
        """Set a table back to what it was before a run's write, if it still is what the run wrote.

        The one operation that undoes a write. It decides by what it
        finds: the table must still be the table the run wrote (same id) and its current
        snapshot must still be the snapshot the run made. Then, in one metadata commit that
        requires exactly that, it sets `main` back to the snapshot before (and the schema the
        earlier snapshot was written with), tags the run's snapshot, records the audit event
        and the outcome on the failed blocking results and clears the task run's *written*
        stamp. A first build (`written.publishes`) instead loses its current snapshot and is
        marked not published. Anyone else's commit since the run's write moves the snapshot or
        the metadata pointer, so the requirement fails and nothing is discarded; a pointer that
        moved without a new snapshot (a property change) is tried once more.

        Authorized as a write of the table by the acting principal and held by the write guard
        like any commit; no route offers it.

        Parameters
        ----------
        p
            The acting principal: the run's principal.
        ref
            The checked table.
        run_id
            The run whose check failed.
        task_run_id
            The task run whose write is set back.
        written
            What the task run's write did.
        failed_checks
            The names of the failed blocking checks, for the audit event.
        foreign_change
            The caller found the table changed although the task run has no write of its own
            (a Python task run without a tip, `TaskRun.own_snapshot_id`): what differs from
            before is somebody else's. Nothing is looked at and nothing is touched; the outcome
            is ``changed_since`` with `CHANGED_BY_ANOTHER_REASON`, authorized, guarded and
            recorded like any other. Without it a `Written` that names no snapshot would read
            as "nothing written", or as a first build to mark not published.

        Returns
        -------
        Rollback
            The outcome, and for `FAILED` the reason.

        Raises
        ------
        PermissionDenied
            If `p` may not write the table, or the write guard refuses (a superseded claim,
            another asset, a protected environment without a covering run context).
        """
        securable = Securable.table_scope(ref.environment, ref.namespace, ref.name)
        self._authz.authorize(p, Action.WRITE_TABLE, securable)
        # What an earlier write of this service noted and then failed to commit is not this
        # rollback's evidence.
        self._guard.forget_result()
        self._guard.check(
            p, ref.environment, WriteOperation.COMMIT, table_target(ref), rollback=True
        )
        self._require_own_task(p, ref, task_run_id)
        # The claim this attempt holds: a bound caller's own (the guard has just checked it is
        # the task's), so the landed check after a lost acknowledgement looks for this
        # attempt's row; read from the task run only for a caller without one.
        context = p.run_context
        claim = context.claim if context is not None else None
        if claim is None:
            claim = self._session.execute(
                select(TaskRun.claim_count).where(TaskRun.id == task_run_id)
            ).scalar_one_or_none()
        detail: dict[str, object] = {
            "task_run_id": str(task_run_id),
            "claim": claim,
            "run_id": str(run_id),
            "table": ref.dotted(),
            "before": written.snapshot_before,
            "after": written.snapshot_after,
            "checks": list(failed_checks),
        }
        result = Rollback(RollbackOutcome.FAILED, _KEPT_CHANGING)
        if foreign_change:
            result = Rollback(RollbackOutcome.CHANGED_SINCE, CHANGED_BY_ANOTHER_REASON)
        for _ in range(0 if foreign_change else 2):
            try:
                result = self._roll_back_once(
                    p, ref, securable, run_id, task_run_id, written, detail
                )
            except ConflictError:
                self._rollback_quietly()
                continue
            except PermissionDenied:
                raise
            except NotFoundError:
                self._rollback_quietly()
                result = Rollback(RollbackOutcome.CHANGED_SINCE, _DROPPED)
            except _RollbackReason as exc:
                self._rollback_quietly()
                result = Rollback(RollbackOutcome.FAILED, str(exc))
            except LakanaError as exc:
                # Not a text this module worded: it can name a storage location (unreadable
                # metadata does), and the reason is shown to whoever may read the run. The
                # full text is the operator's.
                logger.warning(
                    "The rollback of %s failed: %s: %s",
                    shown(ref.dotted()),
                    type(exc).__name__,
                    exc,
                )
                self._rollback_quietly()
                result = Rollback(
                    RollbackOutcome.FAILED, _STORAGE_FAILED.format(error=type(exc).__name__)
                )
            except (DBAPIError, OSError) as exc:
                result = self._after_database_error(exc, ref, task_run_id, claim, written)
            break
        if (
            result.outcome not in _COMMITTED_BY_THE_ROLLBACK
            and result.reason != ROLLBACK_NOT_KNOWN_REASON
        ):
            try:
                # The claim is checked again, and then once more under lock by `record_pending`:
                # a commit that failed has consumed the guard's earlier check, and the task may
                # have been claimed again (and rolled back by the new claim) since. A stale
                # attempt records nothing; it is refused as any stale write is.
                self._guard.check(
                    p, ref.environment, WriteOperation.COMMIT, table_target(ref), rollback=True
                )
                self._record_rollback(p, securable, task_run_id, result.outcome, detail)
                self._guard.record_pending()
                self._session.commit()
            except (DBAPIError, OSError) as exc:
                logger.warning(
                    "The database failed while recording a rollback of %s: %s",
                    shown(ref.dotted()),
                    type(exc).__name__,
                )
                self._rollback_quietly()
        return result

    def _after_database_error(
        self,
        exc: Exception,
        ref: TableRef,
        task_run_id: uuid.UUID,
        claim: int | None,
        written: Written,
    ) -> Rollback:
        """Say what became of a rollback during which the database failed.

        The failure may have come after the server applied the commit (a lost acknowledgement),
        so the answer is read back before anything is recorded: the commit landed if and only
        if this rollback's own audit event is there (see `_rollback_landed`). A rollback that
        landed already wrote its event and the results' outcome in its own transaction.

        The catch is wide on purpose (`DBAPIError`, and the raw `OSError` some drivers raise
        after a server-side cut). `DBAPIError` also covers integrity and programming errors,
        which would be a bug here, so every catch is logged with the error's class and the
        table, never SQL or parameters.

        Parameters
        ----------
        exc
            The error.
        ref
            The checked table.
        task_run_id
            The task run whose write is set back.
        claim
            The claim this attempt runs under.
        written
            What the task run's write did.

        Returns
        -------
        Rollback
            The committed outcome if it landed, `FAILED` with `ROLLBACK_REFUSED_REASON` if it
            did not, `FAILED` with `ROLLBACK_NOT_KNOWN_REASON` if that cannot be found out.
        """
        logger.warning(
            "The database failed during the rollback of %s: %s",
            shown(ref.dotted()),
            type(exc).__name__,
        )
        self._rollback_quietly()
        try:
            landed = self._rollback_landed(ref, task_run_id, claim, written.table_id)
        except Exception as reading:
            logger.warning(
                "The outcome of the rollback of %s could not be read back: %s",
                shown(ref.dotted()),
                type(reading).__name__,
            )
            self._rollback_quietly()
            return Rollback(RollbackOutcome.FAILED, ROLLBACK_NOT_KNOWN_REASON)
        if landed is not None:
            return Rollback(landed)
        return Rollback(RollbackOutcome.FAILED, ROLLBACK_REFUSED_REASON)

    def _rollback_landed(
        self, ref: TableRef, task_run_id: uuid.UUID, claim: int | None, table_id: uuid.UUID
    ) -> RollbackOutcome | None:
        """Say whether a rollback's commit reached the database, from its own audit event.

        The event of outcome `rolled_back` or `unpublished` for this task run and this claim is
        inserted in the rollback's transaction and nowhere else, and no later commit can hide
        it; the table's present state is not asked (someone else may have written since, and a
        marker an earlier attempt left would be taken for this attempt's).

        Read fresh on a new transaction. On PostgreSQL the table's row is first read with a
        locking read (`FOR SHARE`, bounded by `LOCK_TIMEOUT_SECONDS`) as `_commit_landed`
        does: the rollback's transaction holds that row's lock from its `UPDATE` until it ends,
        so a commit still inside its `COMMIT` is waited for and its event is then visible. No
        transaction is left open.

        Parameters
        ----------
        ref
            The checked table.
        task_run_id
            The task run whose write is set back.
        claim
            The claim of the attempt that asks.
        table_id
            The table's id, for the locking read.

        Returns
        -------
        RollbackOutcome or None
            The committed outcome the event names, or `None` if this attempt left no event.
        """
        try:
            if self._session.get_bind().dialect.name == "postgresql":
                self._session.execute(
                    text(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT_SECONDS}s'")  # nosec B608
                )
            self._session.execute(
                select(Table.id).where(Table.id == table_id).with_for_update(read=True)
            ).first()
            # Compared as text, never cast to a number: a stored claim that is not a number
            # neither fails the statement (PostgreSQL) nor reads as 0 (SQLite). A stored int
            # reads as its digits on both (`->>` gives text; SQLite casts the int).
            stored_claim = cast(AuditEvent.detail["claim"].as_string(), String)
            outcome = self._session.execute(
                select(AuditEvent.detail["outcome"].as_string())
                .where(
                    AuditEvent.event_type == AuditEventType.TABLE_ROLLED_BACK,
                    AuditEvent.securable_environment == ref.environment,
                    AuditEvent.securable_table == ref.name,
                    AuditEvent.detail["task_run_id"].as_string() == str(task_run_id),
                    stored_claim.is_(None) if claim is None else stored_claim == str(claim),
                    AuditEvent.detail["outcome"].as_string().in_(sorted(_LANDED_OUTCOMES)),
                )
                .limit(1)
            ).scalar_one_or_none()
            return None if outcome is None else RollbackOutcome(outcome)
        finally:
            self._session.rollback()

    def _require_own_task(self, p: PrincipalRef, ref: TableRef, task_run_id: uuid.UUID) -> None:
        """Refuse a run context that is not the task whose write is being set back.

        The guard decides whether a context is live and, in a protected environment or in the
        claim form, whether the target is the task's own asset. The query-run form in an
        unprotected environment is left to grants by the guard; a rollback is held to the
        task's own asset in every form, and the ids the caller passes must be the context's.

        Parameters
        ----------
        p
            The acting principal.
        ref
            The checked table.
        task_run_id
            The task run the caller says it is rolling back for.

        Raises
        ------
        PermissionDenied
            With `OTHER_ASSET_MESSAGE` if the principal's context names another task run than
            `task_run_id`, or its task's asset is not `ref`.
        """
        context = p.run_context
        if context is None:
            return
        asset = self._session.execute(
            select(TaskRun.asset).where(TaskRun.id == context.task_run_id)
        ).scalar_one_or_none()
        if (
            context.task_run_id != task_run_id
            or asset is None
            or tuple(asset.split(".")) != table_target(ref)
        ):
            raise PermissionDenied(
                OTHER_ASSET_MESSAGE.format(
                    asset=shown(asset or ""), operation="commit", target=shown(ref.dotted())
                )
            )

    def _roll_back_once(
        self,
        p: PrincipalRef,
        ref: TableRef,
        securable: Securable,
        run_id: uuid.UUID,
        task_run_id: uuid.UUID,
        written: Written,
        detail: dict[str, object],
    ) -> Rollback:
        """Decide by what the table is now, and commit when there is something to set back.

        Everything the rollback changes (the marker, the cleared stamp, the note put back when
        the table's note names this run's data, the audit event, the results, the pointer) is one
        transaction: `commit_table` commits it, and a
        `ConflictError` rolls all of it back in the caller. For an outcome that changes
        nothing, the caller records the event.

        Parameters
        ----------
        p
            The acting principal.
        ref
            The checked table.
        securable
            Its securable.
        run_id
            The run whose check failed.
        task_run_id
            The task run whose write is set back.
        written
            What the task run's write did.
        detail
            The audit detail so far; gains the schema ids on the path that moves `main`.

        Returns
        -------
        Rollback
            The outcome.

        Raises
        ------
        _RollbackReason
            With `_BEFORE_IS_GONE` if the snapshot to go back to no longer exists.
        ConflictError
            If another writer committed since the table was read.
        """
        try:
            _, row = self._find_table(ref)
        except NotFoundError:
            return Rollback(RollbackOutcome.CHANGED_SINCE, _DROPPED)
        if row.table_type is not TableType.ICEBERG:
            return Rollback(RollbackOutcome.NOT_A_TABLE)
        if row.id != written.table_id or row.metadata_location is None:
            return Rollback(RollbackOutcome.CHANGED_SINCE)
        table_id, expected = row.id, row.metadata_location
        resolved = self._storage.for_environment(ref.environment)  # reads the database
        with _storage_errors_as_lakana(True):
            current = read_metadata(resolved.file_io, expected)
        before, after = written.snapshot_before, written.snapshot_after
        if after is None and not written.publishes:
            return Rollback(RollbackOutcome.NOTHING_WRITTEN)
        if current.current_snapshot_id != after:
            return Rollback(RollbackOutcome.CHANGED_SINCE)
        outcome = RollbackOutcome.UNPUBLISHED if written.publishes else RollbackOutcome.ROLLED_BACK
        updates: list[TableUpdate] = []
        if after is not None:
            updates.append(
                SetSnapshotRefUpdate(
                    ref_name=failed_snapshot_tag(run_id),
                    type="tag",
                    snapshot_id=after,
                    max_ref_age_ms=FAILED_SNAPSHOT_KEEP_DAYS * 24 * 60 * 60 * 1000,
                )
            )
            if written.publishes or before is None:
                updates.append(RemoveSnapshotRefUpdate(ref_name="main"))
            else:
                before_snapshot, after_snapshot = (
                    current.snapshot_by_id(before),
                    current.snapshot_by_id(after),
                )
                if before_snapshot is None or after_snapshot is None:
                    raise _RollbackReason(_BEFORE_IS_GONE)
                schema_before, schema_after = before_snapshot.schema_id, after_snapshot.schema_id
                detail.update(schema_before=schema_before, schema_after=schema_after)
                updates.append(
                    SetSnapshotRefUpdate(ref_name="main", type="branch", snapshot_id=before)
                )
                if (
                    schema_before is not None
                    and schema_before != schema_after
                    and schema_after == current.current_schema_id
                ):
                    updates.append(SetCurrentSchemaUpdate(schema_id=schema_before))
        restores_schema = any(isinstance(u, SetCurrentSchemaUpdate) for u in updates)

        def settle() -> None:
            """Mark, clear the stamp, restore the note and record: the statements after the swap.

            The health signals of the snapshots set back are marked as set back, or deleted
            for a first build left not published (`forget_set_back`, #340), and the record of
            the files they read is deleted, so the next run reads them again (#344). A set-back that
            makes the schema before current again also drops the task run's column change
            (`TaskRun.schema_change_json`): the columns and their field ids are the old ones
            again, so neither the note, the warnings nor the notification line may say
            otherwise.
            """
            if restores_schema:
                self._session.execute(
                    update(TaskRun)
                    .where(TaskRun.id == task_run_id)
                    .values(schema_change_json=null())
                    .execution_options(synchronize_session=False)
                )
            if written.publishes:
                self._session.execute(
                    update(Table)
                    .where(Table.id == table_id)
                    .values(unpublished_run_id=run_id)
                    .execution_options(synchronize_session=False)
                )
            until = None if written.publishes or before is None else before
            forget_set_back(self._session, table_id, current, after=after, until=until)
            forget_files_read(self._session, table_id, own_chain(current, after, until))
            self._clear_stamp(task_run_id)
            restored = restore_kept(
                self._session,
                table_id,
                run_id=run_id,
                task_run_id=task_run_id,
                snapshot_before=written.snapshot_before,
                snapshot_after=written.snapshot_after,
            )
            self._record_rollback(
                p, securable, task_run_id, outcome, {**detail, **(restored or {})}
            )

        if not updates:  # a first build without rows: only the marker, no pointer swap
            # Conditional on the pointer this decision was made on: a commit that landed since
            # (it moves the pointer) must not find a marker on a table that now has data. Short
            # transaction, no storage I/O between its statements.
            marked = self._session.execute(
                update(Table)
                .where(Table.id == table_id, Table.metadata_location == expected)
                .values(unpublished_run_id=run_id)
                .execution_options(synchronize_session=False)
            )
            if rowcount(marked) != 1:
                raise ConflictError(f"{ref.dotted()} changed since the rollback was prepared.")
            self._clear_stamp(task_run_id)
            restored = restore_kept(
                self._session,
                table_id,
                run_id=run_id,
                task_run_id=task_run_id,
                snapshot_before=written.snapshot_before,
                snapshot_after=written.snapshot_after,
            )
            self._record_rollback(
                p, securable, task_run_id, outcome, {**detail, **(restored or {})}
            )
            self._guard.record_pending()
            self._session.commit()
            return Rollback(outcome)
        # The statements of `settle` run after the metadata file is uploaded and the pointer
        # swapped, so that no row lock is held across the upload and the lock order is a
        # write's (`tables`, then `task_runs`).
        self.commit_table(
            p,
            ref,
            requirements=[
                AssertTableUUID(uuid=table_id),
                AssertRefSnapshotId(ref="main", snapshot_id=after),
            ],
            updates=updates,
            expected_metadata_location=expected,
            internal_rollback=True,
            after_swap=settle,
        )
        return Rollback(outcome)

    def _clear_stamp(self, task_run_id: uuid.UUID) -> None:
        """Clear a task run's *written* stamp, uncommitted: its write has been dealt with.

        The tip of the task run's own chain of writes (`own_snapshot_id`) goes with it: the
        table is back at the baseline, so the task run has no write of its own in it any
        more. If the task is tried again (the worker was lost before it recorded the failure
        that this set-back belongs to), its next write is staged on the baseline and starts a
        new chain; with the old tip left in place that write would not be recognised, and its
        failed check would leave the data and blame another writer.

        Parameters
        ----------
        task_run_id
            The task run.
        """
        self._session.execute(
            update(TaskRun)
            .where(TaskRun.id == task_run_id)
            .values(
                written_table_id=None,
                written_snapshot_before=None,
                written_snapshot_after=None,
                written_publishes=None,
                own_snapshot_id=None,
            )
            .execution_options(synchronize_session=False)
        )

    def _record_rollback(
        self,
        p: PrincipalRef,
        securable: Securable,
        task_run_id: uuid.UUID,
        outcome: RollbackOutcome,
        detail: dict[str, object],
    ) -> None:
        """Add a rollback's audit event and the outcome on the task's failed results, uncommitted.

        Parameters
        ----------
        p
            The acting principal.
        securable
            The checked table's securable.
        task_run_id
            The task run whose blocking results get the outcome.
        outcome
            What the rollback did.
        detail
            The audit detail, without the outcome.
        """
        AuditService(self._session).record(
            p.id,
            AuditEventType.TABLE_ROLLED_BACK,
            securable=securable,
            detail={**detail, "outcome": outcome.value},
        )
        self._session.execute(
            update(CheckResult)
            .where(
                CheckResult.task_run_id == task_run_id,
                CheckResult.on_failure == "block",
                CheckResult.outcome.in_([CheckOutcome.FAILED, CheckOutcome.ERRORED]),
            )
            .values(rollback_outcome=outcome)
            .execution_options(synchronize_session=False)
        )

    def check_can_append(
        self,
        p: PrincipalRef,
        ref: TableRef,
        *,
        expected_snapshot_id: ExpectedSnapshot | None = None,
    ) -> None:
        """Cheaply verify an append would be authorized, before any data is read.

        A server-side caller reading a request body incrementally (the
        governed Arrow-append route) wants to refuse an unauthorized or
        nonexistent-table request before spending any time or memory on the
        body at all, rather than only after decoding it. This method is
        exactly :meth:`append`'s own opening authorization and table-kind
        check, factored out so a caller can run it first; :meth:`append`
        calls it too and then re-authorizes and re-resolves the table
        itself, so this early check is an optimization, never a substitute
        for the authoritative one immediately before the actual write —
        the table's grants or type could still change between the two
        calls.

        Parameters
        ----------
        p
            The acting principal.
        ref
            The table an append is being considered for.
        expected_snapshot_id
            The caller's precondition, if any. ``none`` is refused here when the table already
            has a snapshot, so the caller's body is never read.

        Raises
        ------
        NotFoundError
            If the table does not exist.
        ValidationError
            If the table is not `ICEBERG` (managed); an artifact gets its own
            message.
        PermissionDenied
            If the principal may not write to this table.
        ConflictError
            If `expected_snapshot_id` is ``none`` and the table already has a snapshot.
        """
        securable = Securable.table_scope(ref.environment, ref.namespace, ref.name)
        self._authz.authorize(p, Action.WRITE_TABLE, securable)
        _, row = self._find_table(ref)
        if row.table_type is TableType.ARTIFACT:
            raise ValidationError(artifact_refusal(ref.dotted(), "appending rows"))
        if row.table_type is not TableType.ICEBERG:
            raise ValidationError("Appends are only supported on managed (Iceberg) tables.")
        self._refuse_create_pin_on_snapshot(ref, row, expected_snapshot_id)

    def _refuse_create_pin_on_snapshot(
        self, ref: TableRef, row: Table, expected_snapshot_id: ExpectedSnapshot | None
    ) -> None:
        """Refuse ``expected_snapshot_id=none`` on a table that already has a snapshot.

        Parameters
        ----------
        ref
            The table.
        row
            Its row.
        expected_snapshot_id
            The caller's precondition, if any.

        Raises
        ------
        ConflictError
            If the pin is ``none`` and the table's metadata shows a current snapshot.
        """
        if (
            expected_snapshot_id == "none"
            and self._to_loaded_table(ref, row).metadata.current_snapshot_id is not None
        ):
            raise ConflictError(
                f"{ref.dotted()} already has data, so it cannot be created again. A run or "
                "load that creates a table: retry, it will update the table. A call that sets "
                "expected_snapshot_id: pass the table's current snapshot id or leave it out."
            )

    def _existing_table(self, ref: TableRef) -> Table | None:
        """Look a table up without raising.

        Parameters
        ----------
        ref
            The table.

        Returns
        -------
        Table or None
            The row, or `None` if the table, its namespace or its
            environment does not exist.
        """
        try:
            _, row = self._find_table(ref)
        except NotFoundError:
            return None
        return row

    def check_can_replace(
        self,
        p: PrincipalRef,
        ref: TableRef,
        *,
        expected_snapshot_id: ExpectedSnapshot | None = None,
    ) -> None:
        """Cheaply verify a replace would be authorized, before any data is read.

        `check_can_append`'s counterpart for `replace`, which may create its
        target (`expected_snapshot_id="none"` on a missing table). `WRITE_TABLE`
        is checked first in every case, so a caller without it gets the same
        denial whether or not the table exists.

        Parameters
        ----------
        p
            The acting principal.
        ref
            The table.
        expected_snapshot_id
            The caller's precondition, if any.

        Raises
        ------
        PermissionDenied
            Without `WRITE_TABLE`, or without `CREATE_TABLE` when the upload
            would create the table.
        NotFoundError
            If the table does not exist and no precondition was given.
        ConflictError
            If the table does not exist and a snapshot id was expected.
        ValidationError
            If the table is not a managed table.
        """
        self._check_can_write_or_create(
            p,
            ref,
            expected_snapshot_id,
            artifact_operation="replacing rows",
            unmanaged="Replaces are only supported on managed (Iceberg) tables.",
        )

    def check_can_merge(
        self,
        p: PrincipalRef,
        ref: TableRef,
        *,
        expected_snapshot_id: ExpectedSnapshot | None = None,
    ) -> None:
        """Cheaply verify a merge would be authorized, before any data is read.

        The rules of `check_can_replace` (`WRITE_TABLE` first, `CREATE_TABLE` as well when the
        merge would create a missing table with `expected_snapshot_id="none"`), and `READ_TABLE`
        right after `WRITE_TABLE`: a merge compares the batch with the table's rows, and its
        counts and refusals tell what it found. For the same reason a merge is refused while a
        row filter or column mask on the table applies to `p`, as `read_watermark` is.

        One exception in how the `READ_TABLE` step is checked: a task attempt's bound token
        merging into its own asset. Such a token may read only the task's declared inputs,
        never its own asset, but writing that asset is the task's job. So for it, `READ_TABLE`
        is checked against the principal's own grants without the token's narrowing (the
        principal must still hold it, as its personal token would need to), after
        `WRITE_TABLE` has held the token to its environment and its own asset; the write
        guard's own-asset rule (`WriteOperation.MERGE`) holds it there too. The row filter and
        column mask refusal runs against the same principal, so a task of a filtered or masked
        principal cannot merge either.

        Parameters
        ----------
        p
            The acting principal.
        ref
            The table.
        expected_snapshot_id
            The caller's precondition, if any.

        Raises
        ------
        PermissionDenied
            Without `WRITE_TABLE` or `READ_TABLE`, or without `CREATE_TABLE` when the merge
            would create the table.
        NotFoundError
            If the table does not exist and no precondition was given.
        ConflictError
            If the table does not exist and a snapshot id was expected.
        ValidationError
            If the table is not a managed table, or a row filter or column mask on it applies
            to `p`.
        """
        self._check_can_compare(
            p,
            ref,
            expected_snapshot_id,
            artifact_operation="merging rows",
            unmanaged="Merges are only supported on managed (Iceberg) tables.",
            hidden=(
                f"Merges into {ref.dotted()} are refused while a row filter or column mask "
                "applies to you on it: a merge compares your rows with rows you can't see."
            ),
        )

    def check_can_history(
        self,
        p: PrincipalRef,
        ref: TableRef,
        *,
        expected_snapshot_id: ExpectedSnapshot | None = None,
    ) -> None:
        """Cheaply verify a history write would be authorized, before any data is read.

        The rules of `check_can_merge`, for the same reasons: `WRITE_TABLE`, then `READ_TABLE`
        (a bound task token on its own asset checked without its narrowing), `CREATE_TABLE` as
        well when the write would create the table, and refused while a row filter or column mask
        on the table applies to `p`: a history write reads every open version, and its counts
        tell what it found.

        Parameters
        ----------
        p
            The acting principal.
        ref
            The table.
        expected_snapshot_id
            The caller's precondition, if any.

        Raises
        ------
        PermissionDenied
            Without `WRITE_TABLE` or `READ_TABLE`, or without `CREATE_TABLE` for a create.
        NotFoundError
            For a missing table without a precondition.
        ConflictError
            For a missing table where a snapshot id was expected.
        ValidationError
            For a table that is not managed, or a row filter or column mask on the table that
            applies to `p`.
        """
        self._check_can_compare(
            p,
            ref,
            expected_snapshot_id,
            artifact_operation="writing history",
            unmanaged="History writes are only supported on managed (Iceberg) tables.",
            hidden=(
                f"History writes into {ref.dotted()} are refused while a row filter or column "
                "mask applies to you on it: a history write compares your rows with rows you "
                "can't see."
            ),
        )

    def _check_can_compare(
        self,
        p: PrincipalRef,
        ref: TableRef,
        expected_snapshot_id: ExpectedSnapshot | None,
        *,
        artifact_operation: str,
        unmanaged: str,
        hidden: str,
    ) -> None:
        """Run the pre-check of a write that compares its rows with the table's.

        Parameters
        ----------
        p
            The acting principal.
        ref
            The table.
        expected_snapshot_id
            The caller's precondition, if any.
        artifact_operation
            What was attempted, for `artifact_refusal`.
        unmanaged
            The refusal for a table that is neither managed nor an artifact.
        hidden
            The first sentence of the refusal while a row filter or column mask applies to `p`.

        Raises
        ------
        ValidationError
            While a row filter or column mask on the table applies to `p`; the rest as
            `_check_can_write_or_create` raises it.
        """
        row = self._check_can_write_or_create(
            p,
            ref,
            expected_snapshot_id,
            artifact_operation=artifact_operation,
            unmanaged=unmanaged,
            read_as=replace(p, task_scope=None) if _bound_to_own_asset(p, ref) else p,
        )
        if row is None:
            return
        policy = PolicyResolver(self._session).resolve(p, ref, table_id=row.id)
        if policy.row_filters or policy.column_masks:
            raise ValidationError(
                f"{hidden} Ask someone the table is not filtered or masked for to run it, or ask "
                "an owner to lift the filter or mask for you."
            )

    def _check_can_write_or_create(
        self,
        p: PrincipalRef,
        ref: TableRef,
        expected_snapshot_id: ExpectedSnapshot | None,
        *,
        artifact_operation: str,
        unmanaged: str,
        read_as: PrincipalRef | None = None,
    ) -> Table | None:
        """Run the pre-check of a write that may create its target.

        Parameters
        ----------
        p
            The acting principal.
        ref
            The table.
        expected_snapshot_id
            The caller's precondition, if any.
        artifact_operation
            What was attempted, for `artifact_refusal`.
        unmanaged
            The refusal for a table that is neither managed nor an artifact.
        read_as
            Authorize `READ_TABLE` too, right after `WRITE_TABLE`, for this principal (`p`, or
            `p` without its task token's narrowing).

        Returns
        -------
        Table or None
            The table's row, or `None` when the write would create the table.

        Raises
        ------
        PermissionDenied
            As `check_can_replace`.
        NotFoundError
            As `check_can_replace`.
        ConflictError
            As `check_can_replace`.
        ValidationError
            As `check_can_replace`.
        """
        securable = Securable.table_scope(ref.environment, ref.namespace, ref.name)
        self._authz.authorize(p, Action.WRITE_TABLE, securable)
        if read_as is not None:
            self._authz.authorize(read_as, Action.READ_TABLE, securable)
        row = self._existing_table(ref)
        if row is None:
            if expected_snapshot_id is None:
                self._find_table(ref)
            if expected_snapshot_id != "none":
                raise ConflictError(target_changed_message(ref.dotted()))
            self._authz.authorize(p, Action.CREATE_TABLE, securable)
            return None
        if row.table_type is TableType.ARTIFACT:
            raise ValidationError(artifact_refusal(ref.dotted(), artifact_operation))
        if row.table_type is not TableType.ICEBERG:
            raise ValidationError(unmanaged)
        self._refuse_create_pin_on_snapshot(ref, row, expected_snapshot_id)
        return row

    def check_can_load(
        self,
        p: PrincipalRef,
        ref: TableRef,
        *,
        write: str,
        expected_snapshot_id: ExpectedSnapshot | None,
        schema: pa.Schema | None = None,
    ) -> bool:
        """Verify a load (`lakana load`) may write its target, before any data is read.

        In this order: the target is in the bronze layer (`require_bronze`); the caller may
        write it (`check_can_append`, or `check_can_replace`, which also asks `CREATE_TABLE`
        when `expected_snapshot_id` is ``none`` and the table is missing); the environment's
        write guard allows it (a protected environment needs break glass with
        `MANAGE_ENVIRONMENT`; recorded by the write, not here); the namespace of a table the
        load would create exists, and a missing table has the pin ``none``. With `schema`, a
        table the load would create gets no column name twice, and an existing table is checked
        against it as the write would check the rows: column for column for an append, by the
        schema rules of a replace without evolving it.

        Parameters
        ----------
        p
            The acting principal.
        ref
            The table.
        write
            ``replace`` or ``append``.
        expected_snapshot_id
            The caller's precondition; ``none`` on a first load.
        schema
            The schema of the rows the load would write, or `None` to check only the target.

        Returns
        -------
        bool
            `True` when the load would create the table.

        Raises
        ------
        ValidationError
            For a target outside bronze, a table that is not managed, a repeated column name
            for a table the load would create, or a schema the write would refuse (the message
            shows the difference).
        PermissionDenied
            As `check_can_append` and `check_can_replace`, and as the write guard refuses a
            write to a protected environment.
        NotFoundError
            For a missing namespace (naming the command that creates it), or a missing table
            without ``none`` (naming the pin that creates it).
        ConflictError
            When the table's current snapshot is not `expected_snapshot_id` (``none`` on a
            table that exists included), as the write would find.
        """
        require_bronze(ref)
        missing_without_pin = False
        try:
            if write == "append" and expected_snapshot_id != "none":
                self.check_can_append(p, ref)
            else:
                self.check_can_replace(p, ref, expected_snapshot_id=expected_snapshot_id)
        except NotFoundError:
            # Only a missing table without a pin gets here, after `WRITE_TABLE` was granted:
            # name the namespace if that is missing too, else the pin that creates the table.
            if expected_snapshot_id is not None or self._existing_table(ref) is not None:
                raise
            missing_without_pin = True
        row = self._existing_table(ref)
        appends = row is not None and write == "append" and expected_snapshot_id != "none"
        self._guard.check(
            p,
            ref.environment,
            WriteOperation.APPEND if appends else WriteOperation.WRITE,
            table_target(ref),
            record_break_glass=False,
        )
        if row is None:
            namespace = ".".join(ref.namespace.parts)
            try:
                self._find_namespace(self._find_environment(ref.environment), ref.namespace)
            except NotFoundError:
                raise NotFoundError(
                    f"Namespace `{shown(namespace)}` does not exist in "
                    f"{shown(ref.environment)!r}: create it with `lakana ns create "
                    f"{command_word(shown(namespace))} --env "
                    f"{command_word(shown(ref.environment))}`, then load again."
                ) from None
            if missing_without_pin:
                raise NotFoundError(
                    f"Table `{shown(ref.dotted())}` does not exist in {shown(ref.environment)!r}: "
                    "a first load passes expected_snapshot_id=none, which creates it."
                )
            if schema is not None:
                seen: set[str] = set()
                for name in schema.names:
                    if name in seen:
                        raise ValidationError(
                            f"Column {shown(name)!r} appears more than once in the rows sent; "
                            "rename one and load again."
                        )
                    seen.add(name)
            return True
        current = self._to_loaded_table(ref, row).metadata
        if expected_snapshot_id is not None and not only_compacted_since(
            current, expected_snapshot_value(expected_snapshot_id)
        ):
            raise ConflictError(target_changed_message(ref.dotted()))
        if schema is not None:
            if write == "append":
                validate_arrow_schema(current.schema(), schema.empty_table())
            else:
                plan_schema(
                    current.schema(),
                    arrow_to_iceberg_schema(schema),
                    evolve=False,
                    last_column_id=current.last_column_id,
                    next_schema_id=max(s.schema_id for s in current.schemas) + 1,
                    table_name=ref.dotted(),
                )
        return False

    @_naming_a_damaged_table
    @_again_after_a_compaction
    def append(
        self,
        p: PrincipalRef,
        ref: TableRef,
        data: pa.Table,
        *,
        sources: Sequence[str] = (),
        source_versions: SourceVersions | None = None,
        expected_snapshot_id: ExpectedSnapshot | None = None,
        files_read: FilesReadReport | None = None,
    ) -> AppendResult:
        """Append rows to a managed table.

        Authorization and the managed-table-type check are :meth:`check_can_append`'s
        (called first, below) — this method always re-runs both itself
        rather than trusting a caller's earlier call to still hold, since
        the table's grants or type could have changed since.

        `data`'s field and schema metadata is stripped first
        (`strip_field_metadata`): pyiceberg's
        writer honours a `PARQUET:field_id` metadata entry when present,
        writing that column by its declared id rather than by name, even
        though the schema check right after validates identity purely by
        name — caller-supplied metadata with a stale or mismatched
        `field_id` was reproduced committing swapped columns (`a=99, b=1`)
        despite passing that by-name check. With metadata stripped,
        pyiceberg has nothing left to key off but the same column
        order/name `validate_arrow_schema` already checks. `data`'s Arrow
        schema is then checked, column by column, against the table's
        Iceberg schema before anything is written or committed — an extra
        column, a missing column, a type mismatch, a nullability mismatch,
        or a null in a column the table requires to be non-null, is
        refused by name, before any I/O. The write itself is staged with
        pyiceberg against a `StaticTable` built from this environment's
        resolved `FileIO` (so a remote backend works, unlike
        `StaticTable.from_metadata`'s own scheme-guessing default), then
        published through :meth:`commit_table`, so an append is subject to
        the same the snapshot guards (location immutability, manifest-list
        confinement) as every other write.

        The `TABLE_APPENDED` audit event is added to the session, not
        committed, before :meth:`commit_table` is called: `commit_table`
        performs the actual compare-and-swap and commits the session
        itself, so the pending audit row rides along in the same
        transaction as the pointer move — both persist together, or (on a
        lost race, or any other failure from recording the event or from
        `commit_table`) neither does, since the session is rolled back
        before the error is re-raised.

        Parameters
        ----------
        p
            The acting principal.
        ref
            The table to append to.
        data
            The rows to append.
        sources
            Dotted names of the tables `data` was derived from.
            Each must exist and be READ-able by `p`, checked before anything
            is written; one lineage edge per source is recorded with the
            commit.
        source_versions
            The version of each source that is an artifact, by dotted name,
            when the caller read a specific one; see
            :meth:`resolve_lineage_sources`.
        expected_snapshot_id
            The table's current snapshot as the caller read it, or ``none``
            for "no snapshot yet"; the append commits only while that still
            holds, even for zero rows. A missing table is `NotFoundError`
            whatever is expected.
        files_read
            The files a run of a deployed asset read for these rows (#344), recorded with the
            commit's snapshot in its transaction; nothing when no snapshot is committed.

        Returns
        -------
        AppendResult
            What was written. `snapshot_id` is `None`, and nothing is
            committed or audited, when `data` has zero rows.

        Raises
        ------
        UnsupportedTableError
            If a manifest does not have the length its manifest list states (`MANIFEST_LENGTH`).
        NotFoundError
            If the table does not exist, or a declared source does not exist.
        ValidationError
            If the table is not `ICEBERG` (managed), or `data`'s schema does
            not match the table's.
        ConflictError
            If another writer committed first, or `expected_snapshot_id` no
            longer matches.
        PermissionDenied
            If the principal may not write to this table, or may not read a
            declared source.

        Notes
        -----
        The data files, manifests, and manifest list this append's
        transaction wrote are listed once, immediately after staging —
        never inside a failure handler. Listing them requires reading those
        same files back from storage, and a failure doing so (the same
        outage that may go on to fail the commit) must not itself replace
        the caller's real error the way it would if it ran inside an
        `except` block; at this point nothing has been audited or attempted
        yet, so letting that failure propagate directly is the correct
        "abort cleanly" outcome, and it is fine for it to surface unchanged
        .

        If recording the audit event or `commit_table` then raises for any
        reason — a lost race (`ConflictError`), a denial on its own
        re-authorization (`PermissionDenied`), a snapshot-guard refusal
        (`ValidationError`), or a metadata I/O error — those already-listed
        files are deleted best-effort (never a prior snapshot's, since they
        were identified from this transaction's own new snapshot only), and
        only then is the session rolled back — cleanup never touches the
        session, so a lost DB connection must not be allowed to skip it.
        `commit_table`'s own `_find_table` autoflushes the pending audit
        insert before its CAS can fail, so without this rollback the row
        would survive in the open transaction and land falsely on whatever
        this session next commits. Rolling back can itself fail (the same
        lost connection); that failure is logged, by exception class alone,
        and never allowed to replace the original error. The original error
        is always what gets re-raised.
        """
        self._commit_sent = False
        self.check_can_append(p, ref)
        self._guard.check(p, ref.environment, WriteOperation.APPEND, table_target(ref))
        lineage = self.resolve_lineage_sources(
            p, ref.environment, sources, versions=source_versions
        )
        securable = Securable.table_scope(ref.environment, ref.namespace, ref.name)
        ns, row = self._find_table(ref)
        environment_id, table_id = ns.environment_id, row.id
        resolved = self._storage.for_environment(ref.environment)
        loaded = self._to_loaded_table(ref, row, resolved=resolved)
        pins: list[TableRequirement] = []
        if expected_snapshot_id is not None:
            held = loaded.metadata.current_snapshot_id
            if not only_compacted_since(
                loaded.metadata, expected_snapshot_value(expected_snapshot_id)
            ):
                raise ConflictError(target_changed_message(ref.dotted()))
            pins.append(AssertRefSnapshotId(ref="main", snapshot_id=held))
        data = strip_field_metadata(data)
        validate_arrow_schema(loaded.metadata.schema(), data)
        if data.num_rows == 0:
            return AppendResult(rows=0, files=0, snapshot_id=None)

        requirements, updates = build_transaction(
            loaded.metadata, loaded.metadata_location, resolved.file_io, data
        )
        add_snapshot = next(u for u in updates if isinstance(u, AddSnapshotUpdate))
        new_snapshot = add_snapshot.snapshot
        # Listed once, eagerly, before anything below is attempted -- deliberately outside
        # the try/except that follows. See the "Notes" section above: a failure reading these
        # back must abort directly rather than being caught and mistaken for the commit's own
        # failure. The staged transaction has already written real data and manifest files to
        # storage by this point -- they do exist, and would be orphaned
        # (never referenced by any committed snapshot, so never cleaned up) if this listing
        # step itself fails; there is simply nothing yet in `cleanup_paths` to delete them with.
        written_paths = new_data_file_paths(new_snapshot, resolved.file_io)
        cleanup_paths = [*written_paths, *new_manifest_paths(new_snapshot, resolved.file_io)]
        rows, files, snapshot_id = data.num_rows, len(written_paths), new_snapshot.snapshot_id

        try:
            AuditService(self._session).record(
                p.id,
                AuditEventType.TABLE_APPENDED,
                securable=securable,
                detail={"rows": rows, "files": files, "snapshot_id": snapshot_id},
            )
            self._add_lineage_edges(
                environment_id=environment_id,
                sources=lineage,
                target_id=table_id,
                target_name=ref.dotted(),
                target_snapshot_id=snapshot_id,
                query_run_id=None,
                connections=self._connection_sources(p, environment_id),
            )
            if files_read is not None:
                record_files_read(self._session, table_id, snapshot_id, files_read)
            self.commit_table(
                p,
                ref,
                requirements=[*pins, *requirements],
                updates=updates,
                own_data_files=True,
            )
        except Exception as exc:
            landed = self._settle_failed_write(
                exc,
                ref,
                table_id=table_id,
                snapshot_id=snapshot_id,
                new_table=False,
                commit_sent=self._commit_sent,
                clean_up=lambda: cleanup_written_paths(resolved, cleanup_paths),
            )
            if not landed:
                if isinstance(exc, ConflictError):
                    raise self._lost_commit(ref, table_id, loaded.metadata) from exc
                raise
        return AppendResult(rows=rows, files=files, snapshot_id=snapshot_id)

    def replace(
        self,
        p: PrincipalRef,
        ref: TableRef,
        data: pa.Table,
        *,
        evolve_schema: bool = False,
        sources: Sequence[str] = (),
        source_versions: SourceVersions | None = None,
        expected_snapshot_id: ExpectedSnapshot | None = None,
        files_read: FilesReadReport | None = None,
    ) -> WriteResult:
        """Replace every row of a managed table with Arrow data (`tables.replace`).

        The same governed path as a SQL `replace` (`write_batches`): one
        `OVERWRITE` snapshot, the same schema rules, the same audit event.
        `data`'s field metadata is stripped first, as `append` does, so a
        stale `PARQUET:field_id` can never redirect a column.

        Parameters
        ----------
        p
            The acting principal.
        ref
            The table.
        data
            The new rows.
        evolve_schema
            Let the table adopt `data`'s schema.
        sources
            Dotted names of the tables `data` came from; each must exist and
            be READ-able, checked before anything is written.
        source_versions
            The version of each source that is an artifact, by dotted name,
            when the caller read a specific one; see
            :meth:`resolve_lineage_sources`.
        expected_snapshot_id
            The target's current snapshot as the caller read it, or ``none``;
            the write commits only while that still holds, and ``none`` on a
            missing table creates it from `data`.
        files_read
            The files a run of a deployed asset read for these rows (#344), recorded with the
            commit's snapshot in its transaction. The table's earlier record is deleted in it,
            sent or not: none of the old files' rows remain.

        Returns
        -------
        WriteResult
            What was written.

        Raises
        ------
        PermissionDenied
            If `p` may not write the table or read a source, or lacks
            `CREATE_TABLE` where the upload would create the table.
        NotFoundError
            If the table or a source does not exist.
        SchemaMismatchError
            If `data` is incompatible and `evolve_schema` is off.
        ValidationError
            If the table is not a managed table.
        ConflictError
            If another writer committed first, or `expected_snapshot_id` no
            longer matches.
        """
        self.check_can_replace(p, ref, expected_snapshot_id=expected_snapshot_id)
        lineage = self.resolve_lineage_sources(
            p, ref.environment, sources, versions=source_versions
        )
        data = strip_field_metadata(data)
        return self.write_or_create(
            p,
            ref,
            mode=WriteMode.REPLACE,
            schema=data.schema,
            batches=data.to_batches(),
            evolve_schema=evolve_schema,
            sources=lineage,
            expected_snapshot_id=expected_snapshot_id,
            files_read=files_read,
        )

    def write_or_create(
        self,
        p: PrincipalRef,
        ref: TableRef,
        *,
        mode: WriteMode,
        schema: pa.Schema,
        batches: Iterable[pa.RecordBatch],
        evolve_schema: bool = False,
        sources: Sequence[LineageSource] = (),
        expected_snapshot_id: ExpectedSnapshot | None = None,
        max_rows: int | None = None,
        files_read: FilesReadReport | None = None,
    ) -> WriteResult:
        """Replace or append through `write_batches`, creating a missing table on ``none``.

        The write of `replace` and of a staged upload's commit
        (`lakana_core.catalog.table_uploads`): ``none`` on a missing table creates it from the
        batches; an expected snapshot id becomes the write's pin, so it commits only while the
        table is still at that snapshot; no precondition writes whatever the table holds. The
        caller has run its pre-check and resolved the sources.

        Parameters
        ----------
        p
            The acting principal.
        ref
            The table.
        mode
            `REPLACE` or `APPEND`, for a table that exists.
        schema
            The batches' Arrow schema, its metadata stripped.
        batches
            The rows. Consumed once.
        evolve_schema
            Let the table adopt `schema`.
        sources
            The tables the rows came from, one lineage edge each.
        expected_snapshot_id
            The table's snapshot as the caller read it, or ``none``.
        max_rows
            Most rows to accept, or `None`.
        files_read
            The files a run of a deployed asset read for these rows (#344).

        Returns
        -------
        WriteResult
            What was written.

        Raises
        ------
        ConflictError
            If the table was created, dropped or changed since the caller read it.
        PermissionDenied
            Without `WRITE_TABLE`, or what `write_batches` refuses.
        """
        self._authz.authorize(
            p, Action.WRITE_TABLE, Securable.table_scope(ref.environment, ref.namespace, ref.name)
        )
        row = self._existing_table(ref)
        if row is None and expected_snapshot_id == "none":
            try:
                return self.write_batches(
                    p,
                    ref,
                    mode=WriteMode.CREATE,
                    schema=schema,
                    batches=batches,
                    max_rows=max_rows,
                    sources=sources,
                    files_read=files_read,
                )
            except AlreadyExistsError as exc:
                raise ConflictError(target_changed_message(ref.dotted())) from exc
        pin = None
        if expected_snapshot_id is not None:
            if row is None:
                raise ConflictError(target_changed_message(ref.dotted()))
            pin = SnapshotPin(row.id, expected_snapshot_value(expected_snapshot_id))
        return self.write_batches(
            p,
            ref,
            mode=mode,
            schema=schema,
            batches=batches,
            evolve_schema=evolve_schema,
            max_rows=max_rows,
            sources=sources,
            pin=pin,
            files_read=files_read,
        )

    @_arrow_memory_returned()
    @_naming_a_damaged_table
    @_again_after_a_compaction
    def merge(
        self,
        p: PrincipalRef,
        ref: TableRef,
        data: pa.Table,
        *,
        key: Sequence[str],
        sources: Sequence[str] = (),
        source_versions: SourceVersions | None = None,
        expected_snapshot_id: ExpectedSnapshot | None = None,
        pin: SnapshotPin | None = None,
        query_run_id: uuid.UUID | None = None,
        watermark: str | None = None,
        advice: MergeAdvice = SDK_ADVICE,
        files_read: FilesReadReport | None = None,
        max_matching_bytes: int = DEFAULT_MAX_HISTORY_OPEN_BYTES,
    ) -> MergeResult:
        """Update the rows whose key matches, insert the rest, in one commit (`tables.merge`).

        The batch is checked first (`check_merge_batch`: the key columns exist, no key is null
        or repeats; counts, never values), then against the table's schema as an append is.
        `stage_upsert` reads the rows of the table that the batch's keys match, refuses a key
        that matches more than one of them, and stages one snapshot; it is committed through
        `commit_table` with the `TABLE_WRITE` event (`mode: merge`, both counts, the key) and
        one lineage edge per source in the same transaction. A reader sees the table before or
        after, never a half. Nothing is deleted. A failure deletes every file the merge wrote,
        as for `append`.

        A missing table with `expected_snapshot_id="none"` is created from the batch (the same
        batch checks first) by the create path of `replace`, whose audit event is the create's.

        Parameters
        ----------
        p
            The acting principal.
        ref
            The table.
        data
            The rows.
        key
            The columns that identify a row.
        sources
            Dotted names of the tables `data` came from; each must exist and be READ-able,
            checked before anything is written.
        source_versions
            The version of each source that is an artifact, by dotted name, when the caller
            read a specific one; see :meth:`resolve_lineage_sources`.
        expected_snapshot_id
            The table's current snapshot as the caller read it, or ``none``; the merge commits
            only while that still holds, and ``none`` on a missing table creates it.
        pin
            The table and snapshot a worker's merge run computed its rows from (a SQL asset's
            watermark, or a SELECT of its own target), as for `write_batches`: the merge
            commits only while the table is still that table at that snapshot. `None` for a
            merge whose rows do not depend on the table; ignored where the merge creates it.
        query_run_id
            The run merging, for the audit event and the lineage edges.
        watermark
            The encoded watermark the run filtered on, for the audit event.
        advice
            How a refusal of the rows tells the caller to fix them: `SDK_ADVICE` for a caller
            that sends batches, `SQL_ADVICE` for a SQL asset's run.
        files_read
            The files a run of a deployed asset read for these rows (#344), recorded with the
            commit's snapshot in its transaction; nothing when no snapshot is committed.
        max_matching_bytes
            Most bytes of Arrow data to read the table's matching rows into
            (`RunConfig.max_history_open_bytes`), counted batch by batch while they are read;
            past it the read stops and nothing is written.

        Returns
        -------
        MergeResult
            The new snapshot and the counts. `snapshot_id` is `None`, and nothing is committed
            or audited, when `data` has no rows or changes nothing.

        Raises
        ------
        UnsupportedTableError
            If a manifest does not have the length its manifest list states (`MANIFEST_LENGTH`).
        PermissionDenied
            If `p` may not write or read the table or read a source, or lacks `CREATE_TABLE`
            where the merge would create the table.
        NotFoundError
            If the table or a source does not exist.
        ValidationError
            For a key the batch or the table cannot merge on, a null or repeated key in the batch,
            a key of several columns with more than `COMPOSITE_KEY_MAX_ROWS` rows, a key of the
            batch matching two rows of the table, matching rows of more than `max_matching_bytes`,
            data that does not fit the table, a table that is not managed, or a row filter or
            column mask on it that applies to `p` (see `check_can_merge`).
        ConflictError
            If another writer committed first, or `expected_snapshot_id` or `pin` no longer
            matches.
        """
        self._commit_sent = False
        self.check_can_merge(p, ref, expected_snapshot_id=expected_snapshot_id)
        self._guard.check(p, ref.environment, WriteOperation.MERGE, table_target(ref))
        lineage = self.resolve_lineage_sources(
            p, ref.environment, sources, versions=source_versions
        )
        data = strip_field_metadata(data)
        key = list(key)
        if self._existing_table(ref) is None and expected_snapshot_id == "none":
            check_merge_batch(
                data,
                key,
                table_columns=data.column_names,
                table_name=ref.dotted(),
                advice=advice,
            )
            try:
                created = self.write_batches(
                    p,
                    ref,
                    mode=WriteMode.CREATE,
                    schema=data.schema,
                    batches=data.to_batches(),
                    sources=lineage,
                    query_run_id=query_run_id,
                    files_read=files_read,
                )
            except AlreadyExistsError as exc:
                raise ConflictError(target_changed_message(ref.dotted())) from exc
            return MergeResult(
                snapshot_id=created.snapshot_id,
                rows_inserted=created.rows,
                rows_updated=0,
                created=True,
                table_id=created.table_id,
            )

        ns, row = self._find_table(ref)
        resolved = self._storage.for_environment(ref.environment)
        loaded = self._to_loaded_table(ref, row, resolved=resolved)
        current = loaded.metadata
        pins = self._write_pins(ref, row.id, current, expected_snapshot_id, pin)
        schema = current.schema()
        check_merge_batch(
            data,
            key,
            table_columns=[column.name for column in schema.fields],
            table_name=ref.dotted(),
            advice=advice,
        )
        validate_arrow_schema(schema, data)
        nothing = MergeResult(snapshot_id=None, rows_inserted=0, rows_updated=0, table_id=row.id)
        if data.num_rows == 0:
            return nothing
        staged = stage_upsert(
            current,
            loaded.metadata_location,
            resolved.file_io,
            data,
            key,
            table_name=ref.dotted(),
            max_matching_bytes=max_matching_bytes,
            holder=advice.holder,
        )
        counts = staged.counts
        snapshot_id = self._commit_one_snapshot(
            p,
            ref,
            mode=WriteMode.MERGE,
            table_id=row.id,
            environment_id=ns.environment_id,
            current=current,
            unpublished=row.unpublished_run_id is not None,
            resolved=resolved,
            requirements=[*pins, *staged.requirements],
            updates=staged.updates,
            discarded=staged.discarded,
            rows=counts.rows_inserted + counts.rows_updated,
            lineage=lineage,
            query_run_id=query_run_id,
            watermark=watermark,
            detail={
                "rows_inserted": counts.rows_inserted,
                "rows_updated": counts.rows_updated,
                "key": key,
            },
            files_read=files_read,
        )
        if snapshot_id is None:
            return nothing
        return MergeResult(
            snapshot_id=snapshot_id,
            rows_inserted=counts.rows_inserted,
            rows_updated=counts.rows_updated,
            table_id=row.id,
        )

    @_arrow_memory_returned()
    @_naming_a_damaged_table
    @_again_after_a_compaction
    def history(
        self,
        p: PrincipalRef,
        ref: TableRef,
        data: pa.Table,
        *,
        key: Sequence[str],
        valid_from: str | None = None,
        close_missing: bool = False,
        sources: Sequence[str] = (),
        source_versions: SourceVersions | None = None,
        expected_snapshot_id: ExpectedSnapshot | None = None,
        pin: SnapshotPin | None = None,
        query_run_id: uuid.UUID | None = None,
        max_rows: int | None = None,
        max_open_versions: int = DEFAULT_MAX_HISTORY_OPEN_VERSIONS,
        max_open_bytes: int = DEFAULT_MAX_HISTORY_OPEN_BYTES,
        advice: MergeAdvice = SDK_ADVICE,
    ) -> HistoryResult:
        """Keep the versions of a dimension's rows: open, close and leave alone, in one commit.

        The batch is the current state of every row. It is checked first
        (`check_history_batch`: the added names, the `valid_from` column, the key; counts, never
        values). A missing table with `expected_snapshot_id="none"` is created with every row
        as an open version and the property `lakana.history-key` (the audit event is the
        create's). Otherwise the table must be a history table of this key, the batch must have
        its columns, and `plan_history` diffs it against the open versions; the closed and
        opened rows are staged as one snapshot (`stage_history`) and committed through
        `commit_table` with the `TABLE_WRITE` event (`mode: history`) and one lineage edge per
        source in the same transaction. Nothing is deleted. The run clock is the start of the
        run `p`'s run context belongs to (`run_clock`); no caller sends one.

        Parameters
        ----------
        p
            The acting principal.
        ref
            The table.
        data
            The rows: the current state of every row, with the `valid_from` column if named.
        key
            The natural key's columns.
        valid_from
            The column each version's start is read from; `None` for the run clock.
        close_missing
            Close the open version of each key `data` lacks, at the run clock.
        sources
            Dotted names of the tables `data` came from; each must exist and be READ-able.
        source_versions
            The version of each source that is an artifact, by dotted name.
        expected_snapshot_id
            The table's current snapshot as the caller read it, or ``none``, which also creates
            a missing table.
        pin
            The table and snapshot a worker's run computed its rows from, or `None`.
        query_run_id
            The run writing, for the audit event and the lineage edges.
        max_rows
            Most rows of the batch and most open versions (`QueryLimitsConfig.max_write_rows`),
            or `None`.
        max_open_versions
            Most open versions the table may have (`RunConfig.max_history_open_versions`):
            the open versions counted from the manifests and the result's rows before any
            version is read, and the open versions the planned write would leave before it is
            staged.
        max_open_bytes
            Most bytes of Arrow data the open versions may be read into
            (`RunConfig.max_history_open_bytes`), counted batch by batch while they are read;
            also a backstop for the latest ends of returning keys (`read_last_ends`).
        advice
            How a repeated key is explained (`SDK_ADVICE` or `SQL_ADVICE`), and which process
            the open-versions and byte refusals name as the one that holds the versions.

        Returns
        -------
        HistoryResult
            The snapshot and the counts. `snapshot_id` is `None`, and nothing is committed or
            audited, when nothing changed.

        Raises
        ------
        PermissionDenied
            If `p` may not write or read the table or read a source, or lacks `CREATE_TABLE`
            where the write would create the table.
        NotFoundError
            If the table or a source does not exist.
        ValidationError
            For a batch `check_history_batch` refuses, more rows, open versions or closed
            versions of returning keys than `max_rows`, a table that is not a history table of
            this key, a batch without the table's columns, a refusal of `plan_history`, a change
            by a run whose own write is the table's current snapshot (`written_by_run`), a table
            that is not managed, a row filter or column mask that applies to `p`, more open
            versions or result rows than `max_open_versions` (before any version is read), open
            versions past `max_open_bytes` (while they are read, before anything is staged), more
            open versions after the planned write (before anything is staged), or first versions
            to replace or close after a run that started later wrote the table
            (`check_first_versions_order`).
        UnsupportedTableError
            For a table with row-level delete files (`count_open_versions`), or if a manifest
            does not have the length its manifest list states (`MANIFEST_LENGTH`).
        ConflictError
            If another writer committed first, or `expected_snapshot_id` or `pin` no longer
            matches.
        """
        self._commit_sent = False
        self.check_can_history(p, ref, expected_snapshot_id=expected_snapshot_id)
        self._guard.check(p, ref.environment, WriteOperation.HISTORY, table_target(ref))
        lineage = self.resolve_lineage_sources(
            p, ref.environment, sources, versions=source_versions
        )
        data = strip_field_metadata(data)
        key = list(key)
        if max_rows is not None and data.num_rows > max_rows:
            raise ValidationError(max_rows_message(max_rows))
        check_history_batch(
            data,
            key,
            table=ref.dotted(),
            valid_from=valid_from,
            close_missing=close_missing,
            advice=advice,
        )
        clock = run_clock(self._session, p.run_context)
        starts = version_starts(data, valid_from, clock)
        rows = data.drop_columns([valid_from]) if valid_from is not None else data
        del data  # `rows` is the batch from here on; a cast copy must not sit next to it
        if self._existing_table(ref) is None and expected_snapshot_id == "none":
            if rows.num_rows > max_open_versions:
                raise ValidationError(
                    too_many_open_versions_message(
                        ref.dotted(),
                        rows.num_rows,
                        max_open_versions,
                        state="create",
                        holder=advice.holder,
                    )
                )
            check_starts(starts, clock, valid_from)
            earliest = pa.repeat(pa.scalar(EARLIEST_START, UTC_MICROS), rows.num_rows)
            first = first_versions(rows, key=key, table=ref.dotted(), starts=earliest)
            try:
                created = self._write_new_table(
                    p,
                    ref,
                    schema=first.schema,
                    batches=first.to_batches(),
                    max_rows=max_rows,
                    sources=lineage,
                    query_run_id=query_run_id,
                    properties={HISTORY_KEY_PROPERTY: json.dumps(key)},
                )
            except AlreadyExistsError as exc:
                raise ConflictError(target_changed_message(ref.dotted())) from exc
            return HistoryResult(
                snapshot_id=created.snapshot_id,
                versions_opened=created.rows,
                versions_closed=0,
                closed_missing=0,
                created=True,
                table_id=created.table_id,
            )

        ns, row = self._find_table(ref)
        resolved = self._storage.for_environment(ref.environment)
        loaded = self._to_loaded_table(ref, row, resolved=resolved)
        current = loaded.metadata
        schema = current.schema()
        check_history_table(
            schema,
            current.properties,
            key=key,
            table=ref.dotted(),
            environment=ref.environment,
        )
        rows = conform_batch(schema, rows, table=ref.dotted())
        new_schema = added_schema(current, rows)
        schema_updates: list[TableUpdate] = (
            []
            if new_schema is None
            else [AddSchemaUpdate(schema_=new_schema), SetCurrentSchemaUpdate(schema_id=-1)]
        )
        base = apply_updates(current, schema_updates)
        columns_added = tuple(
            name for name in base.schema().column_names if name not in schema.column_names
        )
        pins = self._write_pins(ref, row.id, current, expected_snapshot_id, pin)
        file_io = resolved.file_io
        open_count = count_open_versions(
            current, file_io, table=ref.dotted(), environment=ref.environment
        )
        if open_count > max_open_versions:
            raise ValidationError(
                too_many_open_versions_message(
                    ref.dotted(),
                    open_count,
                    max_open_versions,
                    state="open",
                    holder=advice.holder,
                )
            )
        if rows.num_rows > max_open_versions:
            raise ValidationError(
                too_many_open_versions_message(
                    ref.dotted(),
                    rows.num_rows,
                    max_open_versions,
                    state="result",
                    holder=advice.holder,
                )
            )
        all_waiting = self._waiting_keys(row.id)
        field_ids = {field.field_id for field in base.schema().fields}
        stored_waiting = {fid: keys for fid, keys in all_waiting.items() if fid in field_ids}
        waiting_bytes = sum(len(packed) for packed in stored_waiting.values())
        if waiting_bytes > max_open_bytes:
            raise ValidationError(
                too_many_waiting_bytes_message(
                    ref.dotted(), waiting_bytes, max_open_bytes, holder=advice.holder
                )
            )
        open_versions = read_open_versions(
            base,
            file_io,
            max_rows=max_rows,
            max_bytes=max_open_bytes - waiting_bytes,
            table=ref.dotted(),
            holder=advice.holder,
        )
        waiting = waiting_cells(open_versions, base.schema(), stored_waiting, table=ref.dotted())
        for name in columns_added:
            waiting[name] = pa.repeat(pa.scalar(True), open_versions.num_rows)
        plan = plan_history(
            rows,
            open_versions,
            key=key,
            table=ref.dotted(),
            schema=base.schema().as_arrow(),
            starts=starts,
            clock=clock,
            valid_from=valid_from,
            close_missing=close_missing,
            last_ends=lambda wanted, after: read_last_ends(
                current,
                file_io,
                wanted,
                after,
                key=key,
                table=ref.dotted(),
                max_rows=max_rows,
                max_bytes=max_open_bytes,
                holder=advice.holder,
            ),
            environment=ref.environment,
            waiting=waiting,
        )
        store_waiting: Callable[[bool], None] | None = None
        if all_waiting or columns_added:  # an ordinary run lists no open key
            lacked = keys_lacked(rows, open_versions, plan, key=key, table=ref.dotted())
            store_waiting = self._waiting_keys_writer(
                row.id,
                base.schema(),
                all_waiting,
                {name: lacked for name in columns_added},
                lacked,
                open_versions.column(surrogate_column(ref.dotted())).to_pylist(),
            )
        if not plan.changed and not schema_updates:
            if store_waiting is not None:
                # Its own keys come off a row read again under lock whatever happened since; a
                # row of a field id it does not know is left alone unless the table is as it
                # read it, since a re-add after a set-back may reuse that id.
                store_waiting(self._still_current(row.id, loaded.metadata_location))
            self._session.commit()
            return HistoryResult(None, 0, 0, 0, table_id=row.id)
        schema_diff = SchemaDiff(
            added=tuple(
                ColumnType(name, str(base.schema().find_field(name).field_type))
                for name in columns_added
            )
        )
        if not plan.changed:
            self._commit_added_columns(
                p,
                ref,
                table_id=row.id,
                environment_id=ns.environment_id,
                current=current,
                requirements=pins,
                updates=schema_updates,
                schema_diff=schema_diff,
                query_run_id=query_run_id,
                after_swap=None if store_waiting is None else partial(store_waiting, True),
            )
            return HistoryResult(
                None, 0, 0, 0, table_id=row.id, columns_added=columns_added, schema_diff=schema_diff
            )
        if written_by_run(current, p.run_context):
            raise ValidationError(RUN_WROTE_MESSAGE.format(table=ref.dotted()))
        remaining = open_count + plan.versions_opened - plan.versions_closed
        if remaining > max_open_versions:
            raise ValidationError(
                too_many_open_versions_message(
                    ref.dotted(),
                    remaining,
                    max_open_versions,
                    state="after",
                    holder=advice.holder,
                )
            )
        check_first_versions_order(
            plan,
            clock,
            lambda: newest_run_start(self._session, current),
            table=ref.dotted(),
        )
        staged = stage_history(
            base,
            loaded.metadata_location,
            file_io,
            plan,
            table=ref.dotted(),
            environment=ref.environment,
        )
        snapshot_id = self._commit_one_snapshot(
            p,
            ref,
            mode=WriteMode.HISTORY,
            table_id=row.id,
            environment_id=ns.environment_id,
            current=current,
            unpublished=row.unpublished_run_id is not None,
            resolved=resolved,
            requirements=[*pins, *staged.requirements],
            updates=[*schema_updates, *staged.updates],
            discarded=staged.discarded,
            rows=plan.versions_opened + plan.versions_closed + plan.versions_filled,
            lineage=lineage,
            query_run_id=query_run_id,
            watermark=None,
            detail={
                "versions_opened": plan.versions_opened,
                "versions_closed": plan.versions_closed,
                "versions_filled": plan.versions_filled,
                "columns_added": list(columns_added),
                "closed_missing": plan.closed_missing,
                "key": key,
                "valid_from": valid_from or "run",
                "run_started_at": clock.isoformat(),
            },
            schema_diff=schema_diff,
            after_swap=None if store_waiting is None else partial(store_waiting, True),
        )
        return HistoryResult(
            snapshot_id=snapshot_id,
            versions_opened=plan.versions_opened,
            versions_closed=plan.versions_closed,
            closed_missing=plan.closed_missing,
            table_id=row.id,
            versions_filled=plan.versions_filled,
            columns_added=columns_added,
            schema_diff=schema_diff,
        )

    def _waiting_keys(self, table_id: uuid.UUID) -> dict[int, bytes]:
        """Read the open versions of a history table that wait for a first value (#426).

        Parameters
        ----------
        table_id
            The table.

        Returns
        -------
        dict
            The packed surrogate keys of the waiting versions (`pack_waiting_keys`), by the added
            column's field id.
        """
        stored = self._session.scalars(
            select(HistoryWaitingFill).where(HistoryWaitingFill.table_id == table_id)
        )
        return {row.field_id: row.surrogate_keys for row in stored}

    def _waiting_keys_writer(
        self,
        table_id: uuid.UUID,
        schema: Schema,
        stored: Mapping[int, bytes],
        added: Mapping[str, Sequence[str]],
        lacked: Sequence[str],
        seen: Sequence[str],
    ) -> Callable[[bool], None] | None:
        """Build the step that brings the record of waiting versions up to date after a write.

        A version waits only while every run since its column was added lacked its key: each run
        takes off the keys it gave (with a value or with NULL) and the versions it closed, so a
        later value for such a key is a change. A row left empty, or one whose field id the schema
        no longer has (a set-back add), is deleted.

        The step reads each row again under a row lock and takes this run's keys off what is
        stored then, so a run that wrote the record since this one read it keeps its own change.
        It runs as `commit_table`'s `after_swap`, after the pointer swap and in its transaction:
        a write that loses the race to another one never reaches it, and a write refused before
        the swap changes nothing. A run that commits nothing runs it on its own, after locking
        the table's row (`_still_current`): its own keys come off whatever happened since, and a
        row whose field id its schema lacks is deleted only while the table is as it read it, as
        a re-add after a set-back may have reused that id.

        Parameters
        ----------
        table_id
            The table.
        schema
            The schema the write gives the table.
        stored
            The record as the run read it, by field id (`_waiting_keys`): only which rows to look
            at again.
        added
            By column the write adds, the keys it leaves waiting (`keys_lacked`).
        lacked
            The surrogate keys of the open versions that stay open and whose key the batch lacks.
        seen
            The surrogate keys of every open version the run read.

        Returns
        -------
        Callable or None
            The step, called with whether rows of unknown field ids may be deleted; `None` when
            the record stays as it is.
        """
        ids = {field.field_id for field in schema.fields}
        still = set(lacked)
        taken = {key for key in seen if key not in still}
        new_rows = {schema.find_field(name).field_id: list(keys) for name, keys in added.items()}
        touched = set(new_rows) | {
            field_id
            for field_id, packed in stored.items()
            if field_id not in ids or any(k in taken for k in unpack_waiting_keys(packed))
        }
        if not touched:
            return None

        def store(delete_unknown: bool) -> None:
            for field_id in touched:
                if field_id not in ids and not delete_unknown:
                    continue
                found = self._session.scalars(
                    select(HistoryWaitingFill)
                    .where(
                        HistoryWaitingFill.table_id == table_id,
                        HistoryWaitingFill.field_id == field_id,
                    )
                    .with_for_update()
                    .execution_options(populate_existing=True)
                ).one_or_none()
                if field_id in new_rows:
                    keys: list[str] = new_rows[field_id]
                elif found is None or field_id not in ids:
                    keys = []
                else:
                    keys = [k for k in unpack_waiting_keys(found.surrogate_keys) if k not in taken]
                if not keys:
                    if found is not None:
                        self._session.delete(found)
                elif found is None:
                    self._session.add(
                        HistoryWaitingFill(
                            table_id=table_id,
                            field_id=field_id,
                            surrogate_keys=pack_waiting_keys(keys),
                        )
                    )
                else:
                    found.surrogate_keys = pack_waiting_keys(keys)
            self._session.flush()

        return store

    def _still_current(self, table_id: uuid.UUID, metadata_location: str) -> bool:
        """Lock a table's row and say whether it still points at the metadata a run read.

        A committing write holds this lock from its pointer swap to its commit, so a run that
        commits nothing and writes the record of waiting versions waits for it. Finding the table
        changed, that run still takes its own keys off the rows it reads again, and only leaves
        the rows of field ids its schema lacks to the next run (a re-add after a set-back may
        have reused such an id).

        Parameters
        ----------
        table_id
            The table.
        metadata_location
            The metadata file the run read.

        Returns
        -------
        bool
            Whether the row still names it.
        """
        current = self._session.scalar(
            select(Table.metadata_location)
            .where(Table.id == table_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return current == metadata_location

    def _commit_added_columns(
        self,
        p: PrincipalRef,
        ref: TableRef,
        *,
        table_id: uuid.UUID,
        environment_id: uuid.UUID,
        current: TableMetadata,
        requirements: Sequence[TableRequirement],
        updates: Sequence[TableUpdate],
        schema_diff: SchemaDiff,
        query_run_id: uuid.UUID | None,
        after_swap: Callable[[], None] | None,
    ) -> None:
        """Commit a history write that adds columns and changes no version, with its event.

        Parameters
        ----------
        p
            The acting principal.
        ref
            The table.
        table_id
            Its id.
        environment_id
            Its environment's id.
        current
            The metadata the write read.
        requirements
            The write's pins.
        updates
            The schema updates.
        schema_diff
            The columns added, for the `TABLE_WRITE` event.
        query_run_id
            The run writing, if any.
        after_swap
            Records the versions left waiting (`_waiting_keys_writer`).

        Raises
        ------
        ConflictError
            If another writer committed first, or a pin no longer holds.
        """
        self._record_write(
            p,
            Securable.table_scope(ref.environment, ref.namespace, ref.name),
            ref,
            WriteMode.HISTORY,
            WriteResult(
                table_id=table_id, rows=0, files=0, snapshot_id=None, schema_diff=schema_diff
            ),
            query_run_id,
            None,
            (),
            environment_id,
            snapshot_before=current.current_snapshot_id,
            publishes=False,
            detail={
                "versions_opened": 0,
                "versions_closed": 0,
                "versions_filled": 0,
                "columns_added": [column.name for column in schema_diff.added],
                "closed_missing": 0,
            },
        )
        try:
            self.commit_table(
                p, ref, requirements=requirements, updates=updates, after_swap=after_swap
            )
        except ConflictError as exc:
            raise self._lost_commit(ref, table_id, current) from exc

    def _write_pins(
        self,
        ref: TableRef,
        table_id: uuid.UUID,
        current: TableMetadata,
        expected_snapshot_id: ExpectedSnapshot | None,
        pin: SnapshotPin | None,
    ) -> list[TableRequirement]:
        """Build the requirements of a write that commits against the table it read.

        Parameters
        ----------
        ref
            The table, for the message.
        table_id
            Its id.
        current
            Its current metadata.
        expected_snapshot_id
            The caller's precondition, if any.
        pin
            The table and snapshot the rows were computed from, if any.

        Returns
        -------
        list of TableRequirement
            The table's identity and schema, and each precondition as a snapshot requirement.

        Raises
        ------
        ConflictError
            If `expected_snapshot_id` or `pin` no longer matches.
        """
        pins: list[TableRequirement] = [
            AssertTableUUID(uuid=table_id),
            AssertCurrentSchemaId(current_schema_id=current.current_schema_id),
        ]
        # The snapshot the write is staged on: the one the caller names, or compactions of it.
        held = AssertRefSnapshotId(ref="main", snapshot_id=current.current_snapshot_id)
        if expected_snapshot_id is not None:
            if not only_compacted_since(current, expected_snapshot_value(expected_snapshot_id)):
                raise ConflictError(target_changed_message(ref.dotted()))
            pins.append(held)
        if pin is not None:
            if pin.table_id != table_id or not only_compacted_since(current, pin.snapshot_id):
                raise ConflictError(target_changed_message(ref.dotted()))
            pins.append(held)
        return pins

    def _commit_one_snapshot(
        self,
        p: PrincipalRef,
        ref: TableRef,
        *,
        mode: WriteMode,
        table_id: uuid.UUID,
        environment_id: uuid.UUID,
        current: TableMetadata,
        unpublished: bool,
        resolved: ResolvedStorage,
        requirements: Sequence[TableRequirement],
        updates: Sequence[TableUpdate],
        discarded: Sequence[str],
        rows: int,
        lineage: Sequence[LineageSource],
        query_run_id: uuid.UUID | None,
        watermark: str | None,
        detail: Mapping[str, object],
        files_read: FilesReadReport | None = None,
        schema_diff: SchemaDiff | None = None,
        after_swap: Callable[[], None] | None = None,
    ) -> int | None:
        """Commit a staged single-snapshot write (a merge or a history write) with its evidence.

        The `TABLE_WRITE` event, the lineage edges and the guard's numbers are added in the
        transaction of `commit_table`, which stamps the snapshot with the writing task attempt.
        A failure known not to have landed deletes every file the write staged and raises a lost
        race as `target_changed_message`; the files of folded snapshots are deleted either way.

        Parameters
        ----------
        p
            The acting principal.
        ref
            The table.
        mode
            `WriteMode.MERGE` or `WriteMode.HISTORY`, for the event.
        table_id
            The table's id.
        environment_id
            Its environment's id.
        current
            The metadata the write was staged on.
        unpublished
            Whether the table is not published yet.
        resolved
            The environment's storage.
        requirements
            The pins and the staging's own requirements.
        updates
            The staged updates.
        discarded
            Files of folded snapshots.
        rows
            The rows the event reports.
        lineage
            The sources, one edge each.
        query_run_id
            The run writing, if any.
        watermark
            The encoded watermark, if any.
        detail
            The event's own fields.
        files_read
            The files the write's run read, recorded with its snapshot (`_record_write`).
        schema_diff
            The columns a history write adds, for the event; `None` for none.
        after_swap
            Passed to `commit_table`: a history write's record of the versions it leaves waiting.

        Returns
        -------
        int or None
            The committed snapshot's id; `None` when `updates` adds no snapshot (nothing
            committed or audited).

        Raises
        ------
        ConflictError
            If another writer committed first, or a pin no longer holds.
        """
        added = [u.snapshot for u in updates if isinstance(u, AddSnapshotUpdate)]
        if not added:
            return None
        snapshot = added[0]
        # Listed before the try, as in `append`: a failure reading them back aborts directly.
        written_paths = new_data_file_paths(snapshot, resolved.file_io)
        cleanup_paths = [
            *written_paths,
            *new_manifest_paths(snapshot, resolved.file_io),
            *discarded,
        ]
        securable = Securable.table_scope(ref.environment, ref.namespace, ref.name)
        try:
            self._record_write(
                p,
                securable,
                ref,
                mode,
                WriteResult(
                    table_id=table_id,
                    rows=rows,
                    files=len(written_paths),
                    snapshot_id=snapshot.snapshot_id,
                    schema_diff=schema_diff or SchemaDiff(),
                ),
                query_run_id,
                watermark,
                lineage,
                environment_id,
                snapshot_before=current.current_snapshot_id,
                publishes=unpublished,
                detail=detail,
                files_read=files_read,
            )
            self.commit_table(
                p,
                ref,
                requirements=requirements,
                updates=updates,
                own_data_files=True,
                after_swap=after_swap,
            )
        except Exception as exc:
            landed = self._settle_failed_write(
                exc,
                ref,
                table_id=table_id,
                snapshot_id=snapshot.snapshot_id,
                new_table=False,
                commit_sent=self._commit_sent,
                clean_up=lambda: cleanup_written_paths(resolved, cleanup_paths),
            )
            if not landed:
                if isinstance(exc, ConflictError):
                    raise self._lost_commit(ref, table_id, current) from exc
                raise
        cleanup_written_paths(resolved, discarded)
        return snapshot.snapshot_id

    def resolve_lineage_sources(
        self,
        p: PrincipalRef,
        environment: str,
        dotted_names: Sequence[str],
        *,
        versions: SourceVersions | None = None,
        snapshots: Mapping[str, int | None] | None = None,
    ) -> list[LineageSource]:
        """Resolve the tables a write read from into lineage sources.

        Every name must exist and be READ-able by `p`; a view or an
        external table resolves with no snapshot id. An artifact is accepted
        on purpose: a Python asset's table write records it as a source
        , and its `snapshot_id` is a version number: the
        one in `versions` when given, else the current version, else `None`
        when it has no live version. `create_or_replace_view` is what refuses
        an artifact as a view's reference.

        A version is looked up only after `READ_TABLE` on its artifact has
        passed, so a caller who may not read an artifact learns nothing
        about its versions. A version that was deleted since the caller read
        it (pruned by a producer, or removed by hand) is still a valid source:
        the lineage names what was read, and the number is already known to a
        caller who read it. Only a number that never had a row is refused.

        Parameters
        ----------
        p
            The acting principal.
        environment
            The environment the names are in.
        dotted_names
            Dotted table or view names, possibly repeated.
        versions
            The version of each artifact among `dotted_names` that the caller
            read, by dotted name (see `parse_source_versions`); an artifact read at several
            versions gets one source per version.
        snapshots
            The snapshot each Iceberg table among `dotted_names` was read at, by dotted name, as
            the server recorded it for the reads of a task attempt (never a request's value): a
            table named here gets this snapshot instead of its current one. A name that is not
            an Iceberg table among `dotted_names` is ignored.

        Returns
        -------
        list of LineageSource
            One per distinct table (per version, for an artifact `versions` gives several of),
            in first-seen order.

        Raises
        ------
        NotFoundError
            If a name does not exist.
        PermissionDenied
            If `p` may not read one of them.
        ValidationError
            If there are more than `MAX_SOURCE_VERSIONS` names or one is longer than any
            table's name can be (`check_sources`); if a name is not a dotted
            ``namespace.table``; if `versions` names something that is not an artifact among
            `dotted_names`; or if it names a version the artifact never had.
        """
        check_sources(dotted_names)
        refs = [TableRef.from_dotted(environment, dotted) for dotted in dotted_names]
        wanted = versions or {}
        stray = sorted(set(wanted) - {ref.dotted() for ref in refs})
        if stray:
            raise ValidationError(_not_an_artifact_source(stray[0]))
        sources: dict[tuple[uuid.UUID, int | None], LineageSource] = {}
        for ref in refs:
            self._authz.authorize(
                p,
                Action.READ_TABLE,
                Securable.table_scope(ref.environment, ref.namespace, ref.name),
            )
            _, row = self._find_table(ref)
            snapshot_id = None
            numbers = source_version_numbers(wanted[ref.dotted()]) if ref.dotted() in wanted else ()
            if row.table_type is TableType.ARTIFACT and len(numbers) > 1:
                # A write computed from several versions of one artifact names each.
                for number in numbers:
                    if version_row(self._session, row.id, number) is None:
                        raise ValidationError(f"{ref.dotted()} has no version {number}.")
                    sources.setdefault(
                        (row.id, number),
                        LineageSource(table_id=row.id, name=ref.dotted(), snapshot_id=number),
                    )
                continue
            version = numbers[0] if numbers else None
            if row.table_type is TableType.ARTIFACT:
                if version is None:
                    snapshot_id = current_version(self._session, row.id)
                else:
                    found = version_row(self._session, row.id, version)
                    if found is None:
                        raise ValidationError(f"{ref.dotted()} has no version {version}.")
                    snapshot_id = version
            elif version is not None:
                raise ValidationError(_not_an_artifact_source(ref.dotted()))
            elif row.table_type is TableType.ICEBERG and ref.dotted() in (snapshots or {}):
                snapshot_id = (snapshots or {})[ref.dotted()]
            elif row.table_type is TableType.ICEBERG and row.metadata_location is not None:
                file_io = self._storage.for_environment(environment).file_io
                snapshot_id = read_metadata(file_io, row.metadata_location).current_snapshot_id
            sources.setdefault(
                (row.id, None),
                LineageSource(table_id=row.id, name=ref.dotted(), snapshot_id=snapshot_id),
            )
        return list(sources.values())

    @_naming_a_damaged_table
    def write_batches(
        self,
        p: PrincipalRef,
        ref: TableRef,
        *,
        mode: WriteMode,
        schema: pa.Schema,
        batches: Iterable[pa.RecordBatch],
        evolve_schema: bool = False,
        max_rows: int | None = None,
        sources: Sequence[LineageSource] = (),
        query_run_id: uuid.UUID | None = None,
        watermark: str | None = None,
        pin: SnapshotPin | None = None,
        files_read: FilesReadReport | None = None,
        guard_as: WriteOperation | None = None,
        properties: Mapping[str, str] | None = None,
    ) -> WriteResult:
        """Write a stream of record batches into a managed table, committing once.

        The schema is planned before a single batch is
        read, so an incompatible result writes nothing. Files are written
        under the table's own location; the one snapshot — a fast append,
        or for `replace` one `OVERWRITE` deleting every live file
        — is committed through `commit_table`, so the snapshot guards
        apply. The `TABLE_WRITE` audit row and one lineage edge per source
        are added to the session first and commit with it, or not at all.
        Any failure deletes every file this write wrote and rolls back.

        The write also tells the guard what it is about to commit: the table's
        current snapshot when the write was staged (`snapshot_before`, `None` for a new table)
        and whether the write `publishes` the table (it creates it, or finds it not
        published). A worker's write run records both in the commit's transaction, and
        stamps the task run *written* when its asset has checks, which is what `roll_back`
        later works from.

        Parameters
        ----------
        p
            The acting principal.
        ref
            The target.
        mode
            `CREATE`, `REPLACE` or `APPEND`.
        schema
            The batches' Arrow schema.
        batches
            The rows. Consumed once.
        evolve_schema
            Let the target adopt the result's schema (`replace`/`append`).
        max_rows
            Most rows to accept (`QueryLimitsConfig.max_write_rows`), or
            `None`.
        sources
            The tables the rows came from, one edge each.
        query_run_id
            The run writing, for the audit event and the edges.
        watermark
            The encoded watermark an incremental append filtered on.
        pin
            The target snapshot the rows were computed from, for a write
            whose input depends on the target (an incremental append, a
            query reading its own target); `None` for one that doesn't.
            The write commits only while the target is still that table at
            that snapshot. `create` ignores it: its target can't exist yet,
            so there is nothing a concurrent writer could make it duplicate
            or drop.
        files_read
            The files a run of a deployed asset read for these rows (#344), recorded with the
            commit's snapshot in its transaction; nothing when no snapshot is committed. A
            `replace` deletes the table's earlier record in it, sent or not.
        guard_as
            The operation the protected-write guard judges every check of this write as;
            `None` for the write's own (`WRITE`, then `COMMIT`). Only the server's own callers
            set it, never from a request: the model commit appends a version's params and
            metrics as `WriteOperation.MODEL_TRACKING`, which may also create those tables under
            their names ending in two underscores and a word (`check_new_table_name`).
        properties
            Table properties of a table `create` makes, Lakana's own (`lakana.*`) included;
            ignored by `replace` and `append`. Only the server's own callers set it, never from
            a request: the model commit marks the table it creates as the model's
            (`lakana_core.ml.tracking.TRACKING_OF_PROPERTY`).

        Returns
        -------
        WriteResult
            What was written.

        Raises
        ------
        UnsupportedTableError
            If a manifest does not have the length its manifest list states (`MANIFEST_LENGTH`).
        PermissionDenied
            If `p` lacks CREATE_TABLE (`create`) or WRITE_TABLE (`replace`,
            `append`) on the target.
        NotFoundError
            If the target (or, for `create`, its namespace) does not exist.
        AlreadyExistsError
            If `create` names an existing table, view or artifact.
        SchemaMismatchError
            If the result is incompatible and `evolve_schema` is off.
        ValidationError
            If `mode` is not a data write, the target is not a managed
            table, or the write is refused mid-stream (`DataFileWriter`).
        ConflictError
            If another writer committed first, or `pin` no longer matches
            the target ("<table> changed during the write; retry.").
        """
        self._commit_sent = False
        if mode is WriteMode.CREATE:
            return self._write_new_table(
                p,
                ref,
                schema=schema,
                batches=batches,
                max_rows=max_rows,
                sources=sources,
                query_run_id=query_run_id,
                files_read=files_read,
                guard_as=guard_as,
                properties=properties,
            )
        if mode not in (WriteMode.REPLACE, WriteMode.APPEND):
            raise ValidationError(f"{mode.value} is not a data write.")
        securable = Securable.table_scope(ref.environment, ref.namespace, ref.name)
        self._authz.authorize(p, Action.WRITE_TABLE, securable)
        self._guard.check(p, ref.environment, guard_as or WriteOperation.WRITE, table_target(ref))
        ns, row = self._find_table(ref)
        if row.table_type is not TableType.ICEBERG:
            article = "an" if row.kind[0] in "AEIOU" else "a"
            next_step = (
                f" Drop the artifact (`lakana artifact delete {command_word(ref.dotted())}`) or "
                "write to "
                "another name."
                if row.table_type is TableType.ARTIFACT
                else ""
            )
            raise ValidationError(
                f"{ref.dotted()} is {article} {row.kind.lower()}; only managed tables can be "
                f"written.{next_step}"
            )
        table_id, environment_id = row.id, ns.environment_id
        unpublished = row.unpublished_run_id is not None
        resolved = self._storage.for_environment(ref.environment)
        loaded = self._to_loaded_table(ref, row, resolved=resolved)
        current = loaded.metadata
        # Refused before a file is written; the matching commit requirement
        # below catches a writer that lands after this check.
        if pin is not None and (
            pin.table_id != table_id or not only_compacted_since(current, pin.snapshot_id)
        ):
            raise ConflictError(target_changed_message(ref.dotted()))
        plan = plan_schema(
            current.schema(),
            arrow_to_iceberg_schema(schema),
            evolve=evolve_schema,
            last_column_id=current.last_column_id,
            next_schema_id=max(s.schema_id for s in current.schemas) + 1,
            table_name=ref.dotted(),
        )
        changed = {} if plan.schema is None else changed_columns(current.schema(), plan.schema)
        impact = self._retype_impact(p, ref, current.schema(), changed)
        broken = broken_policies(
            self._session,
            table_id,
            ref.dotted(),
            changed,
            before=current.schema(),
            after=plan.schema if plan.schema is not None else current.schema(),
        )
        schema_updates: list[TableUpdate] = (
            []
            if plan.schema is None
            else [AddSchemaUpdate(schema_=plan.schema), SetCurrentSchemaUpdate(schema_id=-1)]
        )
        base = apply_updates(current, schema_updates)
        writer = DataFileWriter(base, resolved.file_io, max_rows=max_rows)
        manifest_paths: list[str] = []
        staged_snapshot_id: int | None = None
        try:
            data_files = writer.write(batches)
            if mode is WriteMode.APPEND and writer.rows == 0:
                result = WriteResult(
                    table_id=table_id, rows=0, files=0, snapshot_id=None, schema_diff=SchemaDiff()
                )
                self._record_write(
                    p,
                    securable,
                    ref,
                    mode,
                    result,
                    query_run_id,
                    watermark,
                    sources,
                    environment_id,
                    snapshot_before=current.current_snapshot_id,
                    publishes=unpublished,
                    detail=_tracking_detail(p, guard_as),
                )
                self._guard.record_pending()
                self._session.commit()
                return result
            for lost_before in (False, True):
                try:
                    requirements, snapshot_updates, snapshot = stage_snapshot(
                        base,
                        loaded.metadata_location,
                        resolved.file_io,
                        data_files,
                        replace=mode is WriteMode.REPLACE,
                    )
                    manifest_paths = new_manifest_paths(snapshot, resolved.file_io)
                    staged_snapshot_id = snapshot.snapshot_id
                    result = WriteResult(
                        table_id=table_id,
                        rows=writer.rows,
                        files=len(data_files),
                        snapshot_id=snapshot.snapshot_id,
                        schema_diff=plan.diff,
                    )
                    self._record_write(
                        p,
                        securable,
                        ref,
                        mode,
                        result,
                        query_run_id,
                        watermark,
                        sources,
                        environment_id,
                        snapshot_before=current.current_snapshot_id,
                        publishes=unpublished,
                        detail=_tracking_detail(p, guard_as),
                        policy_warnings=broken,
                        columns_changed=bool(changed),
                        retype_impact=impact,
                        files_read=files_read,
                    )
                    self.commit_table(
                        p,
                        ref,
                        requirements=[
                            AssertTableUUID(uuid=table_id),
                            AssertCurrentSchemaId(current_schema_id=current.current_schema_id),
                            *(
                                []
                                if pin is None
                                else [
                                    AssertRefSnapshotId(
                                        ref="main", snapshot_id=current.current_snapshot_id
                                    )
                                ]
                            ),
                            *requirements,
                        ],
                        updates=[*schema_updates, *snapshot_updates],
                        own_data_files=True,
                        guard_as=guard_as,
                    )
                    break
                except ConflictError:
                    again = None if lost_before else self._compacted_since(ref, table_id, current)
                    if again is None:
                        raise
                    # The rows are the same, so the files written stay good; only the snapshot
                    # is staged again on what the table holds now.
                    self._guard.forget_result()
                    self._commit_sent = False
                    cleanup_written_paths(resolved, manifest_paths)
                    manifest_paths = []
                    loaded, current = again, again.metadata
                    base = apply_updates(current, schema_updates)
        except Exception as exc:
            landed = self._settle_failed_write(
                exc,
                ref,
                table_id=table_id,
                snapshot_id=staged_snapshot_id,
                new_table=False,
                commit_sent=self._commit_sent,
                clean_up=lambda: cleanup_written_paths(
                    resolved, [*writer.attempted_paths, *manifest_paths]
                ),
            )
            if not landed:
                if isinstance(exc, ConflictError):
                    raise ConflictError(target_changed_message(ref.dotted())) from exc
                raise
        return result

    def _tracking_state(
        self, ref: TableRef, *, resolved: ResolvedStorage | None = None
    ) -> tuple[SnapshotPin, Mapping[str, str]] | None:
        """Read a managed table's current snapshot and its properties, without authorization.

        For the server's own use only: the model commit's write of a model's tables, as the
        model's task, a principal that may not read them (`lakana_core.ml.tracking`), which
        pins its append to the snapshot and looks for its own mark among the properties; and
        the deploy's check of whose table a model's tracking name holds. Nothing is returned to
        a caller; a write with the pin is authorized by `write_batches` itself.

        Parameters
        ----------
        ref
            The table.
        resolved
            The environment's storage, already resolved; `None` resolves it.

        Returns
        -------
        tuple or None
            The table's id and current snapshot, and its properties; `None` when the name is
            not a managed table.

        Raises
        ------
        NotFoundError
            If no table has the name, or its create never finished.
        LakanaError
            In words, when the metadata cannot be read (`_tracking_metadata`).
        """
        _, row = self._find_table(ref)
        if row.table_type is not TableType.ICEBERG:
            return None
        if row.metadata_location is None:
            raise NotFoundError(f"Table {ref.name!r} has no metadata yet.")
        if resolved is None:
            resolved = self._storage.for_environment(ref.environment)
        metadata = self._tracking_metadata(ref, resolved.file_io, row.metadata_location)
        return SnapshotPin(row.id, metadata.current_snapshot_id), dict(metadata.properties)

    @_naming_a_damaged_table
    def read_watermark(
        self, p: PrincipalRef, ref: TableRef, key: str
    ) -> tuple[Watermark | None, SnapshotPin]:
        """Read an incremental append's watermark from its target.

        Needs WRITE_TABLE (the write) and READ_TABLE (the watermark is a
        value from the target's rows), and is refused while a row filter or
        column mask on the target applies to `p`: the watermark is computed
        over every row, including rows `p` can't see.

        Parameters
        ----------
        p
            The acting principal.
        ref
            The target.
        key
            The incremental key.

        Returns
        -------
        tuple of (Watermark or None, SnapshotPin)
            The watermark, or `None` when nothing needs filtering, and the
            snapshot it was read from — the pin the append must commit
            against, so a concurrent writer's rows are never appended twice.

        Raises
        ------
        UnsupportedTableError
            If a manifest does not have the length its manifest list states (`MANIFEST_LENGTH`).
        PermissionDenied
            If `p` lacks WRITE_TABLE or READ_TABLE on the target.
        NotFoundError
            If the target does not exist.
        ValidationError
            If the target is not a managed table, a row filter or column
            mask applies to `p` on it, or `key` is not an orderable column.
        """
        securable = Securable.table_scope(ref.environment, ref.namespace, ref.name)
        self._authz.authorize(p, Action.WRITE_TABLE, securable)
        self._authz.authorize(p, Action.READ_TABLE, securable)
        _, row = self._find_table(ref)
        if row.table_type is TableType.ARTIFACT:
            raise ValidationError(artifact_refusal(ref.dotted(), "an incremental key"))
        if row.table_type is not TableType.ICEBERG:
            raise ValidationError(f"{ref.dotted()} is not a managed table.")
        policy = PolicyResolver(self._session).resolve(p, ref, table_id=row.id)
        if policy.row_filters or policy.column_masks:
            raise ValidationError(
                f"Incremental appends into {ref.dotted()} are refused while a row filter or "
                "column mask applies to you on it: the watermark would cover rows you can't see."
            )
        resolved = self._storage.for_environment(ref.environment)
        loaded = self._to_loaded_table(ref, row, resolved=resolved)
        check_incremental_key(loaded.metadata.schema(), key, table_name=ref.dotted())
        pin = SnapshotPin(table_id=row.id, snapshot_id=loaded.metadata.current_snapshot_id)
        return compute_watermark(loaded.metadata, resolved.file_io, key), pin

    def find_view(self, p: PrincipalRef, ref: TableRef) -> ViewDefinition | None:
        """Return a view's definition for expansion, or `None` if `ref` is not a view.

        A reader needs READ on the view itself here, and on every
        underlying table when those are resolved after expansion.
        A reference whose id no longer exists, or no longer carries the
        name the view was created against, makes the view stale.

        Parameters
        ----------
        p
            The acting principal.
        ref
            The name a query referenced.

        Returns
        -------
        ViewDefinition or None
            The view; `None` for a table, or a name that doesn't exist (left
            for resolution to report).

        Raises
        ------
        PermissionDenied
            If `ref` is a view `p` may not read.
        ValidationError
            If the view is stale. The new name is named only when `p` can
            read it: a reader
            with READ on the view alone must not learn where a reference it
            can't otherwise see was renamed to, nor tell such a rename from
            a drop — both get `_stale_reference_message`, word for word.
        """
        try:
            _, row = self._find_table(ref)
        except NotFoundError:
            return None
        if row.table_type is not TableType.VIEW:
            return None
        self._authz.authorize(
            p, Action.READ_TABLE, Securable.table_scope(ref.environment, ref.namespace, ref.name)
        )
        definition = row.view_definition or {}
        references = definition.get("references", [])
        for reference in references:
            current = self._session.get(Table, uuid.UUID(reference["id"]))
            namespace = (
                None if current is None else self._session.get(Namespace, current.namespace_id)
            )
            if current is None or namespace is None:
                raise ValidationError(_stale_reference_message(ref, reference["name"]))
            current_path = NamespacePath.parse(namespace.path)
            current_name = f"{current_path}.{current.name}"
            if current_name != reference["name"]:
                visible = self._authz.permits(
                    p,
                    Action.READ_TABLE,
                    Securable.table_scope(ref.environment, current_path, current.name),
                )
                if not visible:
                    raise ValidationError(_stale_reference_message(ref, reference["name"]))
                raise ValidationError(
                    f"View {ref.dotted()!r} references {reference['name']!r}, which was renamed "
                    f"to {current_name!r}; re-create the view."
                )
        return ViewDefinition(
            name=ref.dotted(),
            sql=definition["sql"],
            references=tuple(reference["name"] for reference in references),
        )

    def create_or_replace_view(
        self,
        p: PrincipalRef,
        ref: TableRef,
        *,
        sql: str,
        references: Sequence[LineageSource],
        columns: Sequence[ColumnSpec],
        query_run_id: uuid.UUID | None = None,
    ) -> Table:
        """Create a view, or replace an existing one, without executing it.

        The worker has already checked the SQL against the AST guard,
        expanded and resolved everything it references — which authorized
        READ on all of it — and planned its columns. This
        authorizes the view itself: CREATE_TABLE for a new view, WRITE_TABLE
        to replace one. Its view → base lineage edges are replaced
        — without snapshot ids, since a view pins none — and a
        `TABLE_WRITE` event (mode ``view``) recorded, in the same transaction.

        Parameters
        ----------
        p
            The acting principal, recorded as the creator.
        ref
            The view.
        sql
            Its SELECT.
        references
            The tables and views its SQL names directly.
        columns
            Its planned output columns.
        query_run_id
            The run creating it, if any.

        Returns
        -------
        Table
            The view's row.

        Raises
        ------
        PermissionDenied
            If `p` lacks CREATE_TABLE (new) or WRITE_TABLE (existing view), or
            READ_TABLE on a referenced artifact.
        AlreadyExistsError
            If `ref` names a table or an artifact, or a concurrent create won.
        NotFoundError
            If the environment or namespace does not exist.
        UnsupportedTableError
            If a reference is an artifact: SQL cannot read one.
        ValidationError
            If the namespace is not under bronze, silver or gold, a new
            view's name contains a ``.``, or the names and types of the columns take more than
            `MAX_STORED_COLUMNS_BYTES`.
        ConflictError
            If `p` acts for no run and a deployed project declares the name of a new view
            (`GIT_OWNED_CREATE`), or builds the view being replaced (`GIT_OWNED_REPLACE`);
            see `lakana_core.catalog.git_owned`.
        """
        securable = Securable.table_scope(ref.environment, ref.namespace, ref.name)
        # Which action applies depends on what is there, so the target is
        # looked up without raising; the 404s for a missing environment or
        # namespace come only after authorization (and its audited denial),
        # so an ungranted caller cannot probe for either.
        existing_id = resolve_table_id(
            self._session, ref.environment, ref.namespace.joined(), ref.name
        )
        existing = None if existing_id is None else self._session.get(Table, existing_id)
        if existing is not None and existing.table_type is TableType.VIEW:
            self._authz.authorize(p, Action.WRITE_TABLE, securable)
        else:
            self._authz.authorize(p, Action.CREATE_TABLE, securable)
        self._guard.check(p, ref.environment, WriteOperation.CREATE_VIEW, table_target(ref))
        env = self._find_environment(ref.environment)
        ns = self._find_namespace(env, ref.namespace)
        for reference in references:
            referenced = self._session.get(Table, reference.table_id)
            if referenced is not None and referenced.table_type is TableType.ARTIFACT:
                # Authorized first, so a caller who may not read the artifact is
                # not told it is one. Only for an artifact: a table reference
                # keeps the behaviour it had (its READ was checked by the worker).
                referenced_path = self._session.execute(
                    select(Namespace.path).where(Namespace.id == referenced.namespace_id)
                ).scalar_one()
                self._authz.authorize(
                    p,
                    Action.READ_TABLE,
                    Securable.table_scope(
                        ref.environment, NamespacePath.parse(referenced_path), referenced.name
                    ),
                )
                raise UnsupportedTableError(
                    f"{reference.name} is an artifact; SQL cannot read it. Only a Python asset "
                    "can read an artifact: declare it in the asset's inputs."
                )
        if existing is None:
            validate_path_component(ref.name, what="Table name")
            self._check_new_table_name(p, ref)
        if existing is not None and existing.table_type is TableType.ARTIFACT:
            raise AlreadyExistsError(
                f"{ref.dotted()} is an artifact; a view can't replace it. Drop it first "
                f"(`lakana artifact delete {command_word(ref.dotted())}`), or choose another name."
            )
        if existing is not None and existing.table_type is not TableType.VIEW:
            raise AlreadyExistsError(f"{ref.dotted()} is a table; a view can't replace it.")
        if p.run_context is None:
            # A person's view run: a project's run builds what its project declares.
            if existing is None:
                refuse_declared_name(self._session, self._authz, p, ref, env.id)
            else:
                refuse_owned_replace(self._session, self._authz, p, ref, env.id, existing.kind)
        column_list = [{"name": c.name, "type": c.type, "nullable": c.nullable} for c in columns]
        # Before the names, because checking a long name's characters is slow.
        _check_stored_columns(
            ref,
            column_list,
            "Select fewer columns, or give them and the fields inside them shorter names.",
        )
        stored_columns = (
            {c.get("name") for c in (existing.view_definition or {}).get("columns", [])}
            if existing is not None
            else set()
        )
        for column in columns:
            if column.name not in stored_columns:
                check_new_column_name(column.name)
        top_level = ref.namespace.parts[0]
        if top_level not in _MEDALLION_TOP_LEVEL_NAMESPACES:
            raise ValidationError(
                f"Views may only be created under a top-level namespace of "
                f"bronze, silver, or gold; got {top_level!r}."
            )
        definition = {
            "sql": sql,
            "references": [{"id": str(s.table_id), "name": s.name} for s in references],
            "columns": column_list,
        }
        if existing is None:
            row = Table(
                id=uuid.uuid4(),
                namespace_id=ns.id,
                name=ref.name,
                table_type=TableType.VIEW,
                metadata_location=None,
                previous_metadata_location=None,
                owner_id=p.id,
                view_definition=definition,
            )
            self._session.add(row)
            sync_created_table(self._session, env.id, row, ref.dotted())
        else:
            row = existing
            row.view_definition = definition
            self._session.execute(delete(LineageEdge).where(LineageEdge.target_table_id == row.id))
        view_id, environment_id = row.id, env.id
        sync_table_columns(self._session, view_id, columns)
        self._add_lineage_edges(
            environment_id=environment_id,
            sources=[
                LineageSource(table_id=s.table_id, name=s.name, snapshot_id=None)
                for s in references
            ],
            target_id=view_id,
            target_name=ref.dotted(),
            target_snapshot_id=None,
            query_run_id=query_run_id,
        )
        AuditService(self._session).record(
            p.id,
            AuditEventType.TABLE_WRITE,
            securable=securable,
            detail={
                "mode": WriteMode.VIEW.value,
                "target": ref.dotted(),
                "snapshot_id": None,
                "rows": 0,
                "files": 0,
                "watermark": None,
                "schema_diff": None,
                "run_id": None if query_run_id is None else str(query_run_id),
                "principal": p.name,
            },
        )
        self._guard.note_result(
            ref.environment, table_target(ref), rows=0, snapshot_id=None, table_id=view_id
        )
        try:
            self._guard.record_pending()
            self._session.commit()
        except IntegrityError as exc:
            self._session.rollback()
            raise AlreadyExistsError(f"{ref.dotted()} already exists.") from exc
        return row

    @_naming_a_damaged_table
    def maintain(
        self,
        p: PrincipalRef,
        ref: TableRef,
        *,
        keep_days: int = DEFAULT_KEEP_DAYS,
        keep_last: int = DEFAULT_KEEP_LAST,
        dry_run: bool = False,
        older_than_hours: int = DEFAULT_ORPHAN_AGE_HOURS,
        now: datetime | None = None,
        should_stop: Callable[[], bool] | None = None,
        run_id: uuid.UUID | None = None,
    ) -> MaintenanceReport:
        """Expire a table's old snapshots and delete its orphaned files.

        Expiry is one `RemoveSnapshotsUpdate` through `commit_table`,
        authorized as `MAINTAIN_TABLE`. What the snapshots that remain refer
        to is read before that commit, so a table with a manifest that cannot
        be read keeps its snapshots as well as its files. Orphans are then
        chosen and deleted one by one, confined to the table's own `data/`
        and `metadata/` directories.
        Orphan removal is skipped while a write run into this table is
        running, since its uncommitted files can be older than the cutoff.
        `TABLE_MAINTAINED` is recorded after deletion; a dry run changes and
        records nothing.

        Parameters
        ----------
        p
            The acting principal.
        ref
            The table.
        keep_days
            Snapshots younger than this many days are kept.
        keep_last
            The most recent this many snapshots are kept.
        dry_run
            Report what would happen without changing anything.
        older_than_hours
            Unreferenced files younger than this are kept (default 72, Iceberg's
            own default; at least 1, at most `MAX_ORPHAN_AGE_HOURS`).
        now
            The current time; `None` for the real one. Tests pass a later
            time to age files past the cutoff.
        should_stop
            Asked before the expiry, before the orphans are looked for and before each file is
            deleted; `None` never stops. When it answers `True` the run ends at that point.
        run_id
            The query run that does this maintenance, which is no write in flight itself.

        Returns
        -------
        MaintenanceReport
            What was (or would be) expired and deleted.

        Raises
        ------
        UnsupportedTableError
            If a manifest does not have the length its manifest list states (`MANIFEST_LENGTH`).
        PermissionDenied
            If `p` lacks MAINTAIN_TABLE on the table.
        NotFoundError
            If the table does not exist.
        ValidationError
            If the table is external, was created by an older Lakana (its location does not
            end in its id), or the keep values or `older_than_hours` are out of range.
        MaintenanceStopped
            If `should_stop` answered `True`. What was done stays done (the expiry is one
            commit, files go one by one), the audit event records it as stopped, and a later
            run continues with what is left; the exception carries the report so far.

        Notes
        -----
        If the table changes between selecting snapshots and committing the
        expiry, which includes reading what remains, the run selects again
        from the new metadata and reads only what is new. After
        `_EXPIRY_TRIES` tries nothing is expired or deleted: the report sets `conflict`
        and its note asks for a retry. If it changes after the expiry but
        before orphans are deleted — the metadata pointer is re-read
        immediately before deletion — the expiry stands, no file is
        deleted, and the note says so; that is not a conflict.
        """
        check_orphan_age(older_than_hours)
        securable = Securable.table_scope(ref.environment, ref.namespace, ref.name)
        self._authz.authorize(p, Action.MAINTAIN_TABLE, securable)
        ns, row = self._find_table(ref)
        if row.table_type is TableType.VIEW:
            return MaintenanceReport(
                dry_run=dry_run, note=f"{ref.dotted()} is a view; views have no files to maintain."
            )
        if row.table_type is TableType.ARTIFACT:
            raise ValidationError(artifact_refusal(ref.dotted(), "maintenance"))
        if row.table_type is not TableType.ICEBERG:
            raise ValidationError(
                "Only managed tables can be maintained; an external table's files belong to "
                "whoever produced them."
            )
        now = now or datetime.now(UTC)
        # Before anything commits: a cutoff that can't be computed must fail
        # the run before the expiry, never after it, unaudited.
        cutoff = now - timedelta(hours=older_than_hours)
        table_id, environment_id = row.id, ns.environment_id
        loaded = self._to_loaded_table(ref, row)
        location = loaded.metadata.location
        if not is_id_suffixed_location(location, table_id):
            raise ValidationError(
                f"{ref.dotted()} was created by an older Lakana, with a location that does "
                "not end in its id; re-create it before maintaining it."
            )
        resolved = self._storage.for_environment(ref.environment)
        files = SnapshotFiles(resolved.file_io)
        for tries_left in reversed(range(_EXPIRY_TRIES)):
            metadata, metadata_location = loaded.metadata, loaded.metadata_location
            if should_stop is not None and should_stop():
                untouched = MaintenanceReport(
                    dry_run=dry_run, note="Stopped before anything was changed."
                )
                if not dry_run:
                    self._record_maintenance(
                        p, securable, untouched, keep_days, keep_last, stopped=True
                    )
                raise MaintenanceStopped(untouched)
            old_tags = old_failed_tags(metadata, now_ms=int(now.timestamp() * 1000))
            expired = select_expired_snapshots(
                metadata,
                now=now,
                keep_days=keep_days,
                keep_last=keep_last,
                old_tags=old_tags,
                spare=self._snapshots_running_tasks_need(table_id, metadata, now),
            )
            # The refs go first, one by one: a tag whose snapshot stays has to go too, and a ref
            # that `RemoveSnapshotsUpdate` would take with its snapshot is already gone by then.
            expiry: list[TableUpdate] = [
                RemoveSnapshotRefUpdate(ref_name=name) for name in old_tags
            ]
            if expired:
                expiry.append(RemoveSnapshotsUpdate(snapshot_ids=expired))
            # Before the expiry, so that a manifest nobody can read stops the run while nothing
            # has changed. The expiry commits only on this very metadata, and the pointer is read
            # again before a file goes, so the answer holds until then. No transaction stays open
            # meanwhile.
            self._release_session()
            remaining = apply_updates(metadata, expiry) if expiry else metadata
            referenced = referenced_paths(remaining, metadata_location, files)
            if not expiry or dry_run:
                metadata = remaining
                break
            try:
                committed = self.commit_table(
                    p,
                    ref,
                    requirements=[
                        AssertTableUUID(uuid=table_id),
                        AssertRefSnapshotId(ref="main", snapshot_id=metadata.current_snapshot_id),
                    ],
                    updates=expiry,
                    action=Action.MAINTAIN_TABLE,
                    expected_metadata_location=metadata_location,
                )
            except ConflictError:
                # Somebody committed while the manifests were read. What was read stays true, so
                # the next try reads only what that commit brought.
                self._session.rollback()
                again = self._find_table(ref)[1] if tries_left else None
                if again is None or again.id != table_id:
                    return MaintenanceReport(
                        dry_run=dry_run,
                        note="table changed during maintenance, retry",
                        conflict=True,
                    )
                loaded = self._to_loaded_table(ref, again)
            else:
                metadata, metadata_location = committed.metadata, committed.metadata_location
                break
        note = None
        deleted: list[StoredObject] = []
        # The expiry is behind us; skipping the orphans leaves a consistent table that the next
        # run cleans up, so this is the cheapest point to honour a stop.
        stopped = should_stop is not None and should_stop()
        if stopped:
            note = "Stopped before orphan removal; the next run removes the orphans."
        elif (held := self._session.get(Table, table_id)) is not None and write_running(
            self._session,
            held,
            ref,
            environment_id,
            besides=run_id,
            started=True,
        ):
            note = "A write into this table is running; orphan removal was skipped."
        else:
            root_prefix = resolved.config.root.rstrip("/") + "/"
            relative = location.removeprefix(root_prefix)
            # The expiry wrote a metadata file of its own.
            referenced |= metadata_paths(metadata, metadata_location)
            orphans: list[StoredObject] = []
            if has_foreign_reference(referenced, location):
                note = "referenced paths outside the table location; orphan removal skipped."
            else:
                orphans = select_orphans(
                    [
                        stored
                        for directory in ("data", "metadata")
                        for stored in resolved.storage.list_objects(f"{relative}/{directory}")
                    ],
                    root_prefix=root_prefix,
                    table_location=location,
                    nested_locations=nested_locations_within(
                        location, self._other_table_locations(environment_id, table_id, location)
                    ),
                    referenced=referenced,
                    cutoff=cutoff,
                )
            if orphans and self._metadata_location_of(table_id) != metadata_location:
                note = "the table changed before orphan removal; orphan removal skipped."
                orphans = []
            if dry_run:
                deleted = orphans
            else:
                deleted, stopped = self._delete_quietly(resolved, orphans, should_stop)
                if stopped:
                    note = (
                        f"Stopped after {len(deleted)} of {len(orphans)} orphaned files; "
                        "the next run removes the rest."
                    )
        report = MaintenanceReport(
            dry_run=dry_run,
            snapshots_expired=tuple(expired),
            files_deleted=len(deleted),
            bytes_deleted=sum(stored.size for stored in deleted),
            note=note,
            tags_removed=tuple(old_tags),
        )
        if not dry_run:
            self._record_maintenance(p, securable, report, keep_days, keep_last, stopped=stopped)
        if stopped:
            raise MaintenanceStopped(report)
        return report

    @_naming_a_damaged_table
    def compact(
        self,
        p: PrincipalRef,
        ref: TableRef,
        *,
        dry_run: bool = False,
        should_stop: Callable[[], bool] | None = None,
        run_id: uuid.UUID | None = None,
    ) -> CompactionReport:
        """Write the rows of a table's small data files into fewer files of normal size.

        No row changes: every pass is proven before it commits (`same_rows`), and its snapshot
        has the operation ``replace`` and the mark of a compaction. The replaced files stay until
        the snapshots that hold them expire. A load comes first: while one is queued or runs
        nothing is committed.

        Parameters
        ----------
        p
            The acting principal.
        ref
            The table.
        dry_run
            Report what would happen without changing anything.
        should_stop
            Asked before each pass, and for each file and batch in it; `None` never stops.
        run_id
            The query run that does this, which the mark names and which is no load itself.

        Returns
        -------
        CompactionReport
            What was (or would be) done; its `note` says why nothing was, or why it ended early.

        Raises
        ------
        PermissionDenied
            If `p` lacks MAINTAIN_TABLE on the table.
        NotFoundError
            If the table does not exist.
        ValidationError
            If it is no managed table, was created by an older Lakana (its location does not end
            in its id), or Lakana cannot write its files.
        UnsupportedTableError
            If it has row-level delete files, a newer format, or rows that cannot be copied or
            compared. Nothing of that pass is committed, and its files are deleted.
        CompactionStopped
            If `should_stop` answered `True`. The passes committed so far stay.
        CompactionFailed
            If anything else went wrong after a pass was committed; it has the report of those
            passes. Without one the error itself is raised.
        WriteOutcomeUnknownError
            If a pass's commit was sent and nothing tells whether it landed.
        """
        self._authz.authorize(
            p,
            Action.MAINTAIN_TABLE,
            Securable.table_scope(ref.environment, ref.namespace, ref.name),
        )
        ns, row = self._find_table(ref)
        if row.table_type is TableType.ARTIFACT:
            raise ValidationError(artifact_refusal(ref.dotted(), "compaction"))
        if row.table_type is not TableType.ICEBERG:
            raise ValidationError(
                f"{ref.dotted()} is a view or an external table, and only the files of managed "
                "tables can be compacted."
            )
        table_id, environment_id = row.id, ns.environment_id
        stop = should_stop or (lambda: False)
        run_id = run_id or uuid.uuid4()
        progress = Progress(dry_run)
        try:
            with arrow_returns_at_once():
                return self._compact_passes(
                    p, ref, table_id, environment_id, progress, stop, run_id
                )
        except StopRequested:
            raise CompactionStopped(progress.report()) from None
        except Exception as exc:
            if not progress.snapshots:
                raise
            cause = exc
            if isinstance(exc, ManifestLengthError):  # as `_naming_a_damaged_table` says it
                cause = UnsupportedTableError(MANIFEST_LENGTH.format(table=repr(ref.dotted())))
                cause.__cause__ = exc
            raise CompactionFailed(progress.report(), cause) from cause

    def _compact_passes(
        self,
        p: PrincipalRef,
        ref: TableRef,
        table_id: uuid.UUID,
        environment_id: uuid.UUID,
        progress: Progress,
        stop: Callable[[], bool],
        run_id: uuid.UUID,
    ) -> CompactionReport:
        """Compact a table pass by pass, until no pass is worth it.

        Parameters
        ----------
        p
            The acting principal.
        ref
            The table.
        table_id
            Its id.
        environment_id
            Its environment.
        progress
            Gets what each pass committed.
        stop
            Whether to stop.
        run_id
            The maintenance run.

        Returns
        -------
        CompactionReport
            As for `compact`.

        Raises
        ------
        StopRequested
            If `stop` answered `True`.
        ValidationError
            As for `compact`.
        """
        files: list[DataFile] = []
        kept = KeptManifests()
        row_bytes: int | None = None
        measured = False
        tries_left = _COMPACTION_TRIES
        while tries_left:
            if stop():
                raise StopRequested
            row = self._find_table(ref)[1]
            if row.id != table_id:
                return progress.report(target_changed_message(ref.dotted()), conflict=True)
            if row.unpublished_run_id is not None or row.kept_run_id is not None:
                return progress.report(self._waits_for_checks(p, ref))
            first = (
                None
                if progress.dry_run
                else comes_before_a_compaction(self._session, row, ref, environment_id, run_id)
            )
            if first is not None:
                return progress.report(
                    _COMPACTION_GIVES_WAY.format(what=first, table=ref.dotted()), conflict=True
                )
            loaded = self._to_loaded_table(ref, row)
            metadata, location = loaded.metadata, loaded.metadata.location
            if not is_id_suffixed_location(location, table_id):
                raise ValidationError(
                    f"{ref.dotted()} was created by an older Lakana, with a location that does "
                    "not end in its id; re-create it before compacting it."
                )
            with self._columns_withheld(p, ref):
                refuse_uncompactable(metadata, ref.dotted())
            nested = nested_locations_within(
                location, self._other_table_locations(environment_id, table_id, location)
            )
            file_io = self._storage.for_environment(ref.environment).file_io
            # Reading and writing take long: no transaction stays open meanwhile.
            self._release_session()
            if progress.snapshots[-1:] != [metadata.current_snapshot_id]:
                kept = KeptManifests(KEPT_MANIFEST_BYTES)
                files = files_in_order(
                    metadata,
                    file_io,
                    ref.dotted(),
                    partial(is_owned_by_location_given_nested, location, nested_locations=nested),
                    stop,
                    kept,
                )
            files = [file for file in files if file.file_path not in progress.left_out]
            target = compaction_target(metadata)
            fields = len(metadata.schema().field_ids)
            if not choose(files, 1, target, fields):
                break  # not even if a row took a single byte: nothing to measure
            with self._columns_withheld(p, ref), naming_table(ref.dotted()):
                row_bytes = row_bytes or row_bytes_known(metadata)
                if row_bytes is None:
                    measured = True
                    row_bytes = measure_row_bytes(files, metadata, file_io, ref.dotted(), stop) or 1
                chosen = choose(files, row_bytes, target, fields)
                if not chosen and not measured:
                    # A few long rows may have made every file seem large.
                    measured = True
                    again = measure_row_bytes(files, metadata, file_io, ref.dotted(), stop)
                    row_bytes = min(row_bytes, again or row_bytes)
                    chosen = choose(files, row_bytes, target, fields)
                small = small_files(files, row_bytes, target)
                if chosen and not progress.snapshots:
                    later = small if progress.dry_run else small[len(chosen) :]
                    refuse_uncopyable(later, metadata, file_io, ref.dotted(), stop)
            if not chosen:
                break
            if progress.dry_run:
                progress.taken = {file.file_path: file for file in small}
                rows = sum(file.record_count for file in small)
                return replace(
                    progress.report(), files_after=expected_files(rows * row_bytes, target)
                )
            try:
                snapshot_id, copied = self._compact_once(
                    p, ref, table_id, loaded, chosen, run_id=run_id, should_stop=stop, kept=kept
                )
            except NothingGained as exc:
                if exc.row_bytes is not None:
                    row_bytes, measured = exc.row_bytes, True
                progress.left_out |= exc.left_out
                if not exc.goes_on:
                    tries_left -= 1
                continue
            except ConflictError:
                tries_left -= 1
                if not tries_left:
                    return progress.report(target_changed_message(ref.dotted()), conflict=True)
                continue
            for file in copied.files:
                file.spec_id = metadata.default_spec_id
            progress.committed(snapshot_id, copied)
            trim_freed()
            row_bytes = copied.row_bytes
            # What the next listing would give, if nobody else commits before the next pass.
            gone = {file.file_path for file in copied.replaced}
            files = [file for file in files if file.file_path not in gone]
            files += [progress.ours[file.file_path] for file in copied.files]
            tries_left = _COMPACTION_TRIES
        return progress.report()

    def _waits_for_checks(self, p: PrincipalRef, ref: TableRef) -> str:
        """Say why a table that is not published, or kept after a failed check, is not compacted.

        Parameters
        ----------
        p
            The caller.
        ref
            The table.

        Returns
        -------
        str
            The text; one that names no check for a caller who may not read the table.
        """
        shown = self._may_see_state(p, ref, publication_only=True)
        text = _COMPACTION_WAITS_FOR_CHECKS if shown else _COMPACTION_NOT_NOW
        return text.format(table=ref.dotted())

    @contextlib.contextmanager
    def _columns_withheld(self, p: PrincipalRef, ref: TableRef) -> Generator[None, None, None]:
        """Replace refusals that can name a column, for a caller who may not see the table's state.

        Parameters
        ----------
        p
            The caller.
        ref
            The table.

        Yields
        ------
        None
            Control, for what looks at the table's columns.
        """
        text = _COMPACTION_NOT_POSSIBLE.format(table=ref.dotted())
        with (
            self._state_withheld(p, ref, ValidationError, text),
            self._state_withheld(p, ref, UnsupportedTableError, text),
        ):
            yield

    def _compact_once(
        self,
        p: PrincipalRef,
        ref: TableRef,
        table_id: uuid.UUID,
        loaded: LoadedTable,
        chosen: Sequence[DataFile],
        *,
        run_id: uuid.UUID,
        should_stop: Callable[[], bool],
        kept: KeptManifests,
    ) -> tuple[int, Copied]:
        """Copy the rows of some data files and commit the swap; on any error leave no file behind.

        Parameters
        ----------
        p
            The acting principal.
        ref
            The table.
        table_id
            Its id.
        loaded
            The table as the files were chosen from it.
        chosen
            The files.
        run_id
            The maintenance run.
        should_stop
            As for `compact`.
        kept
            The manifests that were read to list the files.

        Returns
        -------
        tuple
            The snapshot and what was copied.

        Raises
        ------
        ConflictError
            If somebody else committed first, or a load of the table is queued or runs.
        WriteOutcomeUnknownError
            If the commit was sent and nothing tells whether it landed. The files are kept.
        """
        metadata, location = loaded.metadata, loaded.metadata_location
        resolved = self._storage.for_environment(ref.environment)
        self._release_session()
        writer = DataFileWriter(
            metadata, resolved.file_io, max_rows=None, target_bytes=compaction_target(metadata)
        )
        paths = writer.attempted_paths
        try:
            with self._columns_withheld(p, ref), naming_table(ref.dotted()):
                copied = copy_rows(
                    chosen, metadata, resolved.file_io, writer, ref.dotted(), should_stop
                )
            requirements, updates = stage_compaction(
                metadata,
                location,
                resolved.file_io,
                removed=copied.replaced,
                added=copied.files,
                row_bytes=copied.row_bytes,
                kept=kept,
            )
            snapshot = next(u.snapshot for u in updates if isinstance(u, AddSnapshotUpdate))
            paths = [*paths, *new_manifest_paths(snapshot, resolved.file_io)]
        except BaseException:
            cleanup_written_paths(resolved, paths)
            raise
        audit = partial(self._record_compaction, p, ref, snapshot.snapshot_id, copied, run_id)
        self._commit_sent = False
        try:
            self.commit_table(
                p,
                ref,
                requirements=[AssertTableUUID(uuid=metadata.table_uuid), *requirements],
                updates=updates,
                action=Action.MAINTAIN_TABLE,
                after_swap=audit,
                expected_metadata_location=location,
                own_data_files=True,
                compaction=run_id,
            )
        except Exception as exc:
            try:
                landed = self._settle_failed_write(
                    exc,
                    ref,
                    table_id=table_id,
                    snapshot_id=snapshot.snapshot_id,
                    new_table=False,
                    commit_sent=self._commit_sent,
                    clean_up=lambda: cleanup_written_paths(resolved, paths),
                )
            except WriteOutcomeUnknownError:
                try:
                    audit(outcome="unknown")
                    self._session.commit()
                except Exception:
                    logger.warning(
                        "The audit log has no entry for a compaction whose outcome is unknown: "
                        "the database could not be reached.",
                        exc_info=True,
                    )
                    self._rollback_quietly()
                unknown = _COMPACTION_UNKNOWN.format(table=ref.dotted())
                raise WriteOutcomeUnknownError(unknown) from exc
            if not landed:
                raise
        return snapshot.snapshot_id, copied

    def _record_compaction(
        self,
        p: PrincipalRef,
        ref: TableRef,
        snapshot_id: int,
        copied: Copied,
        run_id: uuid.UUID,
        *,
        outcome: str = "committed",
    ) -> None:
        """Add `TABLE_COMPACTED` for one pass to the session.

        Called in the transaction of the pass's commit, so that both land or neither does,
        whatever becomes of the passes after it.

        Parameters
        ----------
        p
            The acting principal.
        ref
            The table.
        snapshot_id
            The pass's snapshot.
        copied
            Its files.
        run_id
            The maintenance run.
        outcome
            ``committed``, or ``unknown`` when nothing tells whether the commit landed.
        """
        AuditService(self._session).record(
            p.id,
            AuditEventType.TABLE_COMPACTED,
            securable=Securable.table_scope(ref.environment, ref.namespace, ref.name),
            detail={
                "outcome": outcome,
                "reason": "requested",
                "run_id": str(run_id),
                "snapshot_id": snapshot_id,
                "files_before": len(copied.replaced),
                "files_after": len(copied.files),
                "rows": sum(file.record_count for file in copied.files),
                "bytes_before": sum(file.file_size_in_bytes for file in copied.replaced),
                "bytes_after": sum(file.file_size_in_bytes for file in copied.files),
            },
        )

    def _record_maintenance(
        self,
        p: PrincipalRef,
        securable: Securable,
        report: MaintenanceReport,
        keep_days: int,
        keep_last: int,
        *,
        stopped: bool,
    ) -> None:
        """Record `TABLE_MAINTAINED` for a run and commit.

        A dry run records nothing, so a stopped dry run is not passed here.

        Parameters
        ----------
        p
            The acting principal.
        securable
            The table.
        report
            What the run did.
        keep_days
            The retention in days the run used.
        keep_last
            The number of snapshots the run kept at least.
        stopped
            The run ended early because it was asked to.
        """
        AuditService(self._session).record(
            p.id,
            AuditEventType.TABLE_MAINTAINED,
            securable=securable,
            detail={
                **report.to_json(),
                "keep_days": keep_days,
                "keep_last": keep_last,
                **({"stopped": True} if stopped else {}),
            },
        )
        self._session.commit()

    def _snapshots_running_tasks_need(
        self, table_id: uuid.UUID, metadata: TableMetadata, now: datetime
    ) -> set[int]:
        """Find the snapshots that task runs still in progress need of this table.

        The one a run may set the table back to, and every newer one: its health checks judge all
        its commits, and find them by their parents. The newer ones only while the run can still
        be alive (`keeps_its_chain`); the first one until it has ended.

        A SQL task's write records the table and the snapshot before it. A Python task's
        baseline records only a snapshot id; snapshot ids are random 63-bit values, so a
        baseline that is among this table's snapshots is taken to be this table's. Without one, a
        first build, the snapshots that carry the run's mark tell. Task runs
        are few, so the baselines are compared here rather than passed to the database as a
        list as long as the table's history.

        Parameters
        ----------
        table_id
            The table.
        metadata
            Its current metadata.
        now
            The current time.

        Returns
        -------
        set of int
            The snapshot ids maintenance must not expire.
        """
        rows = self._session.execute(
            select(
                TaskRun.id,
                TaskRun.written_table_id,
                TaskRun.written_snapshot_before,
                TaskRun.baseline_snapshot_id,
                TaskRun.started_at,
                TaskRun.max_attempts,
                TaskRun.timeout_seconds,
            ).where(
                TaskRun.status.not_in(TERMINAL_TASK_STATUSES),
                or_(
                    TaskRun.written_table_id == table_id,
                    TaskRun.baseline_snapshot_id.is_not(None),
                    TaskRun.baseline_publishes.is_not(None),
                ),
            )
        ).all()
        snapshot_ids = {s.snapshot_id for s in metadata.snapshots}
        needed: set[int] = set()
        for task in rows:
            starts = {task.baseline_snapshot_id}
            if task.written_table_id == table_id:
                starts.add(task.written_snapshot_before)
            begun = starts & snapshot_ids
            needed |= begun
            if keeps_its_chain(task.started_at, task.max_attempts, task.timeout_seconds, now):
                for start in begun or {None}:
                    needed |= snapshots_since(metadata, start, task.id)
        return needed

    def _metadata_location_of(self, table_id: uuid.UUID) -> str | None:
        """Read a table's current metadata pointer straight from the database.

        A column select, not the ORM row, so it is never served from the
        session's identity map: it sees a commit another session made since
        (Postgres' read-committed isolation).

        Parameters
        ----------
        table_id
            The table.

        Returns
        -------
        str or None
            Its metadata location; `None` if it has none or no longer exists.
        """
        return self._session.execute(
            select(Table.metadata_location).where(Table.id == table_id)
        ).scalar_one_or_none()

    def _other_table_locations(
        self, environment_id: uuid.UUID, table_id: uuid.UUID, location: str
    ) -> list[str]:
        """List every other table's location in an environment, dropped ones too.

        Parameters
        ----------
        environment_id
            The environment.
        table_id
            The table to leave out.
        location
            Its own location, left out.

        Returns
        -------
        list of str
            `other_table_locations`: the records that keep files (live, claimed and dropped
            tables) and the roots derived from the other tables' metadata files, read in one
            statement.
        """
        return other_table_locations(
            self._session, environment_id=environment_id, table_id=table_id, location=location
        )

    @staticmethod
    def _delete_quietly(
        resolved: ResolvedStorage,
        orphans: Sequence[StoredObject],
        should_stop: Callable[[], bool] | None = None,
    ) -> tuple[list[StoredObject], bool]:
        """Delete orphans one by one, keeping going past a failure.

        Parameters
        ----------
        resolved
            The environment's storage.
        orphans
            What to delete.
        should_stop
            Asked before each file; `None` never stops.

        Returns
        -------
        deleted : list of StoredObject
            The ones actually deleted; a failure is logged by exception
            class alone and not counted.
        stopped : bool
            `True` if `should_stop` ended the deletion with files left.
        """
        deleted: list[StoredObject] = []
        for stored in orphans:
            if should_stop is not None and should_stop():
                return deleted, True
            try:
                resolved.storage.delete(stored.path)
            except Exception as exc:
                logger.warning("Failed to delete an orphaned file: %s", type(exc).__name__)
                continue
            deleted.append(stored)
        return deleted, False

    def _write_new_table(
        self,
        p: PrincipalRef,
        ref: TableRef,
        *,
        schema: pa.Schema,
        batches: Iterable[pa.RecordBatch],
        max_rows: int | None,
        sources: Sequence[LineageSource],
        query_run_id: uuid.UUID | None,
        properties: Mapping[str, str] | None = None,
        files_read: FilesReadReport | None = None,
        guard_as: WriteOperation | None = None,
    ) -> WriteResult:
        """Create a table from a result and publish it with its first snapshot, atomically.

        The location's claim is committed first (`_prepare_table`); the data
        files are written under the claimed, not yet published, location; the
        fast append is applied to the prepared metadata; `_publish_table` then
        inserts the row with the data already current, behind the publish
        fence. On a failure known not to have committed, the fresh location —
        which nothing else can use — is emptied, its claim removed and the
        session rolled back (`_release_location`); a failure in doubt keeps
        the files and the claim for the sweep.

        Parameters
        ----------
        p
            The acting principal.
        ref
            The new table.
        schema
            The result's Arrow schema, which becomes the table's.
        batches
            The rows.
        max_rows
            Most rows to accept, or `None`.
        sources
            The tables the rows came from.
        query_run_id
            The run writing, if any.
        properties
            Table properties to create the table with (a history table's key), or `None`.
        files_read
            The files the write's run read, recorded with the first snapshot when the table's
            row is published (`_publish_table`); nothing for zero rows.
        guard_as
            As for `write_batches`.

        Returns
        -------
        WriteResult
            What was written; `snapshot_id` is `None` for zero rows.

        Raises
        ------
        PermissionDenied
            If `p` may not create the table.
        AlreadyExistsError
            If the name is taken.
        ValidationError
            If the result's schema can't be stored, or the write is refused
            mid-stream.
        ConflictError
            If `p` acts for no run and a deployed project declares the name
            (`lakana_core.catalog.git_owned.GIT_OWNED_CREATE`); a project's run creates the
            tables its project declares.
        """
        self._commit_sent = False
        securable = Securable.table_scope(ref.environment, ref.namespace, ref.name)
        self._authz.authorize(p, Action.CREATE_TABLE, securable)
        self._guard.check(p, ref.environment, guard_as or WriteOperation.WRITE, table_target(ref))
        prepared = self._prepare_table(
            ref,
            schema=arrow_to_iceberg_schema(schema),
            partition_spec=None,
            sort_order=None,
            properties=properties,
            location=None,
            holder_run_id=claim_holder(p, query_run_id),
            # A project's run creates the tables its project declares; a person may not.
            refuse_declared_for=p if p.run_context is None else None,
            creator=p,
            lakana_table=guard_as is WriteOperation.MODEL_TRACKING,
        )
        writer = DataFileWriter(prepared.metadata, prepared.resolved.file_io, max_rows=max_rows)
        try:
            data_files = writer.write(batches)
            metadata, snapshot_id = prepared.metadata, None
            if data_files:
                _, updates, snapshot = stage_snapshot(
                    prepared.metadata,
                    prepared.location,
                    prepared.resolved.file_io,
                    data_files,
                    replace=False,
                )
                metadata = apply_updates(
                    prepared.metadata,
                    stamp_snapshots(
                        updates,
                        p.run_context,
                        own_write=True,
                        engine_version=self.engine_version,
                    ),
                )
                snapshot_id = snapshot.snapshot_id
            result = WriteResult(
                table_id=prepared.table_id,
                rows=writer.rows,
                files=len(data_files),
                snapshot_id=snapshot_id,
                schema_diff=SchemaDiff(),
            )
            self._record_write(
                p,
                securable,
                ref,
                WriteMode.CREATE,
                result,
                query_run_id,
                None,
                sources,
                prepared.environment_id,
                snapshot_before=None,
                publishes=True,
                detail=_tracking_detail(p, guard_as),
            )
            self._publish_table(
                prepared, metadata, owner_id=p.id, run=p.run_context, files_read=files_read
            )
        except Exception as exc:
            landed = self._settle_failed_write(
                exc,
                ref,
                table_id=prepared.table_id,
                snapshot_id=None,
                new_table=True,
                commit_sent=self._commit_sent,
                clean_up=lambda: self._release_location(prepared),
            )
            if not landed:
                raise
        return result

    def _record_write(
        self,
        p: PrincipalRef,
        securable: Securable,
        ref: TableRef,
        mode: WriteMode,
        result: WriteResult,
        query_run_id: uuid.UUID | None,
        watermark: str | None,
        sources: Sequence[LineageSource],
        environment_id: uuid.UUID,
        *,
        snapshot_before: int | None = None,
        publishes: bool = False,
        detail: Mapping[str, object] | None = None,
        policy_warnings: Sequence[BrokenPolicy] = (),
        columns_changed: bool = False,
        retype_impact: tuple[dict[str, object], ...] = (),
        files_read: FilesReadReport | None = None,
    ) -> None:
        """Add a write's `TABLE_WRITE` event and lineage edges to the session, uncommitted.

        Also hands the numbers to the guard (`note_result`), which records them on the
        write's query run in the statement that checks the write fence, right before the
        commit. Nothing is written to the run here: a lock taken now would be held across the
        metadata file's upload.

        Parameters
        ----------
        p
            The acting principal.
        securable
            The target's securable.
        ref
            The target.
        mode
            The write mode.
        result
            What was written.
        query_run_id
            The run writing, if any.
        watermark
            The encoded watermark, if incremental.
        sources
            The tables read. No edges are added when nothing was committed.
        environment_id
            The target's environment.
        snapshot_before
            The target's current snapshot when the write was staged; `None` for a new table,
            a table without a snapshot and a view.
        publishes
            Whether the write creates the table or finds it not published.
        detail
            More fields for the event, after the common ones (a merge's counts and key).
        policy_warnings
            The row filters and column masks the write's schema change leaves out of date: named
            in the event (``broken_policies``, only when there are any) and handed to the guard,
            which records them on the task run of a write in a run.
        columns_changed
            Whether the write removed or replaced a column: the guard records that on the task run
            of a write in a run, with or without a policy, so that what a reader who manages no
            policies is shown does not tell whether one exists.
        retype_impact
            What other repositories use the columns the write retypes for, as stored: the guard
            records it on the task run with the schema change (#446).
        files_read
            The files the write's run read, recorded with its snapshot; nothing when no snapshot
            was committed. A committed `REPLACE` first deletes the table's earlier record, sent
            or not: none of the old files' rows remain (#344).
        """
        stored = tuple(warning.to_json() for warning in policy_warnings)
        AuditService(self._session).record(
            p.id,
            AuditEventType.TABLE_WRITE,
            securable=securable,
            detail={
                "mode": mode.value,
                "target": ref.dotted(),
                "snapshot_id": result.snapshot_id,
                "rows": result.rows,
                "files": result.files,
                "watermark": watermark,
                "schema_diff": None
                if result.schema_diff.is_empty()
                else result.schema_diff.to_json(),
                "run_id": None if query_run_id is None else str(query_run_id),
                "principal": p.name,
                **({"broken_policies": list(stored)} if stored else {}),
                **(detail or {}),
            },
        )
        if result.snapshot_id is not None:
            self._add_lineage_edges(
                environment_id=environment_id,
                sources=sources,
                target_id=result.table_id,
                target_name=ref.dotted(),
                target_snapshot_id=result.snapshot_id,
                query_run_id=query_run_id,
                connections=self._connection_sources(p, environment_id),
            )
            if mode is WriteMode.REPLACE:
                forget_table_files_read(self._session, result.table_id)
            if files_read is not None:
                record_files_read(self._session, result.table_id, result.snapshot_id, files_read)
        self._guard.note_result(
            ref.environment,
            table_target(ref),
            rows=result.rows,
            snapshot_id=result.snapshot_id,
            table_id=result.table_id,
            snapshot_before=snapshot_before,
            publishes=publishes,
        )
        if columns_changed:
            self._guard.note_schema_change(
                ref.environment,
                table_target(ref),
                table=ref.dotted(),
                policies=stored,
                impact=retype_impact,
            )

    def _connection_sources(
        self, p: PrincipalRef, environment_id: uuid.UUID
    ) -> list[ConnectionSource]:
        """Find the connections a write by `p` records as lineage sources.

        Parameters
        ----------
        p
            The acting principal; only a token bound to a task attempt names any.
        environment_id
            The target's environment.

        Returns
        -------
        list of ConnectionSource
            See `lakana_core.catalog.connection_lineage.connection_sources`.
        """
        return connection_sources(self._session, p, environment_id)

    def _add_lineage_edges(
        self,
        *,
        environment_id: uuid.UUID,
        sources: Sequence[LineageSource],
        target_id: uuid.UUID,
        target_name: str,
        target_snapshot_id: int | None,
        query_run_id: uuid.UUID | None,
        connections: Sequence[ConnectionSource] = (),
    ) -> None:
        """Add one lineage edge per source to the session, uncommitted.

        Parameters
        ----------
        environment_id
            The environment both ends live in.
        sources
            The source tables.
        target_id
            The target's id.
        target_name
            The target's dotted name.
        target_snapshot_id
            The target's new snapshot, or `None` for a view.
        query_run_id
            The run writing, if any.
        connections
            The connections the writing task's asset declares (`_connection_sources`), one
            edge each; never from request input.
        """
        now = datetime.now(UTC)
        self._session.add_all(
            connection_edges(
                connections,
                environment_id=environment_id,
                target_id=target_id,
                target_name=target_name,
                target_snapshot_id=target_snapshot_id,
                query_run_id=query_run_id,
                created_at=now,
            )
        )
        for source in sources:
            self._session.add(
                LineageEdge(
                    id=uuid.uuid4(),
                    environment_id=environment_id,
                    source_table_id=source.table_id,
                    source_name=source.name,
                    source_snapshot_id=source.snapshot_id,
                    target_table_id=target_id,
                    target_name=target_name,
                    target_snapshot_id=target_snapshot_id,
                    query_run_id=query_run_id,
                    created_at=now,
                )
            )

    def _commit_landed(
        self, ref: TableRef, *, table_id: uuid.UUID, snapshot_id: int | None, new_table: bool
    ) -> bool:
        """Say whether a write's commit reached the database, from the table's own state.

        The question is asked fresh: the session was rolled back, so this starts a new
        transaction and reads the stored columns of the `tables` row (never the ORM objects the
        failed attempt left in the session), then the metadata file the pointer names. A write
        that created the table landed if its row exists. Any other landed if the current
        metadata lists the snapshot the write produced (a later commit by someone else does not
        hide it: the snapshot stays in the list).

        The pointer is read with a locking read (`FOR SHARE`) on Postgres, bounded by
        `LOCK_TIMEOUT_SECONDS`. A plain read cannot see a backend that is still inside its
        `COMMIT`: a commit that was sent, answered with an error to the client, and is applied by
        the server only after the plain read would be judged "not landed", its files deleted, and
        then it lands. The transaction that moves the pointer holds the row's lock from its
        `UPDATE` until it ends, so the locking read waits for it and then reads the final row.
        On SQLite a commit is synchronous and the clause does nothing. A wait that times out
        raises (the caller treats it as "unknown"), it never answers "not landed". A new table
        has no row to lock until it is committed; the caller does not delete its files when the
        failure came from the commit.

        Whatever happens, no transaction is left open on the session.

        Parameters
        ----------
        ref
            The table, for the storage to read the metadata from.
        table_id
            The table's id (the new id for a create).
        snapshot_id
            The snapshot the write produced; `None` when it produced none.
        new_table
            Whether the write created the table.

        Returns
        -------
        bool
            `True` if the write is committed, `False` if it is not.
        """
        try:
            resolved = self._storage.for_environment(ref.environment)
            if self._session.get_bind().dialect.name == "postgresql":
                self._session.execute(
                    text(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT_SECONDS}s'")  # nosec B608
                )
            location = self._session.execute(
                select(Table.metadata_location)
                .where(Table.id == table_id)
                .with_for_update(read=True)
            ).scalar_one_or_none()
            self._session.rollback()  # release the lock before any file is read
            if new_table:
                return location is not None
            if location is None or snapshot_id is None:
                return False
            return read_metadata(resolved.file_io, location).snapshot_by_id(snapshot_id) is not None
        finally:
            self._session.rollback()

    def _settle_failed_write(
        self,
        exc: Exception,
        ref: TableRef,
        *,
        table_id: uuid.UUID,
        snapshot_id: int | None,
        new_table: bool,
        commit_sent: bool,
        clean_up: Callable[[], None],
    ) -> bool:
        """Decide, after a write raised, whether its files may be deleted, and delete them if so.

        The database may have applied the commit and failed only on the way back (a connection
        that dropped after the `COMMIT`, a failure in code after `session.commit()` returned).
        The table's new snapshot then names the write's files, and deleting them breaks the
        table. So the session is rolled back first and, when the commit may have been sent, the
        table is read again (`_commit_landed`) before anything is deleted:

        - landed: every file is kept and the caller reports the write as committed;
        - not landed: `clean_up` runs, as it always did, except for a create whose failure came
          from the commit itself: nothing can show a table that is still inside its commit, so
          its files are kept and the outcome is unknown;
        - the check itself fails or times out (the database is unreachable): every file is kept
          and `WriteOutcomeUnknownError` says so. An orphan is harmless, a deleted live file is
          not. `lakana table maintain` removes the orphans of a write into an existing table;
          a create in doubt keeps its claim `CLAIMED`, and the location sweep
          (`lakana_core.catalog.location_sweep`) removes its files once it has proven, under the
          claim's lock, that the commit did not land.

        A `LakanaError` is raised before the commit by construction (a conflict, a refusal, a
        validation), and so is any exception when `commit_sent` is false: those need no check,
        the files are deleted and the caller re-raises. A write that produced no snapshot (an
        append of no rows) wrote no file a snapshot could name and is treated the same.

        Parameters
        ----------
        exc
            What the write raised.
        ref
            The table.
        table_id
            The table's id (the new id for a create).
        snapshot_id
            The snapshot the write produced, or `None`.
        new_table
            Whether the write created the table.
        commit_sent
            Whether the write reached the point where its `COMMIT` was sent.
        clean_up
            Deletes the files the write wrote.

        Returns
        -------
        bool
            `True` if the write turned out to be committed (the caller returns its result),
            `False` if the files were deleted (the caller re-raises `exc`).

        Raises
        ------
        WriteOutcomeUnknownError
            If the table could not be read to tell, or a create failed inside its commit and
            is not visible; nothing was deleted.
        """
        self._rollback_quietly()
        if (
            isinstance(exc, LakanaError)
            or not commit_sent
            or (snapshot_id is None and not new_table)
        ):
            clean_up()
            return False
        try:
            landed = self._commit_landed(
                ref, table_id=table_id, snapshot_id=snapshot_id, new_table=new_table
            )
        except Exception as check:
            logger.warning(
                "A write to a table failed (%s) and the table could not be read to tell whether "
                "it was committed (%s); its files were kept.",
                type(exc).__name__,
                type(check).__name__,
            )
            self._rollback_quietly()
            raise WriteOutcomeUnknownError(self._unknown_message(ref, new_table)) from exc
        if landed:
            logger.warning(
                "A write to a table was committed although it raised (%s); its files were kept "
                "and the write is reported as committed.",
                type(exc).__name__,
            )
            return True
        if new_table:
            logger.warning(
                "A create failed inside its commit (%s) and the table is not visible; its files "
                "were kept.",
                type(exc).__name__,
            )
            raise WriteOutcomeUnknownError(self._unknown_message(ref, new_table)) from exc
        clean_up()
        return False

    def _release_location(self, prepared: _PreparedTable) -> None:
        """Remove what a create known not to have committed wrote: claim first, files, record.

        The claim is made `ABANDONED` (`release_claim`) before a file is deleted, and the record
        is deleted only once every file is gone (`forget_location`), so a deletion that fails
        leaves the record to the sweep, never a directory without one. A record that says the
        location is in use keeps every file. Every failure is logged by its exception class
        alone and swallowed, so it never replaces the caller's real error; the claim then stays
        and the sweep decides.

        Parameters
        ----------
        prepared
            The failed create.
        """
        try:
            deletable = release_claim(self._session, prepared.location)
        except Exception as exc:
            self._rollback_quietly()
            logger.warning(
                "The claim of a failed create could not be released (%s); its files were kept "
                "for the clean-up.",
                type(exc).__name__,
            )
            return
        if not deletable:
            logger.warning("A failed create's location is recorded as in use; its files were kept.")
            return
        if not cleanup_location(prepared.resolved, prepared.location):
            return
        try:
            forget_location(self._session, prepared.location)
        except Exception as exc:
            self._rollback_quietly()
            logger.warning(
                "The record of a failed create could not be removed (%s); the clean-up removes it.",
                type(exc).__name__,
            )

    @staticmethod
    def _unknown_message(ref: TableRef, new_table: bool) -> str:
        """Build the text of `WriteOutcomeUnknownError`.

        Parameters
        ----------
        ref
            The table.
        new_table
            Whether the write was a create.

        Returns
        -------
        str
            The message; it says what stays behind and what removes it.
        """
        return WRITE_OUTCOME_UNKNOWN_MESSAGE.format(
            table=ref.dotted(),
            count_word=command_word(
                f"SELECT count(*) FROM {quote_table(ref.dotted())}"  # nosec B608: text to paste
            ),
            leftovers=(
                "They stay in the environment's storage until the worker's clean-up has proven "
                "that the commit did not land: it removes them then, and keeps them if the table "
                "turns out to exist. Creating the table again is safe."
                if new_table
                else "Files of a write that was not committed are removed by "
                "'lakana table maintain'."
            ),
        )

    def _rollback_quietly(self) -> None:
        """Roll the session back after a failed write, never masking the real error.

        A rollback can itself fail (the same lost connection that failed
        the write); that failure is logged by exception class alone.
        """
        try:
            self._session.rollback()
        except Exception as exc:
            logger.warning(
                "Failed to roll back the session after a failed write: %s", type(exc).__name__
            )

    def drop_table(
        self, p: PrincipalRef, ref: TableRef, *, purge: bool = False, include_views: bool = True
    ) -> None:
        """Remove a table from the catalog; a managed table's files follow after the undo period.

        Every active grant, row filter, and column mask bound to this
        table's id is soft-revoked first, in the same transaction
        — otherwise a table later re-created at the same location or
        under the same name would silently inherit the old table's grants
        and policies.

        A managed table's location record becomes its tombstone in the same transaction
        (`lakana_core.catalog.tombstones.tombstone`): `DROPPED`, with the row's snapshot, the
        policies revoked here and ``purge_after`` (now plus the undo period). Its files stay
        until then, so `undrop_table` can restore it, and the location sweep deletes them once
        ``purge_after`` has passed. An external table, a view, and a managed table without a
        location record of its own keep their files. One `TABLE_DROPPED` audit event records
        the drop.

        Parameters
        ----------
        p
            The acting principal.
        ref
            The table reference.
        purge
            When True, the files are due at once: the next sweep deletes them, and the table
            cannot be restored. When False, they wait for the undo period.
        include_views
            `False` refuses to drop a view (`NotFoundError`), for the
            Iceberg REST surface, which does not expose views: without this, `DELETE`
            disagreed with `HEAD`, which already reports a view absent.
            `table delete` (drops either kind) keeps the default
            `True`.

        Raises
        ------
        NotFoundError
            If the table does not exist, or `include_views` is `False` and
            it is a view or an artifact.
        ValidationError
            If it is an artifact: those are dropped with `lakana artifact
            delete`, which also deletes the bytes.
        ConflictError
            If a deployed project builds the table or view (the declaration and the row are
            of the same kind): only git may remove it
            (`lakana_core.catalog.git_owned.GIT_OWNED_DROP`, or `GIT_OWNED_HIDDEN` to a
            caller who may not read it). `purge` and break-glass do not get past this.
        PermissionDenied
            If the principal may not drop this table, or a row filter or column mask on it
            applies to the principal and it is not an instance administrator.
        StepUpRequired
            If a browser session's last passkey touch is older than 15 minutes, with or without
            `purge`; a token never is asked. Checked before anything else is read.
        """
        self._authz.authorize(
            p, Action.DROP_TABLE, Securable.table_scope(ref.environment, ref.namespace, ref.name)
        )
        require_step_up(p)
        self._guard.check(p, ref.environment, WriteOperation.DROP_TABLE, table_target(ref))
        ns, row = self._find_table(ref)
        if row.table_type is TableType.ARTIFACT:
            if not include_views:
                raise NotFoundError(_not_exposed_artifact_message(ref.dotted()))
            raise ValidationError(
                f"{ref.dotted()} is an artifact; drop it with `lakana artifact delete "
                f"{command_word(ref.dotted())}`, which also deletes its versions' bytes."
            )
        if not include_views and row.table_type is TableType.VIEW:
            raise NotFoundError(
                f"{ref.dotted()} is a view; views are not exposed over the Iceberg REST catalog."
            )
        refuse_owned_drop(self._session, self._authz, p, ref, ns.environment_id, row.kind)
        row = self._lock_table_row(ref, row.id)
        refuse_dropping_own_policy(self._session, self._authz, p, ref, row.id)
        now = db_now(self._session)
        _, revoked = drop_row(
            self._session,
            p,
            ref,
            row,
            now=now,
            purge_after=now if purge else now + timedelta(days=self._undo_days),
            reason="purge" if purge else "user",
        )
        refuse_dropping_own_policy(self._session, self._authz, p, ref, revoked)
        self._guard.record_pending()
        self._session.commit()

    def _lock_table_row(self, ref: TableRef, table_id: uuid.UUID) -> Table:
        """Take a table row's lock for the rest of the transaction and read it again.

        A no-op `UPDATE` (a row lock on Postgres, the write lock on SQLite), so a commit that
        lands between the lookup and the drop is in the row the drop's snapshot records, not
        lost to it.

        Parameters
        ----------
        ref
            The table, for the error.
        table_id
            Its id.

        Returns
        -------
        Table
            The row as it is now.

        Raises
        ------
        NotFoundError
            If the row is gone (dropped at the same moment).
        """
        row = lock_row(self._session, Table, table_id)
        if row is None:
            raise NotFoundError(
                f"Table '{shown(ref.name)}' not found in {shown(str(ref.namespace))}."
            )
        return row

    def undrop_table(
        self, p: PrincipalRef, ref: TableRef, *, new_name: str | None = None
    ) -> LoadedTable:
        """Restore a dropped table within its undo period: the same table, as it was.

        The newest tombstone of `ref`'s name in its namespace is restored, in one transaction,
        under the tombstone's lock (the lock the location sweep takes before each step of a
        purge): the row with the same id and the same metadata location, its column
        descriptions and indexed columns, the location record back to `LIVE`, and exactly the
        grants, row filters and column masks the drop revoked, as they were. A policy revoked
        before the drop stays revoked. One `TABLE_UNDROPPED` audit event lists what came back.
        A second tombstone of the same name is restored by a second call, under another name.

        Needs `DROP_TABLE` on the namespace and `CREATE_TABLE` on the name it comes back under,
        and passes the protected-environment guard as a create does.

        Parameters
        ----------
        p
            The acting principal.
        ref
            The dropped table, by the name it had.
        new_name
            Restore it under this name in the same namespace instead.

        Returns
        -------
        LoadedTable
            The restored table.

        Raises
        ------
        ValidationError
            If `new_name` is not a valid table name, or the table's own name, given by an
            earlier release, is none: then it comes back only under a new one.
        PermissionDenied
            Without either right, or in a protected environment outside a run without a
            break-glass reason.
        NotFoundError
            If no dropped table of that name can be restored, or its namespace is gone.
        AlreadyExistsError
            If a table of the name exists now (`NAME_TAKEN_MESSAGE` names `--as`).
        ConflictError
            If the undo period has ended or the purge has started, the table's metadata file is
            gone, a deployed project now declares the name as an artifact, or `new_name` is a
            name it declares, whatever as (`lakana_core.catalog.git_owned.undrop_refusal`; the
            table's own name declared as a table or view is restored), or the write failed
            for another reason (the namespace dropped at the same moment).
        """
        target = ref if new_name is None else replace(ref, name=new_name)
        if new_name is not None:
            validate_path_component(new_name, what="Table name")
            check_new_table_name(new_name)
        else:
            try:
                validate_path_component(ref.name, what="Table name")
                check_new_name(ref.name, what="Table name")
            except ValidationError as refused:
                raise ValidationError(f"{refused} {RESTORE_UNDER_A_NEW_NAME}") from None
        self._authz.authorize(
            p, Action.DROP_TABLE, Securable.namespace_scope(ref.environment, ref.namespace)
        )
        self._authz.authorize(
            p,
            Action.CREATE_TABLE,
            Securable.table_scope(target.environment, target.namespace, target.name),
        )
        self._guard.check(p, ref.environment, WriteOperation.CREATE_TABLE, table_target(target))
        env = self._find_environment(ref.environment)
        if not lock_live_environment(self._session, env.id):
            self._session.rollback()
            raise NotFoundError(f"No environment named {ref.environment!r}.")
        record_id = find_tombstone(self._session, env.id, ref.namespace, ref.name)
        record = None if record_id is None else lock_location(self._session, record_id)
        snapshot = None if record is None else record.dropped_table
        if record is None or record.state is not TableLocationState.DROPPED or not snapshot:
            self._session.rollback()
            raise NotFoundError(
                fill_message(
                    NO_TOMBSTONE_MESSAGE, name=shown(ref.name), namespace=shown(str(ref.namespace))
                )
            )
        if record.purge_started_at is not None:
            self._session.rollback()
            raise ConflictError(PURGE_STARTED_MESSAGE.format(table=shown(ref.dotted())))
        assert record.purge_after is not None and record.dropped_at is not None  # nosec B101
        if db_now(self._session) >= record.purge_after:
            purge_after = record.purge_after.isoformat(timespec="seconds")
            self._session.rollback()
            raise ConflictError(
                PERIOD_PASSED_MESSAGE.format(table=shown(ref.dotted()), purge_after=purge_after)
            )
        namespace = self._lookup_namespace(env, ref.namespace)
        if namespace is None:
            self._session.rollback()
            raise NotFoundError(
                fill_message(
                    NAMESPACE_GONE_MESSAGE,
                    table=shown(ref.dotted()),
                    namespace=shown(str(ref.namespace)),
                )
            )
        taken = self._lookup_table(namespace, target.name)
        if taken is not None:
            holder = taken.table_type
            self._session.rollback()
            raise AlreadyExistsError(self._undrop_taken_message(ref, target, holder))
        refusal = undrop_refusal(
            self._session,
            self._authz,
            p,
            target,
            env.id,
            renamed=new_name is not None,
            kind=str(snapshot["row"]["table_type"]),
        )
        if refusal is not None:
            self._session.rollback()
            raise refusal
        if not self._metadata_file_exists(ref.environment, snapshot["row"]["metadata_location"]):
            self._session.rollback()
            raise ConflictError(FILES_GONE_MESSAGE.format(table=shown(ref.dotted())))
        namespace_id = namespace.id
        now = db_now(self._session)
        try:
            row = restore_table(
                self._session, snapshot, namespace_id=namespace_id, name=target.name
            )
            retention_cleared = refresh_restored(row, p.id, now)
            skipped: list[dict[str, str]] = []
            restored = restore_policies(
                self._session,
                record,
                table_id=row.id,
                namespace=target.namespace.joined(),
                name=target.name,
                skipped=skipped,
            )
            AuditService(self._session).record(
                p.id,
                AuditEventType.TABLE_UNDROPPED,
                securable=Securable.table_scope(target.environment, target.namespace, target.name),
                detail={
                    "table_id": str(row.id),
                    "name": target.name,
                    "dropped_name": ref.name,
                    "dropped_at": record.dropped_at.isoformat(),
                    "restored_policies": restored,
                    "retention_cleared": retention_cleared,
                    **({"skipped_grants": skipped} if skipped else {}),
                },
            )
            revive(record)
            self._guard.record_pending()
            self._session.commit()
        except IntegrityError as exc:
            self._session.rollback()
            holder = self._session.scalar(
                select(Table.table_type).where(
                    Table.namespace_id == namespace_id, Table.name == target.name
                )
            )
            if holder is not None:
                raise AlreadyExistsError(self._undrop_taken_message(ref, target, holder)) from exc
            logger.warning(
                "An undrop failed on an integrity error that is not a name clash: %s",
                type(exc).__name__,
            )
            raise ConflictError(
                f"Could not restore {shown(ref.dotted())}: the write failed for a reason other "
                "than a name collision. Check that the namespace still exists, then try again."
            ) from exc
        return self._to_loaded_table(target, row)

    def _metadata_file_exists(self, environment: str, metadata_location: str) -> bool:
        """Say whether a dropped table's metadata file is still in storage.

        The tombstone's lock keeps the sweep from starting a purge meanwhile; this guards the
        undrop against files deleted by anything else, so it never commits a row that points
        at nothing.

        Parameters
        ----------
        environment
            The environment.
        metadata_location
            The snapshot's metadata location; a tombstone is only written for a table that has
            one.

        Returns
        -------
        bool
            Whether the file exists.
        """
        resolved = self._storage.for_environment(environment)
        return bool(resolved.file_io.new_input(metadata_location).exists())

    @staticmethod
    def _undrop_taken_message(ref: TableRef, target: TableRef, holder: TableType) -> str:
        """Word the refusal of an undrop whose name is taken.

        Parameters
        ----------
        ref
            The dropped table.
        target
            Where it was to come back.
        holder
            The type of the row that holds the name.

        Returns
        -------
        str
            `NAME_TAKEN_MESSAGE`, filled in.
        """
        return fill_message(
            NAME_TAKEN_MESSAGE,
            table=shown(ref.dotted()),
            name=shown(target.name),
            namespace=shown(str(target.namespace)),
            holder=name_holder(holder),
        )

    def list_dropped_tables(
        self,
        p: PrincipalRef,
        environment: str,
        namespace: NamespacePath,
        *,
        limit: int = LIST_LIMIT_DEFAULT,
        cursor: str | None = None,
        sort: str | None = None,
        order: str | None = None,
    ) -> Page[DroppedTable]:
        """List one page of the dropped tables of a namespace whose files are not deleted yet.

        Parameters
        ----------
        p
            The acting principal.
        environment
            Environment name.
        namespace
            The namespace the tables were dropped from.
        limit
            Most tables returned (1 to `LIST_LIMIT_MAX`).
        cursor
            The `next_cursor` of the previous page.
        sort
            What the list is sorted by: ``dropped`` (the default), ``name`` or ``purge``.
        order
            ``asc`` or ``desc``; by default ``desc`` for ``dropped``, ``asc`` for the others.

        Returns
        -------
        Page of DroppedTable
            Newest drop first (or in the sort asked for), each with its purge date and whether
            it can still be restored. One the caller may not read by its name (a token narrowed
            to some tables) is left out, as the table list leaves out a table.

        Raises
        ------
        NotFoundError
            If the environment or namespace does not exist.
        PermissionDenied
            If the principal may not read this namespace (the rule of `list_tables`).
        ValidationError
            If `sort` or `order` is unknown, `limit` is out of range, or `cursor` is not one this
            list issued in this order.
        """
        self._authz.authorize(
            p, Action.READ_TABLE, Securable.namespace_scope(environment, namespace)
        )
        chosen = parse_sort(sort, order, DROPPED_SORTS, "dropped")
        env = self._find_environment(environment)
        self._find_namespace(env, namespace)
        dropped = list_tombstones(self._session, env.id, namespace, now=db_now(self._session))
        readable = [
            entry
            for entry in dropped
            if self.can_read_table(p, TableRef(environment, namespace, entry.name))
        ]
        page = page_sorted_in_python(
            readable,
            kind="namespace_dropped_tables",
            sort=chosen,
            default=ListSort("dropped", descending=True),
            keys=_DROPPED_KEYS,
            limit=limit,
            cursor=cursor,
        )
        return Page(self._with_undrop(p, environment, page.items), page.next_cursor)

    def list_environment_dropped_tables(
        self,
        p: PrincipalRef,
        environment: str,
        *,
        limit: int = LIST_LIMIT_DEFAULT,
        cursor: str | None = None,
        sort: str | None = None,
        order: str | None = None,
    ) -> Page[DroppedTable]:
        """List the dropped tables of every namespace of an environment, newest drop first.

        Parameters
        ----------
        p
            The acting principal.
        environment
            Environment name.
        limit
            The page size, 1 to 1,000.
        cursor
            The `next_cursor` of the previous page; send the same sort with every page.
        sort
            What the list is sorted by: ``dropped`` (the default), ``name`` (the table's name in
            any letter case, then its namespace) or ``purge`` (when its files are deleted).
        order
            ``asc`` or ``desc``; by default ``desc`` for ``dropped``, ``asc`` for the others.

        Returns
        -------
        Page of DroppedTable
            Each with its namespace, purge date and whether it can still be restored. A table
            the caller may not read by its name is left out before the cursor applies, so a
            forged cursor reveals nothing more.

        Raises
        ------
        NotFoundError
            If the environment does not exist.
        PermissionDenied
            Without `READ_ENVIRONMENT` on it.
        ValidationError
            If `limit` is out of range, `sort` or `order` is unknown, or `cursor` is not one
            this list issued in this sort.
        """
        self._authz.authorize(p, Action.READ_ENVIRONMENT, Securable.environment_scope(environment))
        chosen = parse_sort(sort, order, DROPPED_SORTS, "dropped")
        env = self._find_environment(environment)
        dropped = list_environment_tombstones(self._session, env.id, now=db_now(self._session))
        readable = [
            entry
            for entry in dropped
            if self.can_read_table(p, TableRef(environment, entry.namespace, entry.name))
        ]
        page = page_sorted_in_python(
            readable,
            kind="dropped_tables",
            sort=chosen,
            default=ListSort("dropped", descending=True),
            keys=_DROPPED_KEYS,
            limit=limit,
            cursor=cursor,
        )
        return Page(self._with_undrop(p, environment, page.items), page.next_cursor)

    def _with_undrop(
        self, p: PrincipalRef, environment: str, dropped: Sequence[DroppedTable]
    ) -> list[DroppedTable]:
        """Fill each dropped table's `actions` for its reader, in one batch.

        Parameters
        ----------
        p
            The reader.
        environment
            Their environment.
        dropped
            The dropped tables the reader may read.

        Returns
        -------
        list of DroppedTable
            The same tables, each with its `actions`.
        """
        refs = [TableRef(environment, d.namespace, d.name) for d in dropped]
        return [
            replace(d, actions=actions)
            for d, actions in zip(dropped, dropped_actions_each(self._authz, p, refs), strict=True)
        ]

    def rename_table(self, p: PrincipalRef, source: TableRef, destination: TableRef) -> LoadedTable:
        """Move a table to a new namespace or name, for the Iceberg REST catalog.

        The checks and the change are `_move_table`'s; a view is refused, since the Iceberg
        REST catalog exposes tables only.

        Parameters
        ----------
        p
            The acting principal.
        source
            The table to move.
        destination
            Where to move it.

        Returns
        -------
        LoadedTable
            The table at its new reference.
        """
        row = self._move_table(p, source, destination, include_views=False)
        return self._to_loaded_table(destination, row)

    def rename_in_place(self, p: PrincipalRef, source: TableRef, new_name: str) -> TableRef:
        """Give a table, view or external table a new name in its own namespace.

        The platform API's rename (`lakana table rename`). The checks and the change are
        `_move_table`'s.

        Parameters
        ----------
        p
            The acting principal.
        source
            The table to rename.
        new_name
            The new name, which follows the rules of a new name.

        Returns
        -------
        TableRef
            The table's new reference.
        """
        destination = TableRef(source.environment, source.namespace, new_name)
        self._move_table(p, source, destination, include_views=True)
        return destination

    def _move_table(
        self,
        p: PrincipalRef,
        source: TableRef,
        destination: TableRef,
        *,
        include_views: bool,
    ) -> Table:
        """Move a table to a new namespace or name.

        Authorization is checked against **both** securables before
        anything is looked up or mutated: `DROP_TABLE` on the source and
        `CREATE_TABLE` on the destination. Authorizing only the source
        would let a principal move a table into a namespace they cannot
        write to; only the destination would let them move it out of one
        they cannot drop from. This holds even when source and destination
        name the same namespace — that degenerate case is not
        special-cased.

        The metadata location is unchanged: a rename is a catalog operation
        and does not move data.

        Every grant, row filter, and column mask bound to this table's id
        keeps that binding and so keeps applying at the new
        name; only their display-only `namespace`/`table` columns are
        updated here, in the same transaction, so they stay accurate for
        anyone reading them directly rather than through the id. One `TABLE_RENAMED` audit
        event records both dotted names, in the same transaction.

        Parameters
        ----------
        p
            The acting principal.
        source
            The table to move.
        destination
            Where to move it.
        include_views
            Rename a view too; the Iceberg REST catalog, which exposes tables only, leaves it
            `False`.

        Returns
        -------
        Table
            The moved row.

        Raises
        ------
        ValidationError
            If source and destination are in different environments, or the
            destination name contains a ``.``.
        NotFoundError
            If the source table or the destination namespace does not
            exist, or the source is a view (unless `include_views`) or an artifact (an
            artifact is never renamed on its own).
        AlreadyExistsError
            If a table, view or artifact already exists at the destination,
            also when another writer took the name at the same moment; for an
            artifact the message says so and names how to drop it.
        ConflictError
            If a deployed project builds the source (moving it away would take it from the
            project's name, `GIT_OWNED_RENAME`) or declares the destination
            (`GIT_OWNED_CREATE`); see `lakana_core.catalog.git_owned`.
            If the write failed for another reason, such as the destination
            namespace being dropped at the same moment.
        PermissionDenied
            If the principal may not drop the source or create the
            destination.
        """
        validate_path_component(destination.name, what="Table name")
        check_new_table_name(destination.name)
        self._authz.authorize(
            p,
            Action.DROP_TABLE,
            Securable.table_scope(source.environment, source.namespace, source.name),
        )
        self._authz.authorize(
            p,
            Action.CREATE_TABLE,
            Securable.table_scope(destination.environment, destination.namespace, destination.name),
        )
        self._guard.check(p, source.environment, WriteOperation.RENAME_TABLE, table_target(source))
        if source.environment != destination.environment:
            raise ValidationError(
                "A table cannot be renamed across environments "
                f"({source.environment!r} to {destination.environment!r})."
            )
        source_ns, row = self._find_table(source)
        if row.table_type is TableType.VIEW and not include_views:
            raise NotFoundError(f"{source.dotted()} is a view; views can't be renamed here.")
        if row.table_type is TableType.ARTIFACT:
            raise NotFoundError(f"{source.dotted()} is an artifact; artifacts can't be renamed.")
        refuse_owned_drop(
            self._session, self._authz, p, source, source_ns.environment_id, row.kind, rename=True
        )
        env = self._find_environment(destination.environment)
        target_ns = self._find_namespace(env, destination.namespace)
        taken = self._lookup_table(target_ns, destination.name)
        if taken is not None:
            raise AlreadyExistsError(
                _name_taken_message(taken, destination.name, destination.namespace)
            )
        refuse_declared_name(self._session, self._authz, p, destination, env.id)
        target_namespace_id = target_ns.id
        row.namespace_id = target_namespace_id
        row.name = destination.name
        destination_namespace = destination.namespace.joined()
        try:
            for bound in (Grant, RowFilter, ColumnMask):
                self._session.execute(
                    update(bound)
                    .where(bound.table_id == row.id)
                    .values(namespace=destination_namespace, table=destination.name)
                )
            AuditService(self._session).record(
                p.id,
                AuditEventType.TABLE_RENAMED,
                securable=Securable.table_scope(
                    destination.environment, destination.namespace, destination.name
                ),
                detail={"table": source.dotted(), "renamed_to": destination.dotted()},
            )
            self._guard.record_pending()
            self._session.commit()
        except IntegrityError as exc:
            self._session.rollback()
            # Another writer took the name between the check above and this write (the
            # unique constraint arbitrates), or the namespace was dropped: the same two
            # readings `create_table` makes of its own IntegrityError.
            conflicting = self._session.execute(
                select(Table).where(
                    Table.namespace_id == target_namespace_id, Table.name == destination.name
                )
            ).scalar_one_or_none()
            if conflicting is not None:
                raise AlreadyExistsError(
                    _name_taken_message(conflicting, destination.name, destination.namespace)
                ) from exc
            logger.warning(
                "A table rename failed on an integrity error that is not a name clash: %s",
                type(exc).__name__,
            )
            raise ConflictError(
                f"Could not rename table {source.name!r} to {destination.name!r} in "
                f"{destination.namespace}: the write failed for a reason other than a name "
                "collision. Check that the namespace still exists, then try again."
            ) from exc
        return row

    def table_exists(self, p: PrincipalRef, ref: TableRef) -> bool:
        """Report whether a table exists.

        Parameters
        ----------
        p
            The acting principal.
        ref
            The table reference.

        Returns
        -------
        bool
            True when the table exists. A view or an artifact is reported as
            absent: this backs the Iceberg REST `HEAD`, which exposes neither.

        Raises
        ------
        NotFoundError
            If the environment or namespace does not exist.
        PermissionDenied
            If the principal may not read this table.
        """
        self._authz.authorize(
            p, Action.READ_TABLE, Securable.table_scope(ref.environment, ref.namespace, ref.name)
        )
        env = self._find_environment(ref.environment)
        ns = self._find_namespace(env, ref.namespace)
        row = self._lookup_table(ns, ref.name)
        return row is not None and row.table_type not in (TableType.VIEW, TableType.ARTIFACT)

    def list_tables(
        self,
        p: PrincipalRef,
        environment: str,
        namespace: NamespacePath,
        *,
        include_views: bool = True,
    ) -> list[TableRef]:
        """List the tables in a namespace.

        Parameters
        ----------
        p
            The acting principal.
        environment
            Environment name.
        namespace
            The namespace to list.
        include_views
            `False` leaves views and artifacts out, for the Iceberg REST
            surface.

        Returns
        -------
        list of TableRef
            References to the namespace's tables, ordered by name.

        Raises
        ------
        NotFoundError
            If the environment or namespace does not exist.
        PermissionDenied
            If the principal may not read this namespace.
        """
        self._authz.authorize(
            p, Action.READ_TABLE, Securable.namespace_scope(environment, namespace)
        )
        env = self._find_environment(environment, p)
        ns = self._find_namespace(env, namespace)
        query = select(Table.name).where(Table.namespace_id == ns.id)
        if not include_views:
            query = query.where(Table.table_type.not_in([TableType.VIEW, TableType.ARTIFACT]))
        names = self._session.execute(query.order_by(Table.name)).scalars().all()
        return [TableRef(environment=environment, namespace=namespace, name=name) for name in names]

    def list_table_page(
        self,
        p: PrincipalRef,
        environment: str,
        namespace: NamespacePath,
        *,
        model_kind: str | None = None,
        limit: int = LIST_LIMIT_DEFAULT,
        cursor: str | None = None,
    ) -> Page[TableRef]:
        """List one page of the tables of a namespace that the caller may read, by name.

        Only names are read, so the caller describes the tables of the page and no others. A
        table the caller may not read is left out before the page is cut: a page is short only
        when it is the last, and its cursor says that a table the caller may read follows.

        Parameters
        ----------
        p
            The acting principal.
        environment
            Environment name.
        namespace
            Namespace to list.
        model_kind
            Only tables whose asset header declares this kind.
        limit
            Most tables returned (1 to `LIST_LIMIT_MAX`).
        cursor
            The `next_cursor` of the previous page.

        Returns
        -------
        Page of TableRef
            The tables of the page. `ValidationError` for a `model_kind` no header can declare, a
            `limit` out of range or a cursor this list did not issue; `NotFoundError` and
            `PermissionDenied` as `list_tables`.
        """
        self._authz.authorize(
            p, Action.READ_TABLE, Securable.namespace_scope(environment, namespace)
        )
        check_list_limit(limit)
        ns = self._find_namespace(self._find_environment(environment, p), namespace)
        query = select(Table.name).where(Table.namespace_id == ns.id)
        if model_kind is not None:
            require_model_kind(model_kind)
            query = query.where(Table.model_kind == model_kind)
        after = (
            None
            if cursor is None
            else decode_key_cursor("tables", cursor, nul=stores_nul(self._session))
        )
        readable: list[TableRef] = []
        while len(readable) <= limit:
            rows = query if after is None else query.where(Table.name > after)
            names = self._session.scalars(rows.order_by(Table.name).limit(_NAMES_AT_ONCE)).all()
            refs = [TableRef(environment, namespace, name) for name in names]
            allowed = permits_each(
                self._authz,
                p,
                [
                    (Action.READ_TABLE, Securable.table_scope(environment, namespace, ref.name))
                    for ref in refs
                ],
            )
            readable += [ref for ref, ok in zip(refs, allowed, strict=True) if ok]
            if len(names) < _NAMES_AT_ONCE:
                break
            after = names[-1]
        page = readable[:limit]
        more = len(readable) > limit
        return Page(page, encode_key_cursor("tables", page[-1].name) if more else None)


@contextlib.contextmanager
def holding_commits(catalog: CatalogService, hold: Callable[[], None]) -> Generator[None]:
    """Have the writes inside the block ask once more, in their transaction, before they commit.

    Parameters
    ----------
    catalog
        Whose writes they are.
    hold
        Called last before the commit, after every check; it raises to refuse the write, whose
        files are then deleted.

    Yields
    ------
    None
        While `hold` is asked.
    """
    catalog._guard.hold = hold
    try:
        yield
    finally:
        catalog._guard.hold = None
