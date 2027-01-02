"""The `tables` resource: `Client.tables`.

A table is addressed as a dot-joined `"namespace.table"` string, such as
`"bronze.sales"` or `"gold.finance.sales"` (the namespace itself may be
dotted; only the final component is the table name) — matching how the
platform API splits a table's namespace path from its name across two
distinct path parameters.
"""

from __future__ import annotations

import contextlib
import contextvars
import enum
import io
import time
import types
from collections.abc import Callable, Generator, Iterator, Mapping, Sequence
from datetime import date, datetime
from typing import Any, Protocol

import httpx
import pyarrow as pa
import pyarrow.ipc

from lakana._arrow import (
    cast_timestamp_ns_columns_to_us,
    normalize_view_columns,
    schema_to_columns,
)
from lakana._http import HttpTransport, every_page, page_of, query_params
from lakana._languages import canonical_language
from lakana._models import (
    AppendResult,
    CheckHealth,
    Column,
    DefinedBy,
    DroppedTable,
    ExternalTable,
    HealthSignal,
    HealthSummary,
    HistoryResult,
    LastCompaction,
    LastMaintenance,
    Lineage,
    LineageEdge,
    LineageNode,
    LoadResult,
    Measure,
    MergeResult,
    ModelReference,
    Page,
    Reader,
    Table,
    TableDefinition,
    TableDefinitionFile,
    TableHealth,
    TableModel,
    TableOwner,
    TableRebuild,
    TableReference,
    TableReferences,
    TableRetention,
    TermRef,
    TranslationCoverage,
    WriteResult,
    known_fields,
)
from lakana._routes import ROUTES
from lakana.context import FILES_READ_KEY
from lakana.errors import (
    Conflict,
    LakanaConnectionError,
    LakanaError,
    ServerError,
    ServerTooOld,
    ValidationError,
)
from lakana.resources._table_names import split_table_name as _split_namespace_table
from lakana.resources.queries import QueryRun
from lakana.resources.table_profiles import TableProfiles, _table_drift_from_json

_APPEND_CONTENT_TYPE = "application/vnd.apache.arrow.stream"
_APPEND_TIMEOUT_SECONDS = 300.0
"""Per-request timeout override for `Tables.append`.

Separate from `Client`'s general `timeout` (default 30s): an append body can
be large enough that 30s is not a reasonable bound on its own. A timeout
here is ambiguous, not a clean failure — the server may have already
committed the append by the time the client gives up waiting for the
response — so a caller that retries blindly on a timeout can duplicate
rows; only a `Conflict` (409) is safe to retry automatically, which is what
`append` already does below."""

_MAX_APPEND_BATCH_ROWS = 65_536
"""Largest batch `Tables.append` writes per Arrow IPC message. Bounding rows-per-batch bounds how
many batches a normal
SDK upload produces, keeping it far below the server's
`Settings.append.max_arrays` cap without a caller needing to think about
batching at all."""


class _Unset(enum.Enum):
    """The type of `_UNSET`."""

    UNSET = "unset"


_UNSET = _Unset.UNSET
"""A field `TablesResource.describe` leaves as it is, as opposed to `None`, which resets it."""


def _add_source_versions(
    params: dict[str, object], source_versions: Mapping[str, int | Sequence[int]] | None
) -> None:
    """Add the `source_version` parameters of an Arrow write, sorted by name.

    Parameters
    ----------
    params
        The query parameters, extended in place.
    source_versions
        Artifact version (or versions) by dotted name; nothing is added when empty or `None`.
    """
    if source_versions:
        params["source_version"] = [
            f"{version}:{name}"
            for name, given in sorted(source_versions.items())
            for version in ((given,) if isinstance(given, int) else sorted(given))
        ]


def _write_params(
    params: dict[str, object],
    sources: Sequence[str] | None,
    source_versions: Mapping[str, int | Sequence[int]] | None,
    break_glass_reason: str | None,
    expected_snapshot_id: int | str | None,
) -> None:
    """Add the parameters every keyed Arrow write takes to a request's parameters.

    Parameters
    ----------
    params
        The request's parameters; changed in place.
    sources
        Dotted names of the tables the rows came from.
    source_versions
        The version of each source that is an artifact.
    break_glass_reason
        The break-glass reason, if any.
    expected_snapshot_id
        The table's snapshot as the caller read it, or ``"none"``, if any.
    """
    if sources:
        params["source"] = list(sources)
    _add_source_versions(params, source_versions)
    if break_glass_reason is not None:
        params["break_glass_reason"] = break_glass_reason
    if expected_snapshot_id is not None:
        params["expected_snapshot_id"] = str(expected_snapshot_id)


def _texts_of(table: Table, column: str | None) -> Table | Column | None:
    """Find the texts of a table, or of one of its columns.

    Parameters
    ----------
    table
        The table.
    column
        The column's name, or `None` for the table's own texts.

    Returns
    -------
    Table or Column or None
        The table, the column, or `None` for a column the table does not show.
    """
    if column is None:
        return table
    return next((c for c in table.columns if c.name == column), None)


def _label_edited(table: Table, column: str | None, label: str, language: str) -> bool:
    """Whether a table shows `label` as an edit in `language`, for itself or one column.

    Parameters
    ----------
    table
        The table as the server answered it.
    column
        The column's name, or `None` for the table's own label.
    label
        The label sent, without its surrounding spaces.
    language
        The canonical tag the label should be in.

    Returns
    -------
    bool
        `True` when it does.
    """
    texts = _texts_of(table, column)
    return (
        texts is not None
        and texts.label == label
        and texts.label_source == "edited"
        and texts.label_language == language
    )


def _when(value: str | None) -> datetime | None:
    """Parse a time the platform API sent.

    Parameters
    ----------
    value
        An ISO 8601 time, or `None`.

    Returns
    -------
    datetime or None
        The time, or `None` for `None`.
    """
    return None if value is None else datetime.fromisoformat(value)


def _check_from_json(data: dict[str, Any]) -> CheckHealth:
    """Build a `CheckHealth` from one `CheckHealthOut` JSON object.

    Parameters
    ----------
    data
        The decoded object. An older server sends no `generated`.

    Returns
    -------
    CheckHealth
        The parsed result.
    """
    return CheckHealth(
        name=data["name"],
        check=data["check"],
        run_id=data["run_id"],
        outcome=data["outcome"],
        on_failure=data["on_failure"],
        failing_rows=data["failing_rows"],
        error=data["error"],
        rollback_outcome=data["rollback_outcome"],
        kept=data["kept"],
        not_published=data["not_published"],
        finished_at=datetime.fromisoformat(data["finished_at"]),
        generated=data.get("generated", False),
    )


def _model_reference_from_json(data: dict[str, Any]) -> ModelReference:
    """Build a `ModelReference` from one `ModelReferenceOut` JSON object.

    Parameters
    ----------
    data
        The decoded object.

    Returns
    -------
    ModelReference
        The parsed reference.
    """
    return ModelReference(
        id=data["id"],
        table=data["table"],
        column=data["column"],
        target=data["target"],
        target_column=data["target_column"],
        target_exists=data["target_exists"],
        at=data.get("at"),
    )


def _model_from_json(data: dict[str, Any] | None) -> TableModel | None:
    """Build a `TableModel` from a `TableModelOut` JSON object.

    Parameters
    ----------
    data
        The decoded object, or `None` for a table without a model (or an older server).

    Returns
    -------
    TableModel or None
        The parsed model.
    """
    if data is None:
        return None
    return TableModel(
        kind=data["kind"],
        grain=data["grain"],
        key=tuple(data["key"]),
        key_none=data["key_none"],
        references=tuple(_model_reference_from_json(r) for r in data["references"]),
        hidden_references=data["hidden_references"],
        checks=tuple(_check_from_json(c) for c in data["checks"]),
        measures=tuple(_measure_from_json(m) for m in data.get("measures", [])),
        grain_language=data.get("grain_language"),
    )


def _measure_from_json(data: dict[str, Any]) -> Measure:
    """Build a `Measure` from one `MeasureOut` JSON object.

    Parameters
    ----------
    data
        The decoded object.

    Returns
    -------
    Measure
        The parsed measure.
    """
    return Measure(
        id=data["id"],
        column=data["column"],
        aggregation=data["aggregation"],
        additivity=data["additivity"],
        not_over=tuple(data["not_over"]),
        unit=data["unit"],
        currency=data["currency"],
        label=data["label"],
        description=data["description"],
        label_language=data.get("label_language"),
        description_language=data.get("description_language"),
    )


def _definition_fields(model: type[TableDefinition], data: dict[str, Any]) -> dict[str, Any]:
    """Read the fields of a `TableDefinition` or `TableDefinitionFile` from the API's answer.

    Parameters
    ----------
    model
        `TableDefinition` or `TableDefinitionFile`.
    data
        The decoded `TableDefinitionOut` or `TableDefinitionFileOut` JSON body.

    Returns
    -------
    dict
        The model's fields, `deployed_at` parsed.
    """
    found = known_fields(model, data)
    found["deployed_at"] = _when(found["deployed_at"])
    return found


def _references_from_json(data: dict[str, Any]) -> TableReferences:
    """Build a `TableReferences` from the platform API's JSON response body.

    Parameters
    ----------
    data
        The decoded `TableReferencesOut` JSON body.

    Returns
    -------
    TableReferences
        The parsed references.
    """
    return TableReferences(
        table=data["table"],
        outgoing=tuple(_model_reference_from_json(r) for r in data["outgoing"]),
        hidden_outgoing=data["hidden_outgoing"],
        incoming=tuple(_model_reference_from_json(r) for r in data["incoming"]),
        hidden_incoming=data["hidden_incoming"],
    )


def _signal_from_json(data: dict[str, Any]) -> HealthSignal:
    """Build a `HealthSignal` from one `HealthSignalOut` JSON object.

    Parameters
    ----------
    data
        The object; keys this SDK does not know are ignored.

    Returns
    -------
    HealthSignal
        The signal.
    """
    fields = known_fields(HealthSignal, data)
    fields["observed_at"] = datetime.fromisoformat(data["observed_at"])
    fired = data.get("last_fired_at")
    fields["last_fired_at"] = None if fired is None else datetime.fromisoformat(fired)
    return HealthSignal(**fields)


def _compaction_from_json(data: dict[str, Any]) -> LastCompaction:
    """Build a `LastCompaction` from the platform API's JSON.

    Parameters
    ----------
    data
        The decoded JSON object.

    Returns
    -------
    LastCompaction
        The compaction.
    """
    fields = known_fields(LastCompaction, data)
    fields["finished_at"] = datetime.fromisoformat(data["finished_at"])
    return LastCompaction(**fields)


def _health_from_json(data: dict[str, Any]) -> TableHealth:
    """Build a `TableHealth` from the platform API's JSON response body.

    Parameters
    ----------
    data
        The decoded `TableHealthOut` JSON body.

    Returns
    -------
    TableHealth
        The parsed health.
    """
    maintenance = data["last_maintenance"]
    compaction = data.get("last_compaction")
    readers = data["readers"]
    return TableHealth(
        days=data["days"],
        last_maintenance=None
        if maintenance is None
        else LastMaintenance(
            run_id=maintenance["run_id"],
            finished_at=datetime.fromisoformat(maintenance["finished_at"]),
            status=maintenance["status"],
            snapshots_expired=maintenance["snapshots_expired"],
            files_deleted=maintenance["files_deleted"],
            bytes_deleted=maintenance["bytes_deleted"],
            tags_removed=maintenance["tags_removed"],
        ),
        checks=[_check_from_json(c) for c in data["checks"]],
        hidden_checks=data.get("hidden_checks", 0),
        signals=None if "signals" not in data else [_signal_from_json(s) for s in data["signals"]],
        readers=None
        if readers is None
        else [
            Reader(
                principal=r["principal"],
                read_count=r["read_count"],
                last_read_at=datetime.fromisoformat(r["last_read_at"]),
            )
            for r in readers
        ],
        last_compaction=None if compaction is None else _compaction_from_json(compaction),
    )


def _table_from_json(data: dict[str, Any]) -> Table:
    """Build a `Table` from the platform API's JSON response body.

    Parameters
    ----------
    data
        The decoded `TableOut` JSON body. An older server sends no
        `schema`; `columns` is then empty. An older server
        sends no `kind`.

    Returns
    -------
    Table
        The parsed table.
    """
    missing = data.get("health_missing")
    return Table(
        name=data["name"],
        namespace=data["namespace"],
        uuid=data["uuid"],
        metadata_location=data.get("metadata_location"),
        columns=[
            Column(
                name=c["name"],
                type=c["type"],
                nullable=c["nullable"],
                description=c.get("description"),
                description_source=c.get("description_source"),
                label=c.get("label"),
                label_source=c.get("label_source"),
                label_language=c.get("label_language"),
                description_language=c.get("description_language"),
                terms=_terms_from_json(c.get("terms")),
            )
            for c in data.get("schema", [])
        ],
        kind=data.get("kind", "TABLE"),
        sql=data.get("sql"),
        references=[
            TableReference(id=r["id"], name=r["name"]) for r in data.get("references") or []
        ],
        hidden_references=data.get("hidden_references", 0),
        content_reason=data.get("content_reason"),
        content_message=data.get("content_message"),
        hidden_credentials=data.get("hidden_credentials", 0),
        credential_message=data.get("credential_message"),
        snapshot_id=data.get("snapshot_id"),
        state=data.get("state", "published"),
        state_message=data.get("state_message"),
        description=data.get("description"),
        description_source=data.get("description_source"),
        last_write_at=_when(data.get("last_write_at")),
        row_count=data.get("row_count"),
        size_bytes=data.get("size_bytes"),
        file_count=data.get("file_count"),
        expires_at=_when(data.get("expires_at")),
        expires_soon=data.get("expires_soon", False),
        model=_model_from_json(data.get("model")),
        label=data.get("label"),
        label_source=data.get("label_source"),
        label_language=data.get("label_language"),
        description_language=data.get("description_language"),
        language=data.get("language", "en"),
        main_language=data.get("main_language", "en"),
        translations=tuple(
            TranslationCoverage(c["language"], c["translated"], c["total"])
            for c in data.get("translations", [])
        ),
        terms=_terms_from_json(data.get("terms")),
        health=_effects_from_json(data.get("health")),
        health_missing=tuple(k for k in missing if isinstance(k, str))
        if isinstance(missing, list)
        else (),
        health_never_judged=_effects_from_json(data.get("health_never_judged")),
        owner=_owner_from_json(data.get("owner")),
        created_at=_when(data.get("created_at")),
        last_read_at=_when(data.get("last_read_at")),
        readers_7d=data.get("readers_7d", 0),
        health_summary=_health_summary_from_json(data.get("health_summary")),
        defined_by=_defined_by_from_json(data.get("defined_by")),
        actions=_actions_from_json(data.get("actions")),
        drift=_table_drift_from_json(data.get("drift")),
    )


def _defined_by_from_json(data: object) -> DefinedBy | None:
    """Read the file that owns a row from the response body.

    Parameters
    ----------
    data
        The body's `defined_by`; absent from an older server, `null` when no file owns it.

    Returns
    -------
    DefinedBy or None
        The file, or `None`.
    """
    if not isinstance(data, dict):
        return None
    return DefinedBy(repository=str(data["repository"]), path=str(data["path"]))


def _actions_from_json(data: object) -> tuple[str, ...]:
    """Read what a row says its reader may do from the response body.

    Parameters
    ----------
    data
        The body's `actions`; absent from an older server.

    Returns
    -------
    tuple of str
        The action words; empty without a list.
    """
    if not isinstance(data, list):
        return ()
    return tuple(str(word) for word in data)


def _owner_from_json(data: dict[str, Any] | None) -> TableOwner | None:
    """Read a table's owner from the response body.

    Parameters
    ----------
    data
        The body's `owner`; absent from an older server, `null` when the owner was deleted.

    Returns
    -------
    TableOwner or None
        The owner, or `None` for none.
    """
    return None if data is None else TableOwner(name=data["name"], kind=data["kind"])


def _health_summary_from_json(data: dict[str, Any] | None) -> HealthSummary | None:
    """Read a table's health word from the response body.

    Parameters
    ----------
    data
        The body's `health_summary`; absent from an older server.

    Returns
    -------
    HealthSummary or None
        The word, or `None` for none.
    """
    if data is None:
        return None
    return HealthSummary(
        state=data["state"], item=data["item"], text=data["text"], others=data["others"]
    )


def _effects_from_json(value: object) -> dict[str, str]:
    """Read a map of text by health key from the response body.

    Parameters
    ----------
    value
        The body's `health` (effects) or `health_never_judged` (reasons); absent from an older
        server.

    Returns
    -------
    dict
        The entries whose key and value are text; empty for anything else.
    """
    if not isinstance(value, dict):
        return {}
    return {k: v for k, v in value.items() if isinstance(k, str) and isinstance(v, str)}


def _terms_from_json(items: list[dict[str, str]] | None) -> tuple[TermRef, ...]:
    """Build the term references of a table or a column from the response body.

    Parameters
    ----------
    items
        The decoded ``terms`` list; `None` from a server older than the glossary.

    Returns
    -------
    tuple of TermRef
        The references.
    """
    return tuple(TermRef(t["key"], t["name"]) for t in items or [])


def _retention_from_json(data: dict[str, Any]) -> TableRetention:
    """Build a `TableRetention` from the platform API's JSON response body.

    Parameters
    ----------
    data
        The decoded `TableRetentionOut` JSON body.

    Returns
    -------
    TableRetention
        The parsed retention.
    """
    on = data.get("on")
    return TableRetention(
        name=data["name"],
        namespace=data["namespace"],
        uuid=data["uuid"],
        source=data.get("source"),
        days=data.get("days"),
        on=None if on is None else date.fromisoformat(on),
        never=data.get("never", False),
        set_by=data.get("set_by"),
        set_at=_when(data.get("set_at")),
        last_activity_at=datetime.fromisoformat(data["last_activity_at"]),
        expires_at=_when(data.get("expires_at")),
        kept=data.get("kept"),
    )


def _external_table_from_json(data: dict[str, Any]) -> ExternalTable:
    """Build an `ExternalTable` from the platform API's JSON response body.

    Parameters
    ----------
    data
        The decoded `ExternalTableOut` JSON body.

    Returns
    -------
    ExternalTable
        The parsed external table.
    """
    return ExternalTable(
        name=data["name"],
        namespace=data["namespace"],
        location_pattern=data["location_pattern"],
        format=data["format"],
        schema=data["schema"],
    )


def _append_result_from_json(data: dict[str, Any]) -> AppendResult:
    """Build an `AppendResult` from the platform API's JSON response body.

    Parameters
    ----------
    data
        The decoded `AppendOut` JSON body.

    Returns
    -------
    AppendResult
        The parsed append result.
    """
    return AppendResult(rows=data["rows"], files=data["files"], snapshot_id=data["snapshot_id"])


def _write_result_from_json(data: dict[str, Any]) -> WriteResult:
    """Build a `WriteResult` from the platform API's JSON response body.

    Parameters
    ----------
    data
        The decoded `ReplaceOut` JSON body.

    Returns
    -------
    WriteResult
        The parsed result.
    """
    return WriteResult(
        rows=data["rows"],
        files=data["files"],
        snapshot_id=data["snapshot_id"],
        schema_diff=data.get("schema_diff"),
    )


def _dropped_from_json(item: dict[str, Any]) -> DroppedTable:
    """Build a `DroppedTable` from the platform API's JSON response body.

    Parameters
    ----------
    item
        The decoded `DroppedTableOut` JSON body.

    Returns
    -------
    DroppedTable
        The parsed dropped table.
    """
    return DroppedTable(
        name=item["name"],
        namespace=item["namespace"],
        uuid=item["uuid"],
        kind=item["kind"],
        dropped_at=datetime.fromisoformat(item["dropped_at"]),
        purge_after=datetime.fromisoformat(item["purge_after"]),
        restorable=item["restorable"],
        actions=_actions_from_json(item.get("actions")),
    )


_ColumnSchema = list[dict[str, Any]]
"""Alias for a JSON-shaped column list, for the same reason as `_TableList`."""


def _lineage_from_json(data: dict[str, Any]) -> Lineage:
    """Build a `Lineage` from the platform API's JSON response body.

    Parameters
    ----------
    data
        The decoded `LineageOut` JSON body. `truncated` may be missing from
        an older server's body and then reads as `False`; a node's `connection_kind`, as
        `None`.

    Returns
    -------
    Lineage
        The parsed graph.
    """
    return Lineage(
        root_id=data["root_id"],
        direction=data["direction"],
        depth=data["depth"],
        nodes=[
            LineageNode(
                id=n["id"],
                name=n["name"],
                kind=n["kind"],
                dropped=n["dropped"],
                connection_kind=n.get("connection_kind"),
            )
            for n in data["nodes"]
        ],
        edges=[
            LineageEdge(
                source_id=e["source_id"],
                target_id=e["target_id"],
                source_snapshot_id=e["source_snapshot_id"],
                target_snapshot_id=e["target_snapshot_id"],
                query_run_id=e["query_run_id"],
                created_at=datetime.fromisoformat(e["created_at"]),
            )
            for e in data["edges"]
        ],
        hidden_nodes=data["hidden_nodes"],
        truncated=data.get("truncated", False),
    )


class ArrowSchemaLike(Protocol):
    """Anything exposing the Arrow PyCapsule schema interface, e.g. a polars `Schema`."""

    def __arrow_c_schema__(self) -> object:
        """Export the schema as an Arrow C schema capsule.

        Returns
        -------
        object
            The PyCapsule.
        """
        ...


def _coerce_to_table(data: pa.Table | pa.RecordBatch | object) -> pa.Table:
    """Coerce append data to a `pyarrow.Table`.

    Parameters
    ----------
    data
        A `pa.Table`, a `pa.RecordBatch`, or anything `pyarrow.table()`
        accepts (e.g. a dict of columns).

    Returns
    -------
    pa.Table
        The data as a table.
    """
    if isinstance(data, pa.Table):
        return data
    if isinstance(data, pa.RecordBatch):
        return pa.Table.from_batches([data])
    return pa.table(data)


def _serialize_ipc_stream(table: pa.Table) -> bytes:
    """Serialize a table to an uncompressed Arrow IPC stream, batched at a bounded size.

    Writes each of `table.to_batches(max_chunksize=_MAX_APPEND_BATCH_ROWS)`
    as its own IPC message, rather than `write_table`'s default chunking,
    so a normal SDK upload never produces more record batches than
    necessary — the caller (`Tables.append`)
    calls `table.combine_chunks()` first, so `to_batches` here starts from
    as few input chunks as possible and splits only where a batch would
    otherwise exceed the row bound.

    Parameters
    ----------
    table
        The table to serialize.

    Returns
    -------
    bytes
        The IPC stream bytes, as the platform API's append route expects.
    """
    sink = io.BytesIO()
    with pyarrow.ipc.new_stream(sink, table.schema) as writer:
        for batch in table.to_batches(max_chunksize=_MAX_APPEND_BATCH_ROWS):
            writer.write_batch(batch)
    return sink.getvalue()


def _prepared(data: pa.Table | pa.RecordBatch | object, route: str) -> pa.Table:
    """Turn the rows of a write into the table the server takes.

    Parameters
    ----------
    data
        The rows, as the caller gave them.
    route
        The write's route; only the harness's append, replace or merge carries the record of
        the files a task read.

    Returns
    -------
    pa.Table
        One chunk per column, view types and nanosecond timestamps converted, with the record
        of files read only where the route carries it.
    """
    table = normalize_view_columns(
        cast_timestamp_ns_columns_to_us(_coerce_to_table(data))
    ).combine_chunks()
    # A key of the record's name the caller's table carried is dropped, so no one sends a
    # record by accident; only the harness's append, replace or merge carries one.
    metadata = dict(table.schema.metadata or {})
    for key in (FILES_READ_KEY, _EARLIER_FILES_READ_KEY):
        metadata.pop(key.encode(), None)
    files_read = _FILES_READ.get() if route in _RECORDING_ROUTES else None
    if files_read is not None:
        metadata[FILES_READ_KEY.encode()] = files_read
    return table.replace_schema_metadata(metadata or None)


def _part_bodies(table: pa.Table, limit: int) -> Iterator[bytes]:
    """Serialise rows as one or more Arrow IPC streams, each at most `limit` bytes if it can be.

    A stream over the limit is split in two halves by rows, again and again; a single row over
    the limit is sent as it is, and the server's 413 says so.

    Parameters
    ----------
    table
        The rows.
    limit
        The largest body the server takes.

    Yields
    ------
    bytes
        The bodies, in row order; one for a table without rows.
    """
    body = _serialize_ipc_stream(table)
    if len(body) <= limit or table.num_rows <= 1:
        yield body
        return
    half = table.num_rows // 2
    yield from _part_bodies(table.slice(0, half), limit)
    yield from _part_bodies(table.slice(half), limit)


_LOST_ANSWER_STATUSES = (502, 503, 504)
"""Statuses after which a part or a commit is sent once more: the server, or a proxy before it,
was busy or may have lost the answer. A repeat is answered as done, so sending again is safe."""


_RESEND_WAIT_SECONDS = 2.0
"""Seconds before a part or a commit is sent again after a lost answer, unless the server's
`Retry-After` says otherwise."""
_COMMIT_POLL_SECONDS = 5.0
"""Seconds between two asks whether a resent commit's first request has finished."""
_COMMIT_RUNNING = "upload_commit_running"
"""The error code of the server's answer to a commit while an earlier request for it still runs.

An interrupted commit (`UploadOutcomeUnknown`) never resolves, so the SDK does not wait for it."""
_sleep = time.sleep
"""How the SDK waits; a test replaces it."""


def _resend_wait(exc: LakanaError) -> float:
    """Say how long to wait before sending again after a lost answer.

    Parameters
    ----------
    exc
        What the request raised.

    Returns
    -------
    float
        The seconds its `Retry-After` named, at most 60, or `_RESEND_WAIT_SECONDS`.
    """
    return _RESEND_WAIT_SECONDS if exc.retry_after is None else min(exc.retry_after, 60.0)


def _answer_lost(exc: LakanaError) -> bool:
    """Say whether a part or a commit may be sent once more.

    Parameters
    ----------
    exc
        What the request raised.

    Returns
    -------
    bool
        `True` for a connection that failed or a 502, 503 or 504.
    """
    return isinstance(exc, LakanaConnectionError) or (
        isinstance(exc, ServerError) and exc.status in _LOST_ANSWER_STATUSES
    )


class TableUpload:
    """A table write sent in parts: more rows than one request may carry, one snapshot.

    Made by `Tables.begin_upload`. Send the rows with `add`, as often as needed, then `commit`.
    Nothing is visible in the table until the commit, which writes every part as one snapshot
    (readers see the old rows or the new ones, never a part of them). Use it as a context
    manager: leaving the block with an error withdraws the upload, so nothing is written.

    The upload expires `LAKANA_TABLES__UPLOAD_TTL_SECONDS` (one hour by default) after its last
    part; a principal may hold 16 open uploads at once.

    Parameters
    ----------
    transport
        The HTTP transport to send requests through.
    environment
        The environment name.
    qualified_name
        Dot-joined `"namespace.table"` name.
    id
        The upload's id.
    part_max_bytes
        The largest body one part may have (`LAKANA_APPEND__MAX_BYTES` of the server).
    expires_at
        When the upload expires unless another part arrives.
    """

    def __init__(
        self,
        transport: HttpTransport,
        environment: str,
        qualified_name: str,
        id: str,
        part_max_bytes: int,
        expires_at: datetime | None,
    ) -> None:
        self._transport = transport
        self._environment = environment
        self._qualified_name = qualified_name
        self.id = id
        self.part_max_bytes = part_max_bytes
        self.expires_at = expires_at
        self._next = 0
        self._committed = False

    def _path(self, **extra: str) -> dict[str, str]:
        """Return the path parameters of a request about this upload.

        Parameters
        ----------
        **extra
            Further parameters, such as the part's number.

        Returns
        -------
        dict
            The parameters.
        """
        namespace, name = _split_namespace_table(self._qualified_name)
        return {
            "env": self._environment,
            "path": namespace,
            "name": name,
            "upload_id": self.id,
            **extra,
        }

    def _send_twice(self, send: Callable[[], httpx.Response]) -> httpx.Response:
        """Send a request, and once more, after a wait, if its answer was lost.

        Parameters
        ----------
        send
            Sends the request.

        Returns
        -------
        httpx.Response
            The answer.

        Raises
        ------
        LakanaError
            What the request raised, unless its answer was lost; then what the second raised.
        """
        try:
            return send()
        except LakanaError as exc:
            if not _answer_lost(exc):
                raise
            _sleep(_resend_wait(exc))
        return send()

    def add(self, data: pa.Table | pa.RecordBatch | object) -> None:
        """Send rows as the next part, or as several parts when they are too large for one.

        Every part must have the same columns, in the same order, with the same types, as the
        first. A part whose answer was lost is sent once more; the server answers a repeat as
        done.

        Parameters
        ----------
        data
            The rows: a `pa.Table`, a `pa.RecordBatch`, a Polars DataFrame or anything
            `pyarrow.table()` accepts.

        Raises
        ------
        lakana.errors.ValidationError
            If the rows have other columns than the first part, or the upload would hold more
            rows than one write may (`LAKANA_QUERY_LIMITS__MAX_WRITE_ROWS`).
        lakana.errors.NotFound
            If the upload expired, was withdrawn, or is not yours.
        lakana.errors.Conflict
            If its commit has begun: the upload takes no more parts.
        lakana.errors.PayloadTooLarge
            If a single row is larger than `part_max_bytes`.
        """
        for body in _part_bodies(_prepared(data, "tables.upload_part"), self.part_max_bytes):
            path = self._path(number=str(self._next))
            self._send_twice(
                lambda path=path, body=body: self._transport.request(
                    ROUTES["tables.upload_part"],
                    path_params=path,
                    content=body,
                    headers={"Content-Type": _APPEND_CONTENT_TYPE},
                    timeout=_APPEND_TIMEOUT_SECONDS,
                )
            )
            self._next += 1

    def commit(self, *, timeout: float = 3600.0) -> WriteResult:
        """Write every part to the table as one snapshot.

        A commit whose answer was lost (a broken connection, a 502, 503 or 504) is sent once
        more after a short wait (the server's `Retry-After`, if it gives one). The server answers
        it with the result of the first and writes nothing again; while the first is still
        writing, the SDK asks again every few seconds until it has finished, within `timeout`.

        Parameters
        ----------
        timeout
            Seconds to wait for the answer; a large upload takes a while to write.

        Returns
        -------
        WriteResult
            What was written, and how the schema changed.

        Raises
        ------
        lakana.errors.ValidationError
            If no part was sent, or the rows do not fit the table.
        lakana.errors.Conflict
            If the table changed since `expected_snapshot_id`, another commit of this upload is
            running, or an earlier commit's outcome is not known (the message names the table
            to look at; the rows are never written twice).
        lakana.errors.PermissionDenied
            If the write is refused now.
        lakana.errors.NotFound
            If the upload expired, was withdrawn, or is not yours.
        lakana.errors.LakanaError
            Any other failure, such as an answer lost twice (`LakanaConnectionError`, or
            `ServerError` for a 502, 503 or 504): the commit may or may not have landed.
        """
        deadline = time.monotonic() + timeout

        def send() -> httpx.Response:
            return self._transport.request(
                ROUTES["tables.commit_upload"], path_params=self._path(), timeout=timeout
            )

        try:
            response = send()
        except LakanaError as exc:
            if not _answer_lost(exc):
                raise
            _sleep(_resend_wait(exc))
            response = self._until_committed(send, deadline)
        self._committed = True
        return _write_result_from_json(response.json())

    @staticmethod
    def _until_committed(send: Callable[[], httpx.Response], deadline: float) -> httpx.Response:
        """Send a commit again, and keep asking while its first request still writes.

        Parameters
        ----------
        send
            Sends the commit.
        deadline
            The `time.monotonic` after which the SDK stops asking.

        Returns
        -------
        httpx.Response
            The answer: the first request's result once it has finished.

        Raises
        ------
        Conflict
            If the commit still runs at the deadline, or for any other conflict, among them an
            interrupted commit (`UploadOutcomeUnknown`).
        """
        while True:
            try:
                return send()
            except Conflict as exc:
                if exc.code != _COMMIT_RUNNING:
                    raise
                if time.monotonic() + _COMMIT_POLL_SECONDS > deadline:
                    raise
            _sleep(_COMMIT_POLL_SECONDS)

    def abort(self) -> None:
        """Withdraw the upload: its parts are deleted and nothing is written.

        Raises
        ------
        lakana.errors.NotFound
            If the upload expired, was withdrawn already, or is not yours.
        lakana.errors.Conflict
            If it was committed.
        """
        self._transport.request(ROUTES["tables.abort_upload"], path_params=self._path())

    def __enter__(self) -> TableUpload:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: types.TracebackType | None,
    ) -> None:
        if exc_type is None or self._committed:
            return
        # The first error is the one to see; an upload that cannot be withdrawn expires.
        with contextlib.suppress(LakanaError):
            self.abort()


_POLARS_SCHEMA_TOO_OLD = (
    "A polars Schema as the table's schema needs Polars 1.37 or newer; the installed Polars "
    "cannot hand its schema to Arrow. Upgrade Polars, or pass `pyarrow.schema(...)` or a list of "
    "columns instead."
)


_EARLIER_FILES_READ_KEY = "lakana.files_read"
"""What releases up to 0.25 called `FILES_READ_KEY`; the server still reads it."""
_FILES_READ: contextvars.ContextVar[bytes | None] = contextvars.ContextVar(
    "lakana_files_read", default=None
)
"""The record of files read the task harness sends with its upload (`_sending_files_read`)."""
_RECORDING_ROUTES = frozenset({"tables.append", "tables.replace", "tables.merge"})


@contextlib.contextmanager
def _sending_files_read(record: bytes | None) -> Generator[None]:
    """Have the writes made inside the block carry the task's record of the files it read.

    For the task harness only: the record rides as the schema metadata `FILES_READ_KEY` of an
    append, a replace or a merge, and the server accepts it only from a run of a deployed asset.
    A context variable keeps it out of the public signatures and away from any other thread.

    Parameters
    ----------
    record
        The encoded record (`lakana.context.files_read_payload`), or `None` for none.

    Yields
    ------
    None
        While the writes run.
    """
    token = _FILES_READ.set(record)
    try:
        yield
    finally:
        _FILES_READ.reset(token)


class Tables:
    """The `tables` resource of the platform API.

    Parameters
    ----------
    transport
        The HTTP transport to send requests through.
    """

    def __init__(self, transport: HttpTransport) -> None:
        self._transport = transport
        self.profiles = TableProfiles(transport)
        """Each method takes the environment, then the table's name."""

    def list(
        self,
        environment: str,
        namespace: str,
        *,
        model_kind: str | None = None,
        lang: str | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> Page[Table]:
        """List one page of the tables of a namespace that you may read.

        `iter` walks every page.

        Parameters
        ----------
        environment
            The environment.
        namespace
            Dot-joined namespace path.
        model_kind
            Only the tables whose asset header declares this kind: ``fact``, ``dimension``,
            ``wide``, ``staging`` or ``feature``. Every table when `None`.
        lang
            The language of the texts, such as ``de`` or ``fr-CH``; without it, your profile's
            language, else the instance's main language.
        limit
            Most tables returned (1 to 1,000); `None` leaves it to the server (100).
        cursor
            A previous page's `next_cursor`. Send the same `model_kind` and `lang` with every page.

        Returns
        -------
        Page of Table
            The tables, and the cursor of the next page (`None` on the last).

        Raises
        ------
        lakana.errors.NotFound
            If the namespace does not exist.
        lakana.errors.ValidationError
            If `model_kind` is not one of the kinds, `lang` is not a language tag, or `cursor` is
            not one the server issued for this list.
        """
        response = self._transport.request(
            ROUTES["tables.list"],
            path_params={"env": environment, "path": namespace},
            params=query_params(model_kind=model_kind, lang=lang, limit=limit, cursor=cursor),
        )
        return page_of(response, _table_from_json)

    def iter(
        self,
        environment: str,
        namespace: str,
        *,
        model_kind: str | None = None,
        lang: str | None = None,
        page_size: int = 100,
    ) -> Iterator[Table]:
        """Yield every table of a namespace that you may read, fetching pages as needed.

        Parameters
        ----------
        environment
            The environment.
        namespace
            Dot-joined namespace path.
        model_kind
            Only the tables whose asset header declares this kind; `list` names the choices.
        lang
            The language of the texts, such as ``de``, with the default of `list`.
        page_size
            Tables per request (1 to 1,000).

        Returns
        -------
        Iterator of Table
            Each table of a namespace that you may read, once; raises as `list` does.
        """
        return every_page(
            lambda cursor: self.list(
                environment,
                namespace,
                model_kind=model_kind,
                lang=lang,
                limit=page_size,
                cursor=cursor,
            )
        )

    def get(self, environment: str, qualified_name: str, *, lang: str | None = None) -> Table:
        """Fetch a table by its `"namespace.table"` name.

        Parameters
        ----------
        environment
            The environment name.
        qualified_name
            Dot-joined `"namespace.table"` name, such as `"bronze.sales"`.
        lang
            The language of the texts, such as ``de`` or ``fr-CH``; without it, your profile's
            language, else the instance's main language.

        Returns
        -------
        Table
            The table; each text says which language it is in.

        Raises
        ------
        lakana.errors.NotFound
            If no such table exists.
        lakana.errors.ValidationError
            If `lang` is not a language tag.
        """
        namespace, name = _split_namespace_table(qualified_name)
        response = self._transport.request(
            ROUTES["tables.get"],
            path_params={"env": environment, "path": namespace, "name": name},
            params=None if lang is None else {"lang": lang},
        )
        return _table_from_json(response.json())

    def health(
        self,
        environment: str,
        qualified_name: str,
        *,
        days: int | None = None,
        readers: bool = True,
    ) -> TableHealth:
        """Show a table's last maintenance, the newest result of each check, and its readers.

        Parameters
        ----------
        environment
            The environment name.
        qualified_name
            Dot-joined `"namespace.table"` name.
        days
            The window of the readers in days, from 1 to the server's kept period (90 by
            default); the server's default window (30) when `None`.
        readers
            `False` asks the server to leave the readers out: no names and no audit entry on
            the server. `True` by default. A server older than this release ignores the
            parameter: it still returns the readers and still writes the view audit.

        Returns
        -------
        TableHealth
            The health. `readers` is `None` when `readers` is `False`, or unless you may see the
            table's grants (the `ADMIN` role).

        Raises
        ------
        lakana.errors.NotFound
            If no such table exists.
        lakana.errors.PermissionDenied
            Without `READ_TABLE` on the table.
        lakana.errors.ValidationError
            If `days` is outside the range; the message names it.
        """
        namespace, name = _split_namespace_table(qualified_name)
        response = self._transport.request(
            ROUTES["tables.health"],
            path_params={"env": environment, "path": namespace, "name": name},
            params={
                **({} if days is None else {"days": days}),
                **({} if readers else {"readers": "false"}),
            }
            or None,
        )
        return _health_from_json(response.json())

    def health_signals(
        self,
        environment: str,
        qualified_name: str,
        *,
        days: int | None = None,
        signal: str | None = None,
        column: str | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> Page[HealthSignal]:
        """List one page of the history of a table's health signals, newest first.

        The values of a masked column, and every null rate and range under a row filter that
        applies to you, are left out (`values_hidden`).

        Parameters
        ----------
        environment
            The environment name.
        qualified_name
            Dot-joined `"namespace.table"` name.
        days
            How far back, from 1 to the server's health signal window
            (``LAKANA_HEALTH__RETENTION_DAYS``, 90 by default); 30 when `None`.
        signal
            Only this signal: ``freshness``, ``volume``, ``null_rate``, ``range``, ``schema`` or
            ``drift``.
        column
            Only this column.
        limit
            Most observations returned (1 to 1,000); the server's default (100) when `None`.
        cursor
            A previous page's `next_cursor`.

        Returns
        -------
        Page of HealthSignal
            The observations and the cursor of the next page (`None` on the last).

        Raises
        ------
        lakana.errors.NotFound
            If no such table exists.
        lakana.errors.PermissionDenied
            Without `READ_TABLE` on the table.
        lakana.errors.ValidationError
            If `days` is outside the range, `signal` is unknown or `cursor` is foreign; the
            message names it.
        """
        namespace, name = _split_namespace_table(qualified_name)
        response = self._transport.request(
            ROUTES["tables.health_signals"],
            path_params={"env": environment, "path": namespace, "name": name},
            params=query_params(
                days=days, signal=signal, column=column, limit=limit, cursor=cursor
            ),
        )
        return page_of(response, _signal_from_json)

    def iter_health_signals(
        self,
        environment: str,
        qualified_name: str,
        *,
        days: int | None = None,
        signal: str | None = None,
        column: str | None = None,
        page_size: int = 100,
    ) -> Iterator[HealthSignal]:
        """Yield every observation of the history of a table's health signals, newest first.

        Parameters
        ----------
        environment
            The environment name.
        qualified_name
            Dot-joined `"namespace.table"` name.
        days
            How far back; 30 when `None`.
        signal
            Only this signal.
        column
            Only this column.
        page_size
            Observations per request (1 to 1,000).

        Returns
        -------
        Iterator of HealthSignal
            Each observation, once; raises as `health_signals` does.
        """
        return every_page(
            lambda cursor: self.health_signals(
                environment,
                qualified_name,
                days=days,
                signal=signal,
                column=column,
                limit=page_size,
                cursor=cursor,
            )
        )

    def describe(
        self,
        environment: str,
        qualified_name: str,
        *,
        description: str | _Unset | None = _UNSET,
        label: str | _Unset | None = _UNSET,
        column: str | None = None,
        lang: str | None = None,
        label_language: str | None = None,
    ) -> Table:
        """Set the description or label of a table or one of its columns, or reset them.

        A text set here is shown instead of the one a deploy publishes from the asset header or a
        translation file, and a deploy never replaces it. Resetting (`None`) removes it, so the
        project's text shows again; a field you leave out stays as it is. Without `lang`, the
        edit is in the table's main language; `label_language` puts the label in another language
        than the description. Needs to own the table or hold `DROP_TABLE` on it.

        Parameters
        ----------
        environment
            The environment name.
        qualified_name
            Dot-joined `"namespace.table"` name.
        description
            The new text (1 to 4,000 characters, not blank), or `None` to reset.
        label
            The new label (one line, 1 to 100 characters), or `None` to reset.
        column
            A column of the table to describe instead of the table.
        lang
            The language edited, such as `"fr"`; also the language of the returned texts. Without
            it, the edit is in the table's main language and the returned texts follow your
            profile's language, then the server's main language.
        label_language
            The language the label is edited in, such as `"en"`, when it is not `lang`'s; without
            it, the label is edited in the same language as the description. Needs `label`.

        Returns
        -------
        Table
            The table, with the texts it shows now.

        Raises
        ------
        ValueError
            If neither `description` nor `label` is given, or `label_language` without `label`.
        lakana.errors.NotFound
            If the table, or the column, does not exist.
        lakana.errors.PermissionDenied
            Without the right to describe the table.
        lakana.errors.ValidationError
            If a text breaks its rules, or `lang` or `label_language` is not a language tag.
        lakana.errors.ServerTooOld
            With `label_language`, when the server is older than it and edited the label in the
            description's language instead; the message names that language. A label in another
            language is read back once to check this.
        """
        body: dict[str, str | None] = {}
        if not isinstance(description, _Unset):
            body["description"] = description
        if not isinstance(label, _Unset):
            body["label"] = label
        if not body:
            raise ValueError("give description, label or both; None removes an edit")
        if label_language is not None:
            if "label" not in body:
                raise ValueError("label_language names the language of label; give label with it")
            body["label_language"] = label_language
        namespace, name = _split_namespace_table(qualified_name)
        path_params = {"env": environment, "path": namespace, "name": name}
        if column is None:
            route = ROUTES["tables.describe"]
        else:
            route = ROUTES["tables.describe_column"]
            path_params["column"] = column
        response = self._transport.request(
            route,
            path_params=path_params,
            json=body,
            params=None if lang is None else {"lang": lang},
        )
        table = _table_from_json(response.json())
        if label_language is not None:
            self._check_label_language(
                environment,
                qualified_name,
                table,
                column=column,
                label=body["label"],
                lang=lang,
                label_language=label_language,
            )
        return table

    def _check_label_language(
        self,
        environment: str,
        qualified_name: str,
        answer: Table,
        *,
        column: str | None,
        label: str | None,
        lang: str | None,
        label_language: str,
    ) -> None:
        """Make sure the server edited the label in `label_language`, not in `lang`.

        A server older than `label_language` ignores the field and edits the label in the
        description's language. The answer shows the texts in `lang`, so unless it already shows
        the new label in its language, the label is read back in that language.

        Parameters
        ----------
        environment
            The environment name.
        qualified_name
            Dot-joined `"namespace.table"` name.
        answer
            The table the edit answered.
        column
            The column edited, or `None` for the table.
        label
            The label sent, or `None` for a reset.
        lang
            The description's language as sent, or `None` for the table's main language.
        label_language
            The label's language as sent.

        Raises
        ------
        lakana.errors.ServerTooOld
            If the label was not edited in `label_language`.
        """
        wanted = canonical_language(label_language)
        saved = canonical_language(lang) if lang is not None else answer.main_language
        if saved == wanted:
            return
        if label is not None and _label_edited(answer, column, label.strip(), wanted):
            return
        shown = self.get(environment, qualified_name, lang=label_language)
        if label is None:
            texts = _texts_of(shown, column)
            if texts is None or not (
                texts.label_source == "edited" and texts.label_language == wanted
            ):
                return
        elif _label_edited(shown, column, label.strip(), wanted):
            return
        where = "the description's language" if lang is not None else "the table's main language"
        done = "saved" if label is not None else "reset"
        undo = (
            f" to undo this edit, reset the label with label=None and lang={saved!r}."
            if label is not None
            else f" to reset the label in {wanted}, upgrade the server first."
        )
        raise ServerTooOld(
            f"The server ignored label_language: it is older than this SDK, so the label was "
            f"{done} in {saved}, {where}, not in {wanted}. Upgrade the server to save a label in "
            f"its own language;{undo}"
        )

    def delete(
        self,
        environment: str,
        qualified_name: str,
        *,
        purge: bool = False,
        break_glass_reason: str | None = None,
    ) -> None:
        """Drop a table. A managed table's files are kept for the undo period, then deleted.

        Within the server's undo period (`LAKANA_TABLES__UNDO_DAYS`, 7 days by default)
        `undrop` restores the table with its data, grants, row filters and column masks.
        An external table's files and a view are never deleted.

        Parameters
        ----------
        environment
            The environment name.
        qualified_name
            Dot-joined `"namespace.table"` name.
        purge
            Delete the files at the server's next sweep instead; the table cannot be restored.
        break_glass_reason
            Write to a protected environment outside a run: 10-500 characters, needs
            `MANAGE_ENVIRONMENT`, audited. The next run of the deployed code may overwrite
            the fix.

        Raises
        ------
        lakana.errors.NotFound
            If no such table exists.
        lakana.errors.Conflict
            If a deployed project builds the table or view: remove its asset in git and
            deploy, then drop it. The message names the file to someone who may read it.
        lakana.errors.PermissionDenied
            Without `DROP_TABLE` on the table, or if a row filter or column mask on it applies to
            you and you do not hold the `ADMIN` role (`code` is ``policy_applies_to_you``).
        """
        namespace, name = _split_namespace_table(qualified_name)
        params = {"purge": "true"} if purge else {}
        if break_glass_reason is not None:
            params["break_glass_reason"] = break_glass_reason
        self._transport.request(
            ROUTES["tables.delete"],
            path_params={"env": environment, "path": namespace, "name": name},
            params=params or None,
        )

    def undrop(
        self,
        environment: str,
        qualified_name: str,
        *,
        new_name: str | None = None,
        break_glass_reason: str | None = None,
    ) -> Table:
        """Restore a dropped table within its undo period: the same table, data and policies.

        Needs `DROP_TABLE` and `CREATE_TABLE` on the namespace. When the name was dropped more
        than once, the newest drop comes back; restore an older one under another name.

        Parameters
        ----------
        environment
            The environment name.
        qualified_name
            Dot-joined `"namespace.table"` name the table had.
        new_name
            Restore it under this name in the same namespace, when its own name is taken.
        break_glass_reason
            Write to a protected environment outside a run: 10-500 characters, needs
            `MANAGE_ENVIRONMENT`, audited.

        Returns
        -------
        Table
            The restored table.

        Raises
        ------
        lakana.errors.NotFound
            If no dropped table of that name can be restored, or its namespace is gone.
        lakana.errors.Conflict
            If a table of the name exists (pass `new_name`), the undo period has ended, or the
            files are being deleted.
        """
        namespace, name = _split_namespace_table(qualified_name)
        response = self._transport.request(
            ROUTES["tables.undrop"],
            path_params={"env": environment, "path": namespace, "name": name},
            json={"new_name": new_name, "break_glass_reason": break_glass_reason},
        )
        return _table_from_json(response.json())

    def rebuild(
        self,
        environment: str,
        qualified_name: str,
        *,
        reason: str,
        break_glass_reason: str | None = None,
    ) -> TableRebuild:
        """Rebuild a table a deployed project builds: drop it and queue a run of its asset.

        The drop keeps the undo period, so `undrop` restores the old table within it. Needs
        `DROP_TABLE` on the table and `RUN` on the environment.

        Parameters
        ----------
        environment
            The environment name.
        qualified_name
            Dot-joined `"namespace.table"` name.
        reason
            Why: 10-500 characters on one line, recorded in the audit log.
        break_glass_reason
            Rebuild in a protected environment: 10-500 characters, needs
            `MANAGE_ENVIRONMENT`, audited. The run writes as the deployment's run principal.

        Returns
        -------
        TableRebuild
            The table, the queued run and the file that builds it.

        Raises
        ------
        lakana.errors.NotFound
            If no such table exists.
        lakana.errors.Conflict
            If it is an artifact, no deployed project builds it (drop it instead), another
            run of the project is active (nothing was dropped; rebuild again once it ends),
            or a protected environment has no run principal.
        lakana.errors.ValidationError
            If the reason is not 10-500 characters on one line.
        """
        namespace, name = _split_namespace_table(qualified_name)
        response = self._transport.request(
            ROUTES["tables.rebuild"],
            path_params={"env": environment, "path": namespace, "name": name},
            params=None
            if break_glass_reason is None
            else {"break_glass_reason": break_glass_reason},
            json={"reason": reason},
        )
        data = response.json()
        return TableRebuild(
            table=data["table"],
            run_id=data["run_id"],
            repository=data["repository"],
            path=data["path"],
        )

    def retention(self, environment: str, qualified_name: str) -> TableRetention:
        """Show a managed table's retention, where it comes from and when the table expires.

        Parameters
        ----------
        environment
            The environment name.
        qualified_name
            Dot-joined `"namespace.table"` name.

        Returns
        -------
        TableRetention
            The retention; `expires_at` is `None` when the table never expires.

        Raises
        ------
        lakana.errors.NotFound
            If no such table exists.
        lakana.errors.ValidationError
            For a view, an external table or an artifact, which have no retention.
        """
        namespace, name = _split_namespace_table(qualified_name)
        response = self._transport.request(
            ROUTES["tables.retention"],
            path_params={"env": environment, "path": namespace, "name": name},
        )
        return _retention_from_json(response.json())

    def set_retention(
        self,
        environment: str,
        qualified_name: str,
        *,
        days: int | None = None,
        on: date | None = None,
        never: bool = False,
    ) -> TableRetention:
        """Set when a managed table expires. Give exactly one of `days`, `on` and `never`.

        An expired table is dropped by the server's sweep and can be restored with `undrop`
        during the undo period. The table's owner may always set it. Anyone else needs
        `DROP_TABLE` to make the table expire earlier (or at all), and `WRITE_TABLE` to make it
        expire later or never. If a row filter or column mask on the table applies to you, owner or
        not, setting or shortening a retention needs the `ADMIN` role.

        Parameters
        ----------
        environment
            The environment name.
        qualified_name
            Dot-joined `"namespace.table"` name.
        days
            Expire this many days (1 to 3,650) after the table's last activity: the later of its
            last change and its last recorded read.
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
        lakana.errors.NotFound
            If no such table exists.
        lakana.errors.PermissionDenied
            Without the right the change needs (`code` is ``policy_applies_to_you`` when only an
            administrator may set or shorten it).
        lakana.errors.ValidationError
            Unless exactly one valid rule is given; for anything but a managed table; and in a
            protected environment, whose tables never expire.
        """
        namespace, name = _split_namespace_table(qualified_name)
        response = self._transport.request(
            ROUTES["tables.set_retention"],
            path_params={"env": environment, "path": namespace, "name": name},
            json={"days": days, "on": None if on is None else on.isoformat(), "never": never},
        )
        return _retention_from_json(response.json())

    def expiring(
        self,
        environment: str,
        *,
        within_days: int | None = None,
        namespace: str | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> Page[TableRetention]:
        """List one page of the managed tables of an environment that expire soon, soonest first.

        `iter_expiring` walks every page.

        Parameters
        ----------
        environment
            The environment name.
        within_days
            The window, 1 to 3,650 days; the server's warning window (7 days by default) when
            `None`.
        namespace
            Only the tables of this dot-joined namespace and of the ones beneath it.
        limit
            Most tables returned (1 to 1,000); `None` leaves it to the server (100).
        cursor
            A previous page's `next_cursor`. Send the same `within_days` and `namespace`.

        Returns
        -------
        Page of TableRetention
            The tables, and the cursor for the next page (`None` on the last).

        Raises
        ------
        lakana.errors.NotFound
            If the environment does not exist.
        lakana.errors.ValidationError
            If `within_days` is out of range, or `cursor` is not one the server issued.
        """
        response = self._transport.request(
            ROUTES["tables.expiring"],
            path_params={"env": environment},
            params=query_params(
                within_days=within_days, namespace=namespace, limit=limit, cursor=cursor
            ),
        )
        return page_of(response, _retention_from_json)

    def iter_expiring(
        self,
        environment: str,
        *,
        within_days: int | None = None,
        namespace: str | None = None,
        page_size: int = 100,
    ) -> Iterator[TableRetention]:
        """Yield every expiring table, soonest first, fetching pages as needed.

        Parameters
        ----------
        environment
            The environment name.
        within_days
            The window, 1 to 3,650 days; the server's warning window when `None`.
        namespace
            Only the tables of this dot-joined namespace and of the ones beneath it.
        page_size
            Tables per request (1 to 1,000).

        Returns
        -------
        Iterator of TableRetention
            Each table, once.
        """
        return every_page(
            lambda cursor: self.expiring(
                environment,
                within_days=within_days,
                namespace=namespace,
                limit=page_size,
                cursor=cursor,
            )
        )

    def list_dropped(
        self,
        environment: str,
        *,
        namespace: str | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> Page[DroppedTable]:
        """List one page of the dropped tables whose files are not deleted yet.

        `iter_dropped` walks every page.

        Parameters
        ----------
        environment
            The environment name.
        namespace
            Only the tables dropped from this dot-joined namespace; `None` for every namespace,
            also when it comes from a variable that is not set.
        limit
            Most tables returned (1 to 1,000); `None` leaves it to the server (100).
        cursor
            A previous page's `next_cursor`. Send the same `namespace` with every page.

        Returns
        -------
        Page of DroppedTable
            Newest drop first, each with its namespace and the time its files are deleted, and
            the cursor of the next page (`None` on the last).

        Raises
        ------
        lakana.errors.NotFound
            If the environment or the namespace does not exist.
        lakana.errors.ValidationError
            If `namespace` is empty, or `cursor` is not one the server issued for this list.
        """
        params = query_params(limit=limit, cursor=cursor)
        if namespace is None:
            response = self._transport.request(
                ROUTES["tables.list_dropped_in_environment"],
                path_params={"env": environment},
                params=params,
            )
        else:
            response = self._transport.request(
                ROUTES["tables.list_dropped"],
                path_params={"env": environment, "path": namespace},
                params=params,
            )
        return page_of(response, _dropped_from_json)

    def iter_dropped(
        self, environment: str, *, namespace: str | None = None, page_size: int = 100
    ) -> Iterator[DroppedTable]:
        """Yield every dropped table of an environment, newest drop first.

        Parameters
        ----------
        environment
            The environment name.
        namespace
            Only the tables dropped from this dot-joined namespace; `None` for every namespace,
            also when it comes from a variable that is not set.
        page_size
            Tables per request (1 to 1,000).

        Returns
        -------
        Iterator of DroppedTable
            Each dropped table, once; raises as `list_dropped` does.
        """
        return every_page(
            lambda cursor: self.list_dropped(
                environment, namespace=namespace, limit=page_size, cursor=cursor
            )
        )

    def create(
        self,
        environment: str,
        qualified_name: str,
        schema: pa.Schema | ArrowSchemaLike | _ColumnSchema,
        *,
        break_glass_reason: str | None = None,
    ) -> Table:
        """Create a managed (Iceberg) table from a schema.

        Parameters
        ----------
        environment
            The environment name.
        qualified_name
            Dot-joined `"namespace.table"` name.
        schema
            The table's columns: a `pyarrow.Schema`, anything exposing the
            Arrow C schema interface such as a polars `Schema` (the SDK turns
            both into the list of columns the server takes), or an
            already-JSON-shaped list of `{"name", "type", "nullable"}` dicts. A polars
            `Schema` needs Polars 1.37 or newer; with an older Polars pass
            `pyarrow.schema(...)` or a list of columns instead.
        break_glass_reason
            Write to a protected environment outside a run: 10-500 characters, needs
            `MANAGE_ENVIRONMENT`, audited. The next run of the deployed code may overwrite
            the fix.

        Returns
        -------
        Table
            The created table.

        Raises
        ------
        lakana.errors.NotFound
            If the namespace does not exist.
        lakana.errors.Conflict
            If a table of this name already exists.
        lakana.errors.ValidationError
            If `schema` names a column type the SDK or server cannot
            represent, or is a polars `Schema` and the installed Polars is older than 1.37
            (it cannot export its schema to Arrow).
        TypeError
            If `schema` is neither a list nor anything `pyarrow.schema` accepts (and is not a
            polars `Schema`).
        """
        namespace, name = _split_namespace_table(qualified_name)
        if isinstance(schema, list):
            columns = schema
        else:
            try:
                arrow_schema = pa.schema(schema)
            except TypeError as exc:
                if type(schema).__module__.split(".")[0] != "polars":
                    raise
                raise ValidationError(_POLARS_SCHEMA_TOO_OLD) from exc
            columns = schema_to_columns(arrow_schema)
        body: dict[str, object] = {"name": name, "schema": columns}
        if break_glass_reason is not None:
            body["break_glass_reason"] = break_glass_reason
        response = self._transport.request(
            ROUTES["tables.create"], path_params={"env": environment, "path": namespace}, json=body
        )
        return _table_from_json(response.json())

    def create_external(
        self,
        environment: str,
        qualified_name: str,
        location_pattern: str,
        format: str,
        *,
        break_glass_reason: str | None = None,
    ) -> ExternalTable:
        """Register a raw-zone table backed by files already on storage.

        Parameters
        ----------
        environment
            The environment name.
        qualified_name
            Dot-joined `"namespace.table"` name.
        location_pattern
            A pattern shaped `"raw/<dir...>/<basename-glob>"`.
        format
            `"parquet"`, `"csv"`, or `"json"`.
        break_glass_reason
            Write to a protected environment outside a run: 10-500 characters, needs
            `MANAGE_ENVIRONMENT`, audited. The next run of the deployed code may overwrite
            the fix.

        Returns
        -------
        ExternalTable
            The registered table and its inferred schema.

        Raises
        ------
        lakana.errors.NotFound
            If the namespace does not exist.
        lakana.errors.ValidationError
            If `location_pattern` or `format` is invalid.
        """
        namespace, name = _split_namespace_table(qualified_name)
        body: dict[str, object] = {
            "name": name,
            "location_pattern": location_pattern,
            "format": format,
        }
        if break_glass_reason is not None:
            body["break_glass_reason"] = break_glass_reason
        response = self._transport.request(
            ROUTES["tables.create_external"],
            path_params={"env": environment, "path": namespace},
            json=body,
        )
        return _external_table_from_json(response.json())

    def append(
        self,
        environment: str,
        qualified_name: str,
        data: pa.Table | pa.RecordBatch | object,
        *,
        sources: Sequence[str] | None = None,
        source_versions: Mapping[str, int | Sequence[int]] | None = None,
        break_glass_reason: str | None = None,
        expected_snapshot_id: int | str | None = None,
    ) -> AppendResult:
        """Append rows to a managed table.

        Serialises `data` as an uncompressed Arrow IPC stream and retries
        the request exactly once if the server reports a `Conflict` (409) —
        another writer committed to the table first, and a retry against
        the table's now-current state is a reasonable default for a client
        that just wants its rows written.

        Sent with its own timeout of 300 seconds, longer
        than `Client`'s general default, since an append body can be large
        enough that the general default is not a reasonable bound. **A timeout here is ambiguous,
        not a clean
        failure**: the server may have already committed the append by the
        time the client gives up waiting for a response, so a caller that
        blindly retries a timed-out append can duplicate rows — unlike the
        `Conflict` retry below, which is safe precisely because a conflict
        response proves nothing was committed by *this* request.

        Parameters
        ----------
        environment
            The environment name.
        qualified_name
            Dot-joined `"namespace.table"` name.
        data
            The rows to append: a `pa.Table`, a `pa.RecordBatch`, or
            anything `pyarrow.table()` accepts.
        sources
            Dotted names of the tables `data` was derived from, recorded as
            lineage. Each must exist and be readable by the caller.
        source_versions
            The version (or a sequence of versions) of each artifact source, by dotted name,
            when the caller read specific ones; the lineage records them, not the current one.
        break_glass_reason
            Write to a protected environment outside a run: 10-500 characters, needs
            `MANAGE_ENVIRONMENT`, audited. The next run of the deployed code may overwrite
            the fix.
        expected_snapshot_id
            The table's current snapshot as you read it (`Table.snapshot_id`),
            or ``"none"`` for "no snapshot yet". The write commits only while
            that still holds; otherwise `Conflict` is raised and nothing is
            retried.


        Returns
        -------
        AppendResult
            How many rows and files were written, and the committed
            snapshot's id.

        Raises
        ------
        lakana.errors.NotFound
            If the table does not exist.
        lakana.errors.PermissionDenied
            If the caller may not write to this table.
        lakana.errors.Conflict
            If a second attempt, after one retry, still conflicts; or at once
            when `expected_snapshot_id` no longer matches.
        lakana.errors.ValidationError
            If the data's schema does not match the table's; an unsupported
            Arrow type is used; or a nanosecond-precision timestamp column
            would be truncated by the platform API's microsecond precision.
        """
        params: dict[str, object] = {"source": list(sources)} if sources else {}
        _add_source_versions(params, source_versions)
        if break_glass_reason is not None:
            params["break_glass_reason"] = break_glass_reason
        if expected_snapshot_id is not None:
            params["expected_snapshot_id"] = str(expected_snapshot_id)
        response = self._send_arrow(
            "tables.append",
            environment,
            qualified_name,
            data,
            params,
            retry_conflict=expected_snapshot_id is None,
        )
        return _append_result_from_json(response.json())

    def replace(
        self,
        environment: str,
        qualified_name: str,
        data: pa.Table | pa.RecordBatch | object,
        *,
        evolve_schema: bool = False,
        sources: Sequence[str] | None = None,
        source_versions: Mapping[str, int | Sequence[int]] | None = None,
        break_glass_reason: str | None = None,
        expected_snapshot_id: int | str | None = None,
    ) -> WriteResult:
        """Replace every row of a managed table.

        One snapshot: readers see the old rows or the new ones, never a mix,
        and time travel keeps the old data. Serialised and retried exactly
        like `append`; a timeout is just as ambiguous here.

        Parameters
        ----------
        environment
            The environment name.
        qualified_name
            Dot-joined `"namespace.table"` name.
        data
            The new rows: a `pa.Table`, a `pa.RecordBatch`, or anything
            `pyarrow.table()` accepts.
        evolve_schema
            Let the table adopt `data`'s schema instead of refusing a
            mismatch.
        sources
            Dotted names of the tables `data` was derived from.
        source_versions
            The version (or a sequence of versions) of each artifact source, by dotted name,
            when the caller read specific ones.
        break_glass_reason
            Write to a protected environment outside a run: 10-500 characters, needs
            `MANAGE_ENVIRONMENT`, audited. The next run of the deployed code may overwrite
            the fix.
        expected_snapshot_id
            The table's current snapshot as you read it (`Table.snapshot_id`),
            or ``"none"`` for "no snapshot yet". The write commits only while
            that still holds; otherwise `Conflict` is raised and nothing is
            retried. On `replace`, ``"none"`` also creates a missing
            table from `data`.


        Returns
        -------
        WriteResult
            What was written, and how the schema changed.

        Raises
        ------
        lakana.errors.NotFound
            If the table or a source does not exist.
        lakana.errors.PermissionDenied
            If the caller may not write the table or read a source.
        lakana.errors.Conflict
            If a second attempt, after one retry, still conflicts; or at once
            when `expected_snapshot_id` no longer matches.
        lakana.errors.ValidationError
            If `data` doesn't match the table and `evolve_schema` is off.
        """
        params: dict[str, object] = {"evolve_schema": "true" if evolve_schema else "false"}
        if sources:
            params["source"] = list(sources)
        _add_source_versions(params, source_versions)
        if break_glass_reason is not None:
            params["break_glass_reason"] = break_glass_reason
        if expected_snapshot_id is not None:
            params["expected_snapshot_id"] = str(expected_snapshot_id)
        response = self._send_arrow(
            "tables.replace",
            environment,
            qualified_name,
            data,
            params,
            retry_conflict=expected_snapshot_id is None,
        )
        return _write_result_from_json(response.json())

    def begin_upload(
        self,
        environment: str,
        qualified_name: str,
        *,
        write: str = "replace",
        evolve_schema: bool = False,
        sources: Sequence[str] | None = None,
        source_versions: Mapping[str, int | Sequence[int]] | None = None,
        break_glass_reason: str | None = None,
        expected_snapshot_id: int | str | None = None,
    ) -> TableUpload:
        """Begin a write of more rows than one request may carry, committed as one snapshot.

        Send the rows with `TableUpload.add`, as many times as needed (each call is split into
        parts that fit the server's body limit), then `TableUpload.commit`. Nothing is visible
        in the table until the commit. Every check the write runs first is run here, so a write
        you may not make is refused before any rows are sent. Use the upload in a `with` block:
        leaving it with an error withdraws the upload.

        Parameters
        ----------
        environment
            The environment name.
        qualified_name
            Dot-joined `"namespace.table"` name.
        write
            ``"replace"`` (the default) replaces every row; ``"append"`` adds the rows. A merge
            or a history write needs every row at once and is refused.
        evolve_schema
            Let the table adopt the rows' schema instead of refusing a mismatch.
        sources
            Dotted names of the tables the rows were derived from.
        source_versions
            The version (or a sequence of versions) of each artifact source, by dotted name,
            when the rows were computed from specific ones.
        break_glass_reason
            Write to a protected environment outside a run: 10-500 characters, needs
            `MANAGE_ENVIRONMENT`, audited.
        expected_snapshot_id
            The table's current snapshot as you read it (`Table.snapshot_id`), or ``"none"``
            for "no snapshot yet", which also creates a missing table at the commit. The commit
            writes only while that still holds; otherwise it raises `Conflict`.

        Returns
        -------
        TableUpload
            The open upload.

        Raises
        ------
        lakana.errors.NotFound
            If the table (without ``expected_snapshot_id="none"``) or a source does not exist.
        lakana.errors.PermissionDenied
            If you may not write the table or read a source.
        lakana.errors.Conflict
            If `expected_snapshot_id` no longer matches.
        lakana.errors.RateLimited
            If you hold 16 open uploads: commit or abort one, or wait `retry_after` seconds.
        lakana.errors.ValidationError
            For another write mode, or a malformed source or precondition.
        """
        namespace, name = _split_namespace_table(qualified_name)
        body: dict[str, object] = {
            "write": write,
            "evolve_schema": evolve_schema,
            "sources": list(sources or []),
            "source_versions": {
                name: given if isinstance(given, int) else sorted(given)
                for name, given in (source_versions or {}).items()
            },
        }
        if break_glass_reason is not None:
            body["break_glass_reason"] = break_glass_reason
        if expected_snapshot_id is not None:
            body["expected_snapshot_id"] = str(expected_snapshot_id)
        response = self._transport.request(
            ROUTES["tables.begin_upload"],
            path_params={"env": environment, "path": namespace, "name": name},
            json=body,
        )
        data = response.json()
        return TableUpload(
            self._transport,
            environment,
            qualified_name,
            data["upload_id"],
            data["part_max_bytes"],
            _when(data.get("expires_at")),
        )

    def upload_limit(self) -> int | None:
        """Ask the server for the largest Arrow body one write may send.

        Returns
        -------
        int or None
            `LAKANA_APPEND__MAX_BYTES` of the server, or `None` when it does not say (an older
            server); its own 413 then applies.

        Raises
        ------
        lakana.errors.LakanaConnectionError
            If the server could not be reached.
        """
        try:
            response = self._transport.request(ROUTES["info"], retry=False)
        except LakanaConnectionError:
            raise
        except LakanaError:
            return None
        try:
            data = response.json()
        except ValueError:
            return None
        value = data.get("upload_max_bytes") if isinstance(data, dict) else None
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            return None
        return value

    def load(
        self,
        environment: str,
        qualified_name: str,
        data: pa.Table | pa.RecordBatch | object,
        *,
        write: str = "replace",
        expected_snapshot_id: int | str | None = None,
        break_glass_reason: str | None = None,
        dry_run: bool = False,
    ) -> LoadResult:
        """Load rows into a table of the bronze layer, as `lakana load` does.

        The server refuses a table whose first namespace segment is not `bronze`, before it
        reads the rows, with a `ValidationError` that says to load into `bronze.<name>` and
        transform it with an asset. Loads are for one-off files; anything that runs again
        belongs in an asset. Never retried on a conflict: a load always names the snapshot it
        expects.

        Parameters
        ----------
        environment
            The environment name.
        qualified_name
            Dot-joined `"bronze.table"` (or a deeper `"bronze.…"`) name.
        data
            The rows: a `pa.Table`, a `pa.RecordBatch`, or anything `pyarrow.table()`
            accepts. For a dry run, an empty table of the schema to check.
        write
            ``replace`` (the default) or ``append``. A first load (``expected_snapshot_id=
            "none"``) creates the table whichever is given.
        expected_snapshot_id
            The table's current snapshot as you read it (`Table.snapshot_id`), or ``"none"``
            for a table that does not exist yet, which the load then creates. Without it, a
            missing table is a `NotFound` that says to pass ``"none"``.
        break_glass_reason
            Write to a protected environment outside a run: 10-500 characters, needs
            `MANAGE_ENVIRONMENT`, audited.
        dry_run
            Run every check, the schema against an existing table included, and write nothing.

        Returns
        -------
        LoadResult
            What was written, and whether the table was created.

        Raises
        ------
        lakana.errors.ValidationError
            For a target outside bronze, or rows the table refuses.
        lakana.errors.NotFound
            If the namespace does not exist (the message names the command that creates it),
            or the table does not and `expected_snapshot_id` is not ``"none"`` (the message
            says to pass it).
        lakana.errors.PermissionDenied
            Without `WRITE_TABLE`, without `CREATE_TABLE` for a first load, or in a protected
            environment without `break_glass_reason` and `MANAGE_ENVIRONMENT`; a dry run is
            refused the same way.
        lakana.errors.Conflict
            If the table's snapshot is no longer `expected_snapshot_id`.
        """
        params: dict[str, object] = {"write": write, "dry_run": "true" if dry_run else "false"}
        if expected_snapshot_id is not None:
            params["expected_snapshot_id"] = str(expected_snapshot_id)
        if break_glass_reason is not None:
            params["break_glass_reason"] = break_glass_reason
        body = self._send_arrow(
            "tables.load", environment, qualified_name, data, params, retry_conflict=False
        ).json()
        return LoadResult(
            snapshot_id=body["snapshot_id"],
            rows=body["rows"],
            created=body["created"],
            dry_run=body["dry_run"],
        )

    def merge(
        self,
        environment: str,
        qualified_name: str,
        data: pa.Table | pa.RecordBatch | object,
        *,
        key: str | Sequence[str],
        sources: Sequence[str] | None = None,
        source_versions: Mapping[str, int | Sequence[int]] | None = None,
        break_glass_reason: str | None = None,
        expected_snapshot_id: int | str | None = None,
    ) -> MergeResult:
        """Merge rows into a managed table on a key.

        A row whose `key` matches a row of the table replaces it; any other row is inserted;
        nothing is deleted. One snapshot: readers see the table before or after, never a half.
        The rows must not repeat a key and no key may be null; a key that matches two rows of
        the table is refused too. Needs `WRITE_TABLE` and `READ_TABLE`, and is refused while a
        row filter or column mask on the table applies to you. A key of several columns takes
        at most 5,000 rows per call. Serialised, sent and retried exactly like `append`, and a
        timeout is just as ambiguous here (a merge sent twice is harmless: the second changes
        nothing).

        Parameters
        ----------
        environment
            The environment name.
        qualified_name
            Dot-joined `"namespace.table"` name.
        data
            The rows: a `pa.Table`, a `pa.RecordBatch`, or anything `pyarrow.table()`
            accepts.
        key
            The column, or the columns, that identify a row.
        sources
            Dotted names of the tables `data` was derived from, recorded as lineage. Each must
            exist and be readable by the caller.
        source_versions
            The version (or a sequence of versions) of each artifact source, by dotted name,
            when the caller read specific ones.
        break_glass_reason
            Write to a protected environment outside a run: 10-500 characters, needs
            `MANAGE_ENVIRONMENT`, audited. The next run of the deployed code may overwrite
            the fix.
        expected_snapshot_id
            The table's current snapshot as you read it (`Table.snapshot_id`), or ``"none"``
            for "no snapshot yet". The merge commits only while that still holds; otherwise
            `Conflict` is raised and nothing is retried. ``"none"`` also creates a missing
            table from `data`.


        Returns
        -------
        MergeResult
            The committed snapshot's id and how many rows were inserted and updated.

        Raises
        ------
        ValueError
            If `key` names no column; nothing is sent.
        lakana.errors.NotFound
            If the table or a source does not exist.
        lakana.errors.PermissionDenied
            If the caller may not write the table or read a source.
        lakana.errors.Conflict
            If a second attempt, after one retry, still conflicts; or at once when
            `expected_snapshot_id` no longer matches.
        lakana.errors.ValidationError
            If a key column is missing, a key is null or repeats (the message gives the count
            of rows, never a value), a key of several columns comes with more than 5,000 rows,
            `data` does not match the table, or a row filter or column mask applies to you.
        """
        columns = [key] if isinstance(key, str) else list(key)
        if not columns:
            raise ValueError('A merge needs at least one key column: pass key="id".')
        params: dict[str, object] = {"key": columns}
        _write_params(params, sources, source_versions, break_glass_reason, expected_snapshot_id)
        response = self._send_arrow(
            "tables.merge",
            environment,
            qualified_name,
            data,
            params,
            retry_conflict=expected_snapshot_id is None,
        )
        body = response.json()
        return MergeResult(
            snapshot_id=body["snapshot_id"],
            rows_inserted=body["rows_inserted"],
            rows_updated=body["rows_updated"],
        )

    def history(
        self,
        environment: str,
        qualified_name: str,
        data: pa.Table | pa.RecordBatch | object,
        *,
        key: str | Sequence[str],
        valid_from: str | None = None,
        close_missing: bool = False,
        sources: Sequence[str] | None = None,
        source_versions: Mapping[str, int | Sequence[int]] | None = None,
        break_glass_reason: str | None = None,
        expected_snapshot_id: int | str | None = None,
    ) -> HistoryResult:
        """Keep the versions of a dimension's rows: send the current state of every row.

        Against the table's open versions, a new key opens a version, a key whose values changed
        closes its version and opens a new one, and an unchanged key is left alone; with
        `close_missing`, a key the rows lack is closed. Nothing is deleted. One snapshot. A
        Python asset with ``write="history"`` calls this for you. A key's first version always
        starts at 0001-01-01 UTC, so that every row of a fact finds it; a later version sent by
        hand starts at the time of the call unless `valid_from` names a column. Needs `WRITE_TABLE`
        and `READ_TABLE`, and is refused while a row filter or column mask on the table applies
        to you. Serialised, sent and retried exactly like `merge` (a write sent twice changes
        nothing the second time).

        Parameters
        ----------
        environment
            The environment name.
        qualified_name
            Dot-joined `"namespace.table"` name.
        data
            The rows: a `pa.Table`, a `pa.RecordBatch`, or anything `pyarrow.table()` accepts.
        key
            The column, or the columns, that identify a row (the natural key).
        valid_from
            The column each later version's start is read from (a date or a timestamp), or `None`
            for the time the call's run began; a key's first version starts at 0001-01-01 UTC
            either way.
        close_missing
            Close the open version of each key the rows lack.
        sources
            Dotted names of the tables `data` was derived from, recorded as lineage.
        source_versions
            The version (or a sequence of versions) of each artifact source, by dotted name.
        break_glass_reason
            Write to a protected environment outside a run: 10-500 characters, audited.
        expected_snapshot_id
            The table's current snapshot as you read it, or ``"none"``, which also creates a
            missing table with every row as an open version.

        Returns
        -------
        HistoryResult
            The committed snapshot's id and the counts.

        Raises
        ------
        ValueError
            If `key` names no column; nothing is sent.
        lakana.errors.NotFound
            If the table or a source does not exist.
        lakana.errors.PermissionDenied
            If the caller may not write or read the table or read a source.
        lakana.errors.Conflict
            If a second attempt, after one retry, still conflicts; or at once when
            `expected_snapshot_id` no longer matches.
        lakana.errors.ValidationError
            For what a history write refuses (the message gives counts, never values).
        """
        columns = [key] if isinstance(key, str) else list(key)
        if not columns:
            raise ValueError('A history write needs at least one key column: pass key="id".')
        params: dict[str, object] = {"key": columns}
        if valid_from is not None:
            params["valid_from"] = valid_from
        if close_missing:
            params["close_missing"] = "true"
        _write_params(params, sources, source_versions, break_glass_reason, expected_snapshot_id)
        response = self._send_arrow(
            "tables.history",
            environment,
            qualified_name,
            data,
            params,
            retry_conflict=expected_snapshot_id is None,
        )
        body = response.json()
        return HistoryResult(
            snapshot_id=body["snapshot_id"],
            versions_opened=body["versions_opened"],
            versions_closed=body["versions_closed"],
            closed_missing=body["closed_missing"],
            created=body["created"],
            versions_filled=body.get("versions_filled", 0),
            columns_added=tuple(body.get("columns_added", ())),
        )

    def lineage(
        self,
        environment: str,
        qualified_name: str,
        *,
        direction: str = "upstream",
        depth: int = 3,
    ) -> Lineage:
        """Walk a table's persisted lineage.

        Nodes the caller can't read are left out and counted in
        `hidden_nodes`; the walk never passes through one.

        Parameters
        ----------
        environment
            The environment name.
        qualified_name
            Dot-joined `"namespace.table"` name.
        direction
            `"upstream"` (what fed it) or `"downstream"` (what it fed).
        depth
            Hops to walk, 1 to 10.

        Returns
        -------
        Lineage
            The graph.

        Raises
        ------
        lakana.errors.NotFound
            If the table does not exist.
        lakana.errors.PermissionDenied
            If the caller can't read the table.
        lakana.errors.ValidationError
            If `direction` or `depth` is out of range.
        """
        namespace, name = _split_namespace_table(qualified_name)
        response = self._transport.request(
            ROUTES["tables.lineage"],
            path_params={"env": environment, "path": namespace, "name": name},
            params={"direction": direction, "depth": depth},
        )
        return _lineage_from_json(response.json())

    def references(self, environment: str, qualified_name: str) -> TableReferences:
        """Show what a table's header says it references, and which tables reference it.

        These are the references the model declares (`references:`), not lineage. A reference
        whose target, or whose referencing table, you may not read is counted, never named.

        Parameters
        ----------
        environment
            The environment name.
        qualified_name
            Dot-joined `"namespace.table"` name.

        Returns
        -------
        TableReferences
            Outgoing and incoming references.

        Raises
        ------
        lakana.errors.NotFound
            If the table does not exist.
        lakana.errors.PermissionDenied
            If you may not read the table.
        """
        namespace, name = _split_namespace_table(qualified_name)
        response = self._transport.request(
            ROUTES["tables.references"],
            path_params={"env": environment, "path": namespace, "name": name},
        )
        return _references_from_json(response.json())

    def maintain(
        self,
        environment: str,
        qualified_name: str,
        *,
        keep_days: int = 7,
        keep_last: int = 5,
        dry_run: bool = False,
        older_than_hours: int = 72,
    ) -> QueryRun:
        """Queue maintenance for a table: expire old snapshots, delete orphans.

        A worker runs it; poll the returned handle, whose finished status
        carries `maintenance["report"]`. The report's `conflict` is `True`
        when the table changed during maintenance and nothing was applied
        (retry); its `note` says in words why part of the run was skipped;
        its `tags_removed` lists the tags of failed checks (older than seven
        days) that were removed.

        Parameters
        ----------
        environment
            The environment name.
        qualified_name
            Dot-joined `"namespace.table"` name.
        keep_days
            Snapshots younger than this many days are kept.
        keep_last
            The most recent this many snapshots are kept.
        dry_run
            Report what would happen without changing anything.
        older_than_hours
            Unreferenced files younger than this many hours are never deleted
            (default 72, at least 1, at most 87600).

        Returns
        -------
        QueryRun
            A handle to the maintenance run.

        Raises
        ------
        lakana.errors.NotFound
            If the table does not exist.
        lakana.errors.PermissionDenied
            Without MAINTAIN_TABLE on the table or SUBMIT_QUERY on the
            environment.
        lakana.errors.ValidationError
            If `keep_days` is negative, `keep_last` is below 1, or
            `older_than_hours` is outside 1 to 87600.
        """
        namespace, name = _split_namespace_table(qualified_name)
        response = self._transport.request(
            ROUTES["tables.maintain"],
            path_params={"env": environment, "path": namespace, "name": name},
            json={
                "keep_days": keep_days,
                "keep_last": keep_last,
                "dry_run": dry_run,
                "older_than_hours": older_than_hours,
            },
        )
        return QueryRun(self._transport, id=response.json()["query_id"], environment=environment)

    def compact(self, environment: str, qualified_name: str, *, dry_run: bool = False) -> QueryRun:
        """Queue a compaction: write the rows of a table's small files into fewer, larger ones.

        No row changes, and a table without small files stays as it is. A worker runs it; poll
        the returned handle, whose finished status carries `maintenance["report"]` with
        `files_before`, `files_after`, `rows`, `bytes_before`, `bytes_after` and `snapshots`.
        Its `note` says in words why files were left as they are; its `conflict` is `True` when
        it gave way to a load of the table, so that it is worth another try.

        Parameters
        ----------
        environment
            The environment name.
        qualified_name
            Dot-joined `"namespace.table"` name.
        dry_run
            Report what would happen without changing anything; `files_after` is an estimate.

        Returns
        -------
        QueryRun
            A handle to the maintenance run.

        Raises
        ------
        lakana.errors.Conflict
            While a worker of an older release is running.
        lakana.errors.NotFound
            If the table does not exist.
        lakana.errors.PermissionDenied
            Without MAINTAIN_TABLE on the table or SUBMIT_QUERY on the
            environment.
        lakana.errors.ValidationError
            If it is an artifact.
        """
        namespace, name = _split_namespace_table(qualified_name)
        response = self._transport.request(
            ROUTES["tables.compact"],
            path_params={"env": environment, "path": namespace, "name": name},
            json={"dry_run": dry_run},
        )
        return QueryRun(self._transport, id=response.json()["query_id"], environment=environment)

    def rename(
        self,
        environment: str,
        table: str,
        new_name: str,
        *,
        break_glass_reason: str | None = None,
    ) -> str:
        """Give a table, view or external table a new name in its namespace.

        No data moves, and the table keeps its grants, row filters, column masks and history.
        Needs `DROP_TABLE` on the table and `CREATE_TABLE` on the new name. A table a deployed
        project builds is renamed in git instead.

        Parameters
        ----------
        environment
            The environment name.
        table
            Dot-joined `"namespace.table"` name, such as `"gold.sales.orders"`.
        new_name
            The new name, without a dot.
        break_glass_reason
            Write to a protected environment outside a run: 10-500 characters, needs
            `MANAGE_ENVIRONMENT`, audited.

        Returns
        -------
        str
            The new dotted name.

        Raises
        ------
        lakana.errors.ValidationError
            If `table` names no namespace, or the server refuses `new_name`.
        lakana.errors.NotFound
            If the table does not exist, or is an artifact.
        lakana.errors.Conflict
            If the new name is taken, or a deployed project builds the table or declares the
            new name.
        lakana.errors.PermissionDenied
            Without the rights to drop the table and create the new name.
        """
        parts = table.split(".")
        if len(parts) < 2:
            raise ValidationError("Name the table by its namespace and its name.")
        body: dict[str, object] = {
            "namespace": parts[:-1],
            "name": parts[-1],
            "new_name": new_name,
        }
        if break_glass_reason is not None:
            body["break_glass_reason"] = break_glass_reason
        response = self._transport.request(
            ROUTES["tables.rename"], path_params={"env": environment}, json=body
        )
        return str(response.json()["name"])

    def preview(self, environment: str, qualified_name: str) -> QueryRun:
        """Queue a preview of a table's first 100 rows, read as you.

        A worker runs it as a query of yours, so your row filters and column masks apply. Poll
        the returned handle, then read the rows with `QueryRun.page()`, whose `masked_columns`
        names the columns that were masked for you.

        Parameters
        ----------
        environment
            The environment name.
        qualified_name
            Dot-joined `"namespace.table"` name.

        Returns
        -------
        QueryRun
            A handle to the preview run.

        Raises
        ------
        lakana.errors.NotFound
            If the table does not exist.
        lakana.errors.PermissionDenied
            Without the right to run queries in the environment, or to read the table.
        lakana.errors.Conflict
            If the name is an artifact's, which holds files, not rows.
        """
        namespace, name = _split_namespace_table(qualified_name)
        response = self._transport.request(
            ROUTES["tables.preview"],
            path_params={"env": environment, "path": namespace, "name": name},
        )
        return QueryRun(self._transport, id=response.json()["query_id"], environment=environment)

    def definition(self, environment: str, qualified_name: str) -> TableDefinition:
        """Say where the environment's current deployment defines a table.

        The answer is the deployed commit's file and line, never the branch head's, and a link
        to the line on the repository's git host when one can be built.

        Parameters
        ----------
        environment
            The environment name.
        qualified_name
            Dot-joined `"namespace.table"` name.

        Returns
        -------
        TableDefinition
            The location; `defined` is `False` for a table created or renamed outside a
            project.

        Raises
        ------
        lakana.errors.NotFound
            If the environment does not exist, or a table you may read is gone (dropped).
        lakana.errors.PermissionDenied
            If the table does not exist or you may not read it: the two answers are the same.
        """
        namespace, name = _split_namespace_table(qualified_name)
        response = self._transport.request(
            ROUTES["tables.definition"],
            path_params={"env": environment, "path": namespace, "name": name},
        )
        return TableDefinition(**_definition_fields(TableDefinition, response.json()))

    def definition_file(self, environment: str, qualified_name: str) -> TableDefinitionFile:
        """Read the file that defines a table, as the current deployment recorded it.

        The text is returned only to someone who may read the environment and every table the
        file uses, without a row filter or column mask; anyone else gets the location and a
        `reason`. Reading the text is recorded in the audit log.

        Parameters
        ----------
        environment
            The environment name.
        qualified_name
            Dot-joined `"namespace.table"` name.

        Returns
        -------
        TableDefinitionFile
            The location with the text, or with the `reason` and `message` it is not shown.

        Raises
        ------
        lakana.errors.NotFound
            If the environment does not exist, or a table you may read is gone (dropped).
        lakana.errors.PermissionDenied
            If the table does not exist or you may not read it: the two answers are the same.
        lakana.errors.ServerError
            With status 503 when the read could not be recorded in the audit log; try again.
        """
        namespace, name = _split_namespace_table(qualified_name)
        response = self._transport.request(
            ROUTES["tables.definition_file"],
            path_params={"env": environment, "path": namespace, "name": name},
        )
        return TableDefinitionFile(**_definition_fields(TableDefinitionFile, response.json()))

    def _send_arrow(
        self,
        route: str,
        environment: str,
        qualified_name: str,
        data: pa.Table | pa.RecordBatch | object,
        params: dict[str, object],
        retry_conflict: bool = True,
    ) -> httpx.Response:
        """Serialise `data` as an Arrow IPC stream and send it, retrying once on a conflict.

        Parameters
        ----------
        route
            `"tables.append"`, `"tables.replace"`, `"tables.merge"`, `"tables.history"` or
            `"tables.load"`.
        environment
            The environment name.
        qualified_name
            Dot-joined `"namespace.table"` name.
        data
            The rows.
        params
            Query parameters.
        retry_conflict
            Retry once on a `Conflict`; off when the caller gave a
            precondition, because the conflict is then the answer.

        Returns
        -------
        httpx.Response
            The successful response.

        Raises
        ------
        Conflict
            If the write conflicts twice, or once when `retry_conflict` is off.
        """
        namespace, name = _split_namespace_table(qualified_name)
        body = _serialize_ipc_stream(_prepared(data, route))
        path_params = {"env": environment, "path": namespace, "name": name}
        headers = {"Content-Type": _APPEND_CONTENT_TYPE}
        try:
            return self._transport.request(
                ROUTES[route],
                path_params=path_params,
                params=params,
                content=body,
                headers=headers,
                timeout=_APPEND_TIMEOUT_SECONDS,
            )
        except Conflict:
            if not retry_conflict:
                raise
            return self._transport.request(
                ROUTES[route],
                path_params=path_params,
                params=params,
                content=body,
                headers=headers,
                timeout=_APPEND_TIMEOUT_SECONDS,
            )
