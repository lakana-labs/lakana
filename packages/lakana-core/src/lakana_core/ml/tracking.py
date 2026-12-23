"""A model's params and metrics as rows of two tables, queryable in SQL.

Every model version's params and metrics are appended, one row each, to two Iceberg tables in the
model's namespace: ``<model>__params`` and ``<model>__metrics`` (`tracking_names`). They are
ordinary tables: a grant on the namespace covers them as it covers the model (a grant on the model
alone does not), row filters and column masks apply, every write is audited (`TABLE_WRITE`) and
has its lineage edge from the model at that version.

**Who writes them.** Only the model commit (`lakana_core.ml.service.MlModelService.commit_model`),
after the version's transaction, as the model's own running task and under
`WriteOperation.MODEL_TRACKING`: the deploy declares the two names as the model asset's
(`lakana_core.projects.manifest.entry_tracking`), the task token may create and write them
(`BoundTask.tracking`), and the protected-write guard refuses every other write to them, from
anyone (`lakana_core.runs.lockdown.TRACKING_MESSAGE`). The rows come from the version's stored
record, which the server checked, never from the request.

**Exactly once.** A version's rows are in a table when a lineage edge from the model at that
version to the table exists: the edge commits in the same transaction as the Iceberg snapshot.
A repeated commit (`write_tracking` again) therefore appends only what is missing, and a write
lost between the commit and its answer is not appended twice. Each append is pinned to the
snapshot the table had before the edge was looked for, so two commits of one version that write
at the same time append once: the second fails its pin, tries again and finds the edge.

**Whose table.** A table the model commit creates carries the model's mark
(`TRACKING_OF_PROPERTY`, the artifact's id, in the create's own commit), and the record keeps the
id of each table it was written to (`MlModelVersion.params_table_id`, `metrics_table_id`). Either
makes an existing table the model's own (`owns_table`), at the next write and at the next deploy
(`DeployService._tracking_fits`); nothing a user can write sets either. A tracking write never
records or appends to any other table under the name: it refuses (`TRACKING_NOT_OWN`).

**Refused before the version.** The model commit checks, before it stores the version, what the
write will check (`check_tracking`): the run's rights on the two tables and whose they are. A
refusal there stores nothing, and the harness does not retry it; a refusal of the write after the
version is stored is answered as a refusal too (`TRACKING_REFUSED`). Only a failure that another
attempt may not meet (storage, a lost race) leaves the version answering untracked.

**What deleting keeps.** Nothing here is ever deleted with a version: a version deleted by hand
or by `keep_versions` keeps its rows, as it keeps its record.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING

import pyarrow as pa
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from lakana_core.auth import Action, AuthorizationService, PrincipalRef, Securable
from lakana_core.catalog.identity import resolve_table_id
from lakana_core.catalog.writes import LineageSource
from lakana_core.errors import (
    AlreadyExistsError,
    ConflictError,
    PermissionDenied,
    ValidationError,
)
from lakana_core.identifiers import TableRef, shown
from lakana_core.models import LineageEdge, MlModelVersion
from lakana_core.models.query_run import WriteMode
from lakana_core.projects.asset_model import TRACKING_OF_PROPERTY, tracking_names
from lakana_core.runs.lockdown import WriteOperation

if TYPE_CHECKING:
    from lakana_core.catalog.service import CatalogService

__all__ = [
    "METRICS_SCHEMA",
    "PARAMS_SCHEMA",
    "TRACKING_CLASH",
    "TRACKING_EXISTS",
    "TRACKING_NOT_GRANTED",
    "TRACKING_NOT_GRANTED_CODE",
    "TRACKING_NOT_OWN",
    "TRACKING_NOT_OWN_CODE",
    "TRACKING_OF_PROPERTY",
    "TRACKING_REFUSED",
    "TRACKING_REFUSED_CODE",
    "TRACKING_TAKEN",
    "TRACKING_UNREADABLE",
    "check_tracking",
    "is_tracked",
    "owns_table",
    "records_table",
    "tracked_state",
    "tracking_names",
    "write_tracking",
]

_COMMON = (
    pa.field("version", pa.int32(), nullable=False),
    pa.field("run_id", pa.string()),
    pa.field("commit_sha", pa.string()),
    pa.field("name", pa.string(), nullable=False),
)
_RECORDED_AT = pa.field("recorded_at", pa.timestamp("us", tz="UTC"), nullable=False)

PARAMS_SCHEMA = pa.schema(
    [
        *_COMMON,
        pa.field("value", pa.string(), nullable=False),
        pa.field("number", pa.float64()),
        _RECORDED_AT,
    ]
)
"""One row per param of a version: its text, and its number when it is one (not for true/false)."""

METRICS_SCHEMA = pa.schema(
    [*_COMMON, pa.field("value", pa.float64(), nullable=False), _RECORDED_AT]
)
"""One row per metric of a version."""

TRACKING_CLASH = (
    "`{name}` holds the {what} of the model `{model}` and is written by Lakana; rename the asset "
    "that declares `{name}`, or the model."
)
"""The deploy's refusal of an asset whose name is a model's table of params or metrics."""

TRACKING_EXISTS = (
    "`{name}` already exists in {environment} as {kind}, and Lakana writes the {what} of the "
    "model `{model}` there; drop it first, or rename the model."
)
"""The deploy's refusal of a model whose table of params or metrics is taken by another object."""

TRACKING_TAKEN = (
    "`{name}` is taken in {environment}, and Lakana writes the {what} of the model `{model}` "
    "there; rename the model, or ask whoever may read `{name}` to drop it."
)
"""`TRACKING_EXISTS` for a deployer who may not read the object: it says only that the name is
taken."""

TRACKING_UNREADABLE = (
    "`{name}` exists in {environment}, but its metadata cannot be read, so Lakana cannot tell "
    "whether it is a table of the model `{model}`. Ask the operator to check the files of "
    "{environment}'s storage, then deploy again."
)
"""The deploy's refusal when a table under a tracking name has metadata that is missing or broken,
for those who may read the table; anyone else is told `TRACKING_TAKEN`."""

DROPPED_UNREADABLE = (
    "`{name}` was dropped in {environment}, but its metadata cannot be read, so Lakana cannot tell "
    "whether it held the params or metrics of a model. Ask the operator to check the files of "
    "{environment}'s storage, or rename the asset."
)
"""The deploy's refusal of an asset under a reserved name whose dropped table has metadata that is
missing or broken, for those who may read that name; anyone else is told that the name is
reserved."""

STORAGE_SECRET_UNUSABLE = (  # nosec B105 -- an error message, not a credential
    "The storage credentials of environment '{environment}' could not be loaded, so no table was "
    "read: the secret they come from is missing or revoked, or no secrets master key is "
    "configured. Ask the operator to set the storage secret again, then deploy again."
)
"""The deploy's refusal when a table must be read and the environment's storage secret is missing,
for those who may read the table. Neither the secret's name nor a value is in it."""

NAME_UNCHECKED = (
    "`{name}` could not be checked, because the storage of {environment} could not be read. Deploy "
    "again in a moment; if it keeps failing, tell the operator."
)
"""What a deployer who may not read a table is told when the environment's storage could not be
read at all: neither what holds the name nor what is wrong with the storage. `TRACKING_TAKEN`
would ask for a table to be dropped that may be the model's own."""

TRACKING_NOT_OWN = (
    "{name} holds a table that the model {model} did not create; its params and metrics are "
    "not written there. Drop or rename that table, then run the asset again."
)
"""Why a tracking write refuses a table under a model's tracking name that is not the model's."""

TRACKING_NOT_GRANTED = (
    "The run principal lacks CREATE_TABLE or WRITE_TABLE on `{name}`, where Lakana writes the "
    "{what} of the model `{model}`, so no version was stored. Give the run principal "
    "CREATE_TABLE and WRITE_TABLE on the model's namespace (a role on the namespace or the "
    "environment does), then run the asset again."
)
"""The model commit's refusal, before the version is stored, of a principal that may not write
the model's tables (`check_tracking`): another attempt would be refused the same way. It does not
say which right is missing, which would tell whether the table exists."""

TRACKING_NOT_GRANTED_CODE = "model_tracking_not_granted"
"""`TRACKING_NOT_GRANTED`'s code."""

TRACKING_NOT_OWN_CODE = "model_tracking_not_own"
"""`TRACKING_NOT_OWN`'s code."""

TRACKING_REFUSED = (
    "Version {version} of the model `{model}` is stored, but its params and metrics were not "
    "written to their tables: {cause} The version stays stored and untracked, and this attempt "
    "is not retried; delete the version by hand if you do not want it."
)
"""The model commit's answer when the tracking write of a stored version is refused (a refusal
of the catalog or the guard, not a lost race or a storage failure)."""

TRACKING_REFUSED_CODE = "model_tracking_refused"
"""`TRACKING_REFUSED`'s code: unlike the other two, a version is stored."""

_ATTEMPTS = 3
"""Appends tried per table when another writer committed first (the other version's rows)."""


def is_tracked(row: MlModelVersion) -> bool:
    """Say whether a version's params and metrics are in their tables.

    Parameters
    ----------
    row
        The version's record.

    Returns
    -------
    bool
        `True` when both tables were written for it (a snapshot id, or ``0`` for nothing to add).
    """
    return row.params_snapshot_id is not None and row.metrics_snapshot_id is not None


def tracked_state(row: MlModelVersion) -> bool | None:
    """Say what a reader is told about a version's rows in the two tables.

    Parameters
    ----------
    row
        The version's record.

    Returns
    -------
    bool or None
        `None` for a version stored before its params and metrics went to tables (migration
        0099), which are never written; otherwise `is_tracked`.
    """
    return is_tracked(row) if row.tracking_due else None


def _param_row(name: str, value: str | int | float | bool) -> tuple[str, str, float | None]:
    """Spell one param as its row's `name`, `value` and `number`.

    Parameters
    ----------
    name
        The param's name.
    value
        Its value, as the record stores it.

    Returns
    -------
    tuple
        The name, the value as text (``true``/``false`` for a boolean) and the value as a number
        (`None` for a text or a boolean).
    """
    if isinstance(value, bool):
        return name, "true" if value else "false", None
    if isinstance(value, int):
        return name, str(value), float(value)
    if isinstance(value, float):
        return name, repr(value), value
    return name, value, None


@dataclass(frozen=True)
class _Version:
    """What every row of one version carries.

    Parameters
    ----------
    model
        The model's dotted name.
    artifact_id
        Its artifact's id, the lineage source.
    version
        The version's number.
    run_id
        The run that stored it, as text.
    commit_sha
        The commit it was trained from.
    recorded_at
        When the version was stored.
    """

    model: str
    artifact_id: uuid.UUID
    version: int
    run_id: str | None
    commit_sha: str | None
    recorded_at: datetime


def _batch(
    schema: pa.Schema, version: _Version, rows: Sequence[tuple[str, object, object]]
) -> pa.RecordBatch:
    """Build the rows of one version for one table.

    Parameters
    ----------
    schema
        `PARAMS_SCHEMA` or `METRICS_SCHEMA`.
    version
        The version.
    rows
        Name, value and (for params) number of each row.

    Returns
    -------
    pyarrow.RecordBatch
        The batch.
    """
    columns: dict[str, list[object]] = {
        "version": [version.version] * len(rows),
        "run_id": [version.run_id] * len(rows),
        "commit_sha": [version.commit_sha] * len(rows),
        "name": [row[0] for row in rows],
        "value": [row[1] for row in rows],
        "recorded_at": [version.recorded_at] * len(rows),
    }
    if "number" in schema.names:
        columns["number"] = [row[2] for row in rows]
    return pa.RecordBatch.from_pydict(columns, schema=schema)


def _written_at(session: Session, version: _Version, table_id: uuid.UUID) -> int | None:
    """Find the snapshot that added a version's rows to a table, from its lineage edge.

    Parameters
    ----------
    session
        Database session.
    version
        The version.
    table_id
        The table's id.

    Returns
    -------
    int or None
        The snapshot; `None` when the rows were never added.
    """
    return session.scalars(
        select(LineageEdge.target_snapshot_id)
        .where(
            LineageEdge.source_table_id == version.artifact_id,
            LineageEdge.source_snapshot_id == version.version,
            LineageEdge.target_table_id == table_id,
        )
        .limit(1)
    ).first()


def _write_table(
    session: Session,
    catalog: CatalogService,
    p: PrincipalRef,
    ref: TableRef,
    schema: pa.Schema,
    version: _Version,
    rows: Sequence[tuple[str, object, object]],
) -> tuple[int, uuid.UUID]:
    """Append one version's rows to one table, unless they are there, creating the table.

    Another writer that committed first (another version's rows, or the table's creation) is
    met by reading the table again, up to `_ATTEMPTS` times in all.

    Parameters
    ----------
    session
        Database session.
    catalog
        The catalog that writes.
    p
        The model's task.
    ref
        The table.
    schema
        Its schema.
    version
        The version.
    rows
        The rows.

    Returns
    -------
    tuple
        The snapshot that holds them (``0`` when there was nothing to add) and the table's id.

    Raises
    ------
    lakana_core.errors.LakanaError
        Whatever the write raised; `ConflictError` or `AlreadyExistsError` on the last race.
    """
    for _ in range(_ATTEMPTS - 1):
        try:
            return _write_once(session, catalog, p, ref, schema, version, rows)
        except (AlreadyExistsError, ConflictError):
            continue
    return _write_once(session, catalog, p, ref, schema, version, rows)


def _write_once(
    session: Session,
    catalog: CatalogService,
    p: PrincipalRef,
    ref: TableRef,
    schema: pa.Schema,
    version: _Version,
    rows: Sequence[tuple[str, object, object]],
) -> tuple[int, uuid.UUID]:
    """Try once to append one version's rows to one table (`_write_table`).

    The append is pinned to the snapshot the table had *before* its lineage was searched for
    the version's edge: a writer of the same rows that commits in between makes the append
    fail (`ConflictError`), and the next try finds its edge instead of writing them twice. The
    ownership, the edge and the pin are all of the one table found first: when the name holds
    another table by the time its state is read, the try fails and the next one starts over.

    Parameters
    ----------
    session
        Database session.
    catalog
        The catalog that writes.
    p
        The model's task.
    ref
        The table.
    schema
        Its schema.
    version
        The version.
    rows
        The rows.

    Returns
    -------
    tuple
        The snapshot that holds them, found by their lineage edge or made now (``0`` when there
        was nothing to add), and the table's id.

    Raises
    ------
    ValidationError
        `TRACKING_NOT_OWN` when a table holds the name that is not the model's (`owns_table`):
        nothing is recorded or written.
    ConflictError
        When the table was dropped and created again meanwhile, or another writer committed.
    """
    table_id = resolve_table_id(session, ref.environment, ref.namespace.joined(), ref.name)
    pin = None
    if table_id is not None:
        state = catalog._tracking_state(ref)
        if state is not None and state[0].table_id != table_id:
            raise ConflictError(f"{shown(ref.dotted())} was dropped and created again; retry.")
        if state is None or not owns_table(session, version.artifact_id, table_id, state[1]):
            raise ValidationError(
                TRACKING_NOT_OWN.format(name=shown(ref.dotted()), model=shown(version.model)),
                code=TRACKING_NOT_OWN_CODE,
            )
        pin = state[0]
        found = _written_at(session, version, table_id)
        if found is not None:
            return found, table_id
        if not rows:
            return 0, table_id
    result = catalog.write_batches(
        p,
        ref,
        mode=WriteMode.CREATE if table_id is None else WriteMode.APPEND,
        schema=schema,
        batches=[_batch(schema, version, rows)] if rows else [],
        sources=[LineageSource(version.artifact_id, version.model, version.version)],
        pin=pin,
        guard_as=WriteOperation.MODEL_TRACKING,
        properties={TRACKING_OF_PROPERTY: str(version.artifact_id)},
    )
    return (0 if result.snapshot_id is None else result.snapshot_id), result.table_id


def owns_table(
    session: Session,
    artifact_id: uuid.UUID,
    table_id: uuid.UUID,
    properties: Mapping[str, str],
) -> bool:
    """Say whether a table under a model's tracking name is that model's own.

    Parameters
    ----------
    session
        Database session.
    artifact_id
        The model's artifact.
    table_id
        The table.
    properties
        The table's properties.

    Returns
    -------
    bool
        `True` when the table carries the model's mark (`TRACKING_OF_PROPERTY`, set only when
        the model commit created it: no client sets or removes a ``lakana.*`` property), or a
        version of the model records it as written (`params_table_id`, `metrics_table_id`).
        Any other table, whoever made it, is not.
    """
    if properties.get(TRACKING_OF_PROPERTY) == str(artifact_id):
        return True
    return records_table(session, artifact_id, table_id)


def records_table(session: Session, artifact_id: uuid.UUID, table_id: uuid.UUID) -> bool:
    """Say whether a version of a model records a table as one it was written to.

    Read from the database alone, so it answers while the storage is down.

    Parameters
    ----------
    session
        Database session.
    artifact_id
        The model's artifact.
    table_id
        The table.

    Returns
    -------
    bool
        `True` when a version has it as its `params_table_id` or `metrics_table_id`.
    """
    recorded = session.scalars(
        select(MlModelVersion.id)
        .where(
            MlModelVersion.artifact_id == artifact_id,
            or_(
                MlModelVersion.params_table_id == table_id,
                MlModelVersion.metrics_table_id == table_id,
            ),
        )
        .limit(1)
    ).first()
    return recorded is not None


def check_tracking(
    session: Session,
    catalog: CatalogService,
    authz: AuthorizationService,
    p: PrincipalRef,
    ref: TableRef,
    artifact_id: uuid.UUID,
) -> None:
    """Refuse, before a version is stored, a model commit whose tracking write would be refused.

    The checks are those `write_tracking` meets for each table, in its order: the action on
    the table (`CREATE_TABLE` while it does not exist, else `WRITE_TABLE`), then whose table it
    is. A refusal here stores no version, so an attempt the harness does not retry leaves
    nothing behind.

    Parameters
    ----------
    session
        Database session.
    catalog
        The catalog that writes.
    authz
        The authorization the catalog uses.
    p
        The model's running task.
    ref
        The model.
    artifact_id
        The model's artifact.

    Raises
    ------
    PermissionDenied
        `TRACKING_NOT_GRANTED` (code ``model_tracking_not_granted``), when `p` may not create
        or write a table.
    ValidationError
        `TRACKING_NOT_OWN` (code ``model_tracking_not_own``), when a table holds a name that is
        not the model's (`owns_table`).
    """
    for name, what in zip(tracking_names(ref.dotted()), ("params", "metrics"), strict=True):
        table = TableRef.from_dotted(ref.environment, name)
        table_id = resolve_table_id(session, ref.environment, table.namespace.joined(), table.name)
        action = Action.CREATE_TABLE if table_id is None else Action.WRITE_TABLE
        securable = Securable.table_scope(table.environment, table.namespace, table.name)
        try:
            authz.authorize(p, action, securable)
        except PermissionDenied as exc:
            raise PermissionDenied(
                TRACKING_NOT_GRANTED.format(name=shown(name), what=what, model=shown(ref.dotted())),
                code=TRACKING_NOT_GRANTED_CODE,
            ) from exc
        if table_id is None:
            continue
        state = catalog._tracking_state(table)
        if state is None or not owns_table(session, artifact_id, table_id, state[1]):
            raise ValidationError(
                TRACKING_NOT_OWN.format(name=shown(name), model=shown(ref.dotted())),
                code=TRACKING_NOT_OWN_CODE,
            )


def write_tracking(
    session: Session,
    catalog: CatalogService,
    p: PrincipalRef,
    ref: TableRef,
    row: MlModelVersion,
    *,
    run_id: uuid.UUID | None,
    commit_sha: str | None,
) -> None:
    """Write what is missing of a version's params and metrics to the model's two tables.

    A table already written for the version is left alone (`MlModelVersion.params_snapshot_id`,
    `metrics_snapshot_id`, or its lineage edge). Each table is created with its schema when it
    does not exist; a version without params (or metrics) adds no row and records ``0``. Each
    write commits on its own, after the version's transaction, as `p` under
    `WriteOperation.MODEL_TRACKING`, with one lineage edge from the model at this version; the
    record's snapshot id is committed after it.

    Parameters
    ----------
    session
        Database session; committed.
    catalog
        The catalog on the same session.
    p
        The model's running task (its bound token), which may create and write the two tables.
    ref
        The model.
    row
        The version's record.
    run_id
        The run that stored the version.
    commit_sha
        The commit it was trained from.

    Raises
    ------
    lakana_core.errors.LakanaError
        Whatever a write raised (refused, lost a race three times, storage failed); the table
        written before it stays written and recorded.
    """
    params_ref, metrics_ref = (
        TableRef.from_dotted(ref.environment, name) for name in tracking_names(ref.dotted())
    )
    version = _Version(
        model=ref.dotted(),
        artifact_id=row.artifact_id,
        version=row.version,
        run_id=None if run_id is None else str(run_id),
        commit_sha=commit_sha,
        recorded_at=row.created_at,
    )
    row_id = row.id
    params: Mapping[str, str | int | float | bool] = dict(row.params_json)
    metrics: Mapping[str, float] = dict(row.metrics_json)
    if row.params_snapshot_id is None:
        snapshot, table_id = _write_table(
            session,
            catalog,
            p,
            params_ref,
            PARAMS_SCHEMA,
            version,
            [_param_row(name, value) for name, value in sorted(params.items())],
        )
        _record(session, row_id, params_snapshot_id=snapshot, params_table_id=table_id)
    stored = session.get(MlModelVersion, row_id)
    assert stored is not None  # nosec B101 -- a version's record is never deleted
    if stored.metrics_snapshot_id is None:
        snapshot, table_id = _write_table(
            session,
            catalog,
            p,
            metrics_ref,
            METRICS_SCHEMA,
            version,
            [(name, float(value), None) for name, value in sorted(metrics.items())],
        )
        _record(session, row_id, metrics_snapshot_id=snapshot, metrics_table_id=table_id)


def _record(session: Session, row_id: uuid.UUID, **snapshot: int | uuid.UUID) -> None:
    """Record on a version's record that one of its tables is written.

    Parameters
    ----------
    session
        Database session; committed.
    row_id
        The record.
    **snapshot
        ``params_snapshot_id`` and ``params_table_id``, or the two ``metrics_`` columns, and
        their values.
    """
    stored = session.get(MlModelVersion, row_id, populate_existing=True)
    assert stored is not None  # nosec B101 -- a version's record is never deleted
    for column, value in snapshot.items():
        setattr(stored, column, value)
    session.commit()
