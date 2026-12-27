"""Row filters and column masks that a write's schema change leaves out of date (#376)."""

from __future__ import annotations

import dataclasses
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import pyarrow as pa
import pytest
from core_test_helpers import python_task_run
from pyiceberg.schema import Schema
from pyiceberg.table.update import (
    AddSchemaUpdate,
    AssertCurrentSchemaId,
    SetCurrentSchemaUpdate,
    SetPropertiesUpdate,
)
from pyiceberg.types import IcebergType, IntegerType, LongType, NestedField, StringType
from sqlalchemy import select
from sqlalchemy.orm import Session

from lakana_core.auth import AllowAllAuthorization, PrincipalRef, RunContext
from lakana_core.catalog.service import CatalogService
from lakana_core.config import StorageConfig
from lakana_core.identifiers import TableRef
from lakana_core.models import (
    AuditEvent,
    AuditEventType,
    ColumnMask,
    Environment,
    QueryOrigin,
    QueryRun,
    QueryRunStatus,
    RowFilter,
    Table,
    TaskRun,
    WriteMode,
)
from lakana_core.policy.schema_change import (
    COLUMNS_CHANGED_NOTE,
    BrokenPolicy,
    broken_policies,
    changed_columns,
    changed_tables,
    merge_schema_change,
    schema_change_for_reader,
)
from lakana_core.runs.lockdown import ProtectedWriteGuard, WriteOperation
from lakana_core.storage.resolver import StorageResolver

_TABLE = "gold.orders"
_BEFORE = Schema(NestedField(2, "region", StringType(), required=False))
_AFTER = Schema(NestedField(1, "id", LongType(), required=False))


def _schema(*fields: tuple[int, str, IcebergType]) -> Schema:
    """Build a schema from (field id, name, type) triples.

    Parameters
    ----------
    *fields
        The fields.

    Returns
    -------
    Schema
        The schema.
    """
    return Schema(*(NestedField(i, n, t, required=False) for i, n, t in fields))


def test_a_dropped_and_a_replaced_column_are_named_and_a_widened_one_is_not() -> None:
    before = _schema((1, "id", IntegerType()), (2, "Region", StringType()), (3, "n", LongType()))
    after = _schema((1, "id", LongType()), (4, "region", LongType()))

    assert changed_columns(before, after) == {"region": "replaced", "n": "removed"}


def _catalog(session: Session, principal: PrincipalRef, tmp_path: Path) -> CatalogService:
    """Create `dev` at `tmp_path` with `gold.orders (id long, region string)`.

    Parameters
    ----------
    session
        Database session.
    principal
        The acting principal.
    tmp_path
        The environment's storage root.

    Returns
    -------
    CatalogService
        An allow-all catalog.
    """
    catalog = CatalogService(session, StorageResolver(session), AllowAllAuthorization())
    catalog.create_environment(
        principal,
        name="dev",
        storage=StorageConfig(scheme="file", root=f"file://{tmp_path}", options={}),
    )
    env = session.scalars(select(Environment).where(Environment.name == "dev")).one()
    env.is_protected = False
    session.commit()
    _write(catalog, principal, WriteMode.CREATE, _rows(region=pa.array(["eu"])))
    return catalog


def _rows(**columns: pa.Array) -> pa.Table:
    """Build a result with an `id` column and the given others.

    Parameters
    ----------
    **columns
        More columns.

    Returns
    -------
    pa.Table
        One row.
    """
    return pa.table({"id": pa.array([1], pa.int64()), **columns})


def _write(
    catalog: CatalogService,
    principal: PrincipalRef,
    mode: WriteMode,
    rows: pa.Table,
    *,
    evolve_schema: bool = False,
) -> None:
    """Write `rows` into `gold.orders`.

    Parameters
    ----------
    catalog
        The catalog.
    principal
        The writer.
    mode
        The write mode.
    rows
        The rows.
    evolve_schema
        Passed through.
    """
    catalog.write_batches(
        principal,
        TableRef.from_dotted("dev", _TABLE),
        mode=mode,
        schema=rows.schema,
        batches=rows.to_batches(),
        evolve_schema=evolve_schema,
    )


def _policy(
    session: Session,
    principal: PrincipalRef,
    model: type[RowFilter] | type[ColumnMask],
    expression: str,
    *,
    column: str | None = None,
    revoked: bool = False,
    bound: dict[str, int] | None = None,
) -> uuid.UUID:
    """Store an active (or revoked) row filter or column mask on `gold.orders`.

    Parameters
    ----------
    session
        Database session; commits.
    principal
        The subject and creator.
    model
        `RowFilter` or `ColumnMask`.
    expression
        The expression.
    column
        A mask's column.
    revoked
        Whether it is revoked.
    bound
        When given, the field ids it is bound to (a mask's own column included); the row is
        then `field_ids`, otherwise it is `pending`.

    Returns
    -------
    uuid.UUID
        The policy's id.
    """
    table = session.scalars(select(Table).where(Table.name == "orders")).one()
    now = datetime.now(UTC)
    extra: dict[str, object] = {} if column is None else {"column": column}
    if bound is not None:
        extra |= {"binding": "field_ids", "field_ids": bound}
        if column is not None:
            extra["column_field_id"] = bound[column]
    row = model(
        id=uuid.uuid4(),
        principal_id=principal.id,
        environment="dev",
        namespace="gold",
        table="orders",
        environment_id=session.scalars(select(Environment.id)).one(),
        table_id=table.id,
        expression=expression,
        created_by=principal.id,
        created_at=now,
        revoked_at=now if revoked else None,
        revoked_by=principal.id if revoked else None,
        **extra,
    )
    session.add(row)
    session.commit()
    return row.id


def _python_task(session: Session, principal: PrincipalRef) -> tuple[PrincipalRef, uuid.UUID]:
    """Insert a running Python task of `gold.orders` and bind the principal to it.

    Parameters
    ----------
    session
        Database session.
    principal
        The run principal.

    Returns
    -------
    tuple of (PrincipalRef, uuid.UUID)
        The principal as a bound task token authenticates, and the task run's id.
    """
    task = python_task_run(session, principal.id, asset=_TABLE)
    bound = RunContext(task_run_id=task.id, claim=1)
    return dataclasses.replace(principal, run_context=bound), task.id


def _sql_task(session: Session, principal: PrincipalRef) -> tuple[PrincipalRef, uuid.UUID]:
    """Insert a running SQL task of `gold.orders` with its write run, as the worker does.

    Parameters
    ----------
    session
        Database session.
    principal
        The run principal.

    Returns
    -------
    tuple of (PrincipalRef, uuid.UUID)
        The principal with the query-run form of the run context, and the task run's id.
    """
    task = python_task_run(session, principal.id, asset=_TABLE, kind="sql")
    query = QueryRun(
        origin=QueryOrigin.TASK,
        id=uuid.uuid4(),
        environment_id=session.scalars(select(Environment.id)).one(),
        principal_id=principal.id,
        sql_text="SELECT 1",
        status=QueryRunStatus.RUNNING,
        task_run_id=task.id,
    )
    session.add(query)
    session.flush()
    task.query_run_id = query.id
    session.commit()
    context = RunContext(task_run_id=task.id, query_run_id=query.id)
    return dataclasses.replace(principal, run_context=context), task.id


def _stored(session: Session, task_run_id: uuid.UUID) -> dict[str, object] | None:
    """Read a task run's stored schema change.

    Parameters
    ----------
    session
        Database session.
    task_run_id
        The task run.

    Returns
    -------
    dict or None
        What the column holds.
    """
    session.expire_all()
    return session.scalar(select(TaskRun.schema_change_json).where(TaskRun.id == task_run_id))


def _last_write_event(session: Session) -> dict[str, object]:
    """Read the detail of the newest `TABLE_WRITE` event.

    Parameters
    ----------
    session
        Database session.

    Returns
    -------
    dict
        Its detail.
    """
    events = session.scalars(
        select(AuditEvent).where(AuditEvent.event_type == AuditEventType.TABLE_WRITE)
    ).all()
    return dict(events[-1].detail or {})


@pytest.mark.parametrize("form", ["python", "sql"])
def test_a_task_that_drops_a_policys_column_records_a_warning_and_the_write_lands(
    session: Session, principal: PrincipalRef, tmp_path: Path, form: str
) -> None:
    catalog = _catalog(session, principal, tmp_path)
    row_filter = _policy(session, principal, RowFilter, "region = 'eu'")
    mask = _policy(session, principal, ColumnMask, "'***'", column="region")
    _policy(session, principal, ColumnMask, "NULL", column="id")
    _policy(session, principal, RowFilter, "region <> 'us'", revoked=True)
    p, task_run_id = (_python_task if form == "python" else _sql_task)(session, principal)

    _write(catalog, p, WriteMode.REPLACE, _rows(), evolve_schema=True)

    table = catalog.load_table(principal, TableRef.from_dotted("dev", _TABLE)).metadata
    assert [f.name for f in table.schema().fields] == ["id"]
    expected = [
        {
            "table": _TABLE,
            "kind": "column_mask",
            "policy_id": str(mask),
            "column": "region",
            "change": "removed",
        },
        {
            "table": _TABLE,
            "kind": "row_filter",
            "policy_id": str(row_filter),
            "column": "region",
            "change": "removed",
        },
    ]
    assert _stored(session, task_run_id) == {"tables": [_TABLE], "policies": expected}
    assert _last_write_event(session)["broken_policies"] == expected


def test_a_retyped_column_is_replaced_and_a_second_write_adds_only_what_is_new(
    session: Session, principal: PrincipalRef, tmp_path: Path
) -> None:
    catalog = _catalog(session, principal, tmp_path)
    row_filter = _policy(session, principal, RowFilter, "\"REGION\" = 'eu' OR id > 3")
    p, task_run_id = _python_task(session, principal)

    _write(catalog, p, WriteMode.REPLACE, _rows(region=pa.array([7])), evolve_schema=True)
    _write(catalog, p, WriteMode.REPLACE, _rows(region=pa.array(["x"])), evolve_schema=True)

    assert _stored(session, task_run_id) == {
        "tables": [_TABLE],
        "policies": [
            {
                "table": _TABLE,
                "kind": "row_filter",
                "policy_id": str(row_filter),
                "column": "REGION",
                "change": "replaced",
            }
        ],
    }


def test_a_task_that_drops_a_column_no_policy_uses_records_the_change_alone(
    session: Session, principal: PrincipalRef, tmp_path: Path
) -> None:
    catalog = _catalog(session, principal, tmp_path)
    _policy(session, principal, ColumnMask, "NULL", column="id")
    p, task_run_id = _python_task(session, principal)

    _write(catalog, p, WriteMode.REPLACE, _rows(), evolve_schema=True)

    assert _stored(session, task_run_id) == {"tables": [_TABLE], "policies": []}
    assert "broken_policies" not in _last_write_event(session)


def test_an_added_or_unchanged_column_and_a_write_outside_a_run_record_no_task_warning(
    session: Session, principal: PrincipalRef, tmp_path: Path
) -> None:
    catalog = _catalog(session, principal, tmp_path)
    row_filter = _policy(session, principal, RowFilter, "region = 'eu'")
    p, task_run_id = _python_task(session, principal)

    _write(
        catalog,
        p,
        WriteMode.REPLACE,
        _rows(region=pa.array(["eu"]), extra=pa.array([1])),
        evolve_schema=True,
    )
    assert _stored(session, task_run_id) is None
    assert "broken_policies" not in _last_write_event(session)

    _write(catalog, principal, WriteMode.REPLACE, _rows(), evolve_schema=True)
    assert _stored(session, task_run_id) is None
    assert _last_write_event(session)["broken_policies"] == [
        {
            "table": _TABLE,
            "kind": "row_filter",
            "policy_id": str(row_filter),
            "column": "region",
            "change": "removed",
        }
    ]


def test_a_mask_whose_stored_expression_does_not_parse_still_counts_its_own_column(
    session: Session, principal: PrincipalRef, tmp_path: Path
) -> None:
    _catalog(session, principal, tmp_path)
    table = session.scalars(select(Table)).one()
    mask = _policy(session, principal, ColumnMask, "((", column="region")
    _policy(session, principal, RowFilter, "((")
    found = broken_policies(
        session, table.id, _TABLE, {"region": "removed"}, before=_BEFORE, after=_AFTER
    )

    assert found == (BrokenPolicy(_TABLE, "column_mask", mask, "region", "removed"),)


_MASK = BrokenPolicy(_TABLE, "column_mask", uuid.UUID(int=7), "ssn", "replaced")
_FILTER = BrokenPolicy("gold.other", "row_filter", uuid.UUID(int=8), "region", "removed")


def test_a_reader_who_manages_no_policies_sees_one_neutral_line_whatever_the_policies() -> None:
    with_policies = {"tables": [_TABLE], "policies": [_MASK.to_json(), _FILTER.to_json()]}
    without = {"tables": [_TABLE], "policies": []}

    shown = schema_change_for_reader(with_policies, manages_policies=False)

    assert shown == (COLUMNS_CHANGED_NOTE, ())
    assert shown == schema_change_for_reader(without, manages_policies=False)
    assert COLUMNS_CHANGED_NOTE == (
        "This run removed or retyped a column of the table. An administrator can see in this run "
        "what else that affects; if other people read this table, tell one."
    )
    assert schema_change_for_reader(None, manages_policies=False) == (None, ())
    assert schema_change_for_reader({"tables": []}, manages_policies=True) == (None, ())


def test_a_change_stored_without_a_list_of_policies_still_shows_its_note() -> None:
    stored = {"tables": [_TABLE]}
    assert schema_change_for_reader(stored, manages_policies=True) == (COLUMNS_CHANGED_NOTE, ())


def test_two_writes_of_a_task_keep_each_use_in_another_repository_once() -> None:
    first, second = {"path": "models/a.sql"}, {"path": "models/b.sql"}
    held = merge_schema_change(None, _TABLE, [], [first])
    assert merge_schema_change(held, _TABLE, [], [first, second])["impact"] == [first, second]


def test_a_task_keeps_what_its_earlier_write_of_another_table_left_out_of_date() -> None:
    """A later write adds to the tables, policies and uses held; it replaces none."""
    use = {"path": "models/a.sql"}
    held = merge_schema_change(None, _TABLE, [_MASK.to_json()], [use])
    assert merge_schema_change(held, "gold.other", [_FILTER.to_json()]) == {
        "tables": [_TABLE, "gold.other"],
        "policies": [_MASK.to_json(), _FILTER.to_json()],
        "impact": [use],
    }


def test_a_policy_manager_sees_every_warning_with_the_id_and_the_revoke_command() -> None:
    note, shown = schema_change_for_reader(
        {
            "tables": [_TABLE],
            "policies": [
                _MASK.to_json(),
                {"kind": "unknown"},
                "junk",
                _FILTER.to_json(),
                {**_MASK.to_json(), "kind": "grant"},
                {**_MASK.to_json(), "policy_id": "not an id"},
            ],
        },
        manages_policies=True,
    )

    assert note == COLUMNS_CHANGED_NOTE
    assert [(w.kind, w.column, w.change, w.policy_id) for w in shown] == [
        ("column_mask", "ssn", "replaced", uuid.UUID(int=7)),
        ("row_filter", "region", "removed", uuid.UUID(int=8)),
    ]
    assert shown[1].message == (
        f"Row filter {uuid.UUID(int=8)} on `gold.other` uses column `region`, which this run "
        "removed from the table. Reads of the table by the people the filter applies to are "
        "refused until it is created again. Next: create the filter again for the column it is "
        f"meant for, then revoke this one (`lakana row-filter revoke {uuid.UUID(int=8)}`), in "
        "that order: revoking it first shows those people every row until the new one exists."
    )
    assert "real values" in shown[0].message


def test_the_changed_tables_are_read_from_what_is_stored_and_junk_is_ignored() -> None:
    assert changed_tables({"tables": ["gold.a", 7, "gold.b"]}) == ("gold.a", "gold.b")
    assert changed_tables(["gold.a"]) == ()
    assert changed_tables({"tables": "gold.a"}) == ()
    assert changed_tables(None) == ()


def test_a_mask_whose_expression_spells_its_column_in_another_case_is_named_once(
    session: Session, principal: PrincipalRef, tmp_path: Path
) -> None:
    _catalog(session, principal, tmp_path)
    table = session.scalars(select(Table)).one()
    mask = _policy(session, principal, ColumnMask, "upper(REGION)", column="region")

    found = broken_policies(
        session, table.id, _TABLE, {"region": "removed"}, before=_BEFORE, after=_AFTER
    )

    assert found == (BrokenPolicy(_TABLE, "column_mask", mask, "region", "removed"),)


def test_a_widening_write_records_nothing_and_a_rename_records_the_old_column_removed(
    session: Session, principal: PrincipalRef, tmp_path: Path
) -> None:
    catalog = CatalogService(session, StorageResolver(session), AllowAllAuthorization())
    catalog.create_environment(
        principal,
        name="dev",
        storage=StorageConfig(scheme="file", root=f"file://{tmp_path}", options={}),
    )
    narrow = pa.table({"id": pa.array([1], pa.int32()), "region": pa.array(["eu"])})
    _write(catalog, principal, WriteMode.CREATE, narrow)
    row_filter = _policy(session, principal, RowFilter, "region = 'eu' AND id > 0")
    p, task_run_id = _python_task(session, principal)

    widened = pa.table({"id": pa.array([1], pa.int64()), "region": pa.array(["eu"])})
    _write(catalog, p, WriteMode.REPLACE, widened, evolve_schema=True)
    assert _stored(session, task_run_id) is None

    renamed = pa.table({"id": pa.array([1], pa.int64()), "area": pa.array(["eu"])})
    _write(catalog, p, WriteMode.REPLACE, renamed, evolve_schema=True)
    assert _stored(session, task_run_id) == {
        "tables": [_TABLE],
        "policies": [
            {
                "table": _TABLE,
                "kind": "row_filter",
                "policy_id": str(row_filter),
                "column": "region",
                "change": "removed",
            }
        ],
    }


def _drop_region(catalog: CatalogService, p: PrincipalRef, principal: PrincipalRef) -> None:
    """Commit a schema without `region`, as an Iceberg client's schema update does.

    Parameters
    ----------
    catalog
        The catalog.
    p
        The committing principal.
    principal
        A principal who may read the table, to load its metadata.
    """
    ref = TableRef.from_dotted("dev", _TABLE)
    metadata = catalog.load_table(principal, ref).metadata
    kept = [f for f in metadata.schema().fields if f.name != "region"]
    next_id = max(s.schema_id for s in metadata.schemas) + 1
    catalog.commit_table(
        p,
        ref,
        requirements=[AssertCurrentSchemaId(current_schema_id=metadata.current_schema_id)],
        updates=[
            AddSchemaUpdate(schema_=Schema(*kept, schema_id=next_id)),
            SetCurrentSchemaUpdate(schema_id=-1),
        ],
    )


def _schema_events(session: Session) -> list[dict[str, object]]:
    """Read the details of the `TABLE_SCHEMA_CHANGED` events, oldest first.

    Parameters
    ----------
    session
        Database session.

    Returns
    -------
    list of dict
        Their details.
    """
    return [
        dict(event.detail or {})
        for event in session.scalars(
            select(AuditEvent).where(AuditEvent.event_type == AuditEventType.TABLE_SCHEMA_CHANGED)
        )
    ]


def test_a_column_dropped_by_an_iceberg_commit_is_audited_and_noted_on_a_task(
    session: Session, principal: PrincipalRef, tmp_path: Path
) -> None:
    catalog = _catalog(session, principal, tmp_path)
    mask = _policy(session, principal, ColumnMask, "'***'", column="region")
    p, task_run_id = _python_task(session, principal)
    expected = {
        "table": _TABLE,
        "kind": "column_mask",
        "policy_id": str(mask),
        "column": "region",
        "change": "removed",
    }

    _drop_region(catalog, p, principal)

    assert _stored(session, task_run_id) == {"tables": [_TABLE], "policies": [expected]}
    assert _schema_events(session) == [
        {"target": _TABLE, "principal": "admin", "broken_policies": [expected]}
    ]


def test_an_iceberg_commit_outside_a_run_is_audited_only_and_one_without_a_change_not_at_all(
    session: Session, principal: PrincipalRef, tmp_path: Path
) -> None:
    catalog = _catalog(session, principal, tmp_path)
    ref = TableRef.from_dotted("dev", _TABLE)
    catalog.commit_table(
        principal,
        ref,
        requirements=[],
        updates=[SetPropertiesUpdate(updates={"owner": "x"})],
    )
    assert _schema_events(session) == []

    _drop_region(catalog, principal, principal)

    assert _schema_events(session) == [
        {"target": _TABLE, "principal": "admin", "broken_policies": []}
    ]


def test_a_noted_column_change_does_not_carry_over_to_a_check_of_another_table(
    session: Session, principal: PrincipalRef, tmp_path: Path
) -> None:
    _catalog(session, principal, tmp_path)
    p, task_run_id = _python_task(session, principal)
    guard = ProtectedWriteGuard(session, AllowAllAuthorization())
    orders, other = ("gold", "orders"), ("gold", "other")
    guard.check(p, "dev", WriteOperation.COMMIT, orders)
    guard.note_schema_change("dev", orders, table=_TABLE, policies=())
    guard.check(principal, "dev", WriteOperation.COMMIT, other)
    guard.check(p, "dev", WriteOperation.COMMIT, orders)

    guard.record_pending()
    session.commit()

    assert _stored(session, task_run_id) is None


def _judged(
    session: Session, table_id: uuid.UUID, before: Schema, after: Schema
) -> tuple[BrokenPolicy, ...]:
    """Judge the policies of the table by a schema change, as a write does.

    Parameters
    ----------
    session
        Database session.
    table_id
        The table.
    before
        The schema before.
    after
        The schema after.

    Returns
    -------
    tuple of BrokenPolicy
        The warnings.
    """
    return broken_policies(
        session, table_id, _TABLE, changed_columns(before, after), before=before, after=after
    )


def test_a_rename_does_not_warn_about_a_bound_policy_that_follows_it(
    session: Session, principal: PrincipalRef, tmp_path: Path
) -> None:
    _catalog(session, principal, tmp_path)
    table = session.scalars(select(Table)).one()
    _policy(session, principal, RowFilter, "dept = 'a'", bound={"dept": 2})
    _policy(session, principal, ColumnMask, "'*'", column="dept", bound={"dept": 2})
    before = _schema((2, "dept", StringType()))
    after = _schema((2, "team", StringType()))

    assert changed_columns(before, after) == {"dept": "removed"}
    assert _judged(session, table.id, before, after) == ()


def test_a_drop_warns_about_a_bound_policy_by_its_written_name(
    session: Session, principal: PrincipalRef, tmp_path: Path
) -> None:
    _catalog(session, principal, tmp_path)
    table = session.scalars(select(Table)).one()
    row = _policy(session, principal, RowFilter, "DEPT = 'a'", bound={"DEPT": 2})
    before = _schema((1, "id", LongType()), (2, "dept", StringType()))

    found = _judged(session, table.id, before, _schema((1, "id", LongType())))

    assert found == (BrokenPolicy(_TABLE, "row_filter", row, "DEPT", "removed"),)


def test_a_drop_and_add_warns_replaced(
    session: Session, principal: PrincipalRef, tmp_path: Path
) -> None:
    _catalog(session, principal, tmp_path)
    table = session.scalars(select(Table)).one()
    mask = _policy(session, principal, ColumnMask, "'*'", column="dept", bound={"dept": 2})
    before = _schema((2, "dept", StringType()))

    found = _judged(session, table.id, before, _schema((5, "dept", StringType())))

    assert found == (BrokenPolicy(_TABLE, "column_mask", mask, "dept", "replaced"),)


def test_an_unbound_policy_is_still_judged_by_name(
    session: Session, principal: PrincipalRef, tmp_path: Path
) -> None:
    _catalog(session, principal, tmp_path)
    table = session.scalars(select(Table)).one()
    row = _policy(session, principal, RowFilter, "dept = 'a'")
    before = _schema((2, "dept", StringType()))

    found = _judged(session, table.id, before, _schema((2, "team", StringType())))

    assert found == (BrokenPolicy(_TABLE, "row_filter", row, "dept", "removed"),)


def test_only_active_policies_of_the_table_are_judged(
    session: Session, principal: PrincipalRef, tmp_path: Path
) -> None:
    """A revoked policy and those of another table are nobody's warning."""
    _catalog(session, principal, tmp_path)
    table = session.scalars(select(Table)).one()
    _policy(session, principal, RowFilter, "dept = 'a'")
    _policy(session, principal, ColumnMask, "'*'", column="dept")
    before, after = _schema((2, "dept", StringType())), _schema((1, "id", LongType()))

    assert _judged(session, uuid.uuid4(), before, after) == ()
    assert len(_judged(session, table.id, before, after)) == 2

    for model in (RowFilter, ColumnMask):
        session.scalars(select(model)).one().revoked_at = datetime.now(UTC)
    session.commit()
    assert _judged(session, table.id, before, after) == ()


def test_a_bound_policy_written_under_an_older_name_is_judged_by_its_field(
    session: Session, principal: PrincipalRef, tmp_path: Path
) -> None:
    """The column was `dept`, is `team` and is replaced: the warning says so by the name written.

    A field that was gone before is removed.
    """
    _catalog(session, principal, tmp_path)
    table = session.scalars(select(Table)).one()
    renamed = _policy(session, principal, RowFilter, "dept = 'a'", bound={"dept": 2})
    gone = _policy(session, principal, RowFilter, "zone = 'a'", bound={"zone": 9})

    found = _judged(
        session, table.id, _schema((2, "team", StringType())), _schema((5, "team", StringType()))
    )

    assert found == (
        BrokenPolicy(_TABLE, "row_filter", renamed, "dept", "replaced"),
        BrokenPolicy(_TABLE, "row_filter", gone, "zone", "removed"),
    )


def test_a_bound_mask_that_reads_its_column_in_another_case_is_named_once_as_masked(
    session: Session, principal: PrincipalRef, tmp_path: Path
) -> None:
    _catalog(session, principal, tmp_path)
    table = session.scalars(select(Table)).one()
    ids = {"dept": 2, "DEPT": 2}
    mask = _policy(session, principal, ColumnMask, "DEPT || '*'", column="dept", bound=ids)

    found = _judged(
        session, table.id, _schema((2, "dept", StringType())), _schema((1, "id", LongType()))
    )

    assert found == (BrokenPolicy(_TABLE, "column_mask", mask, "dept", "removed"),)


def test_bound_masks_that_read_nothing_warn_about_their_own_column_in_order_of_id(
    session: Session, principal: PrincipalRef, tmp_path: Path
) -> None:
    """The ids of what the text reads are empty: the masked column has an id of its own."""
    _catalog(session, principal, tmp_path)
    table = session.scalars(select(Table)).one()
    for number in (3, 1, 2):
        mask = _policy(session, principal, ColumnMask, "'*'", column="dept", bound={"dept": 2})
        stored = session.get(ColumnMask, mask)
        assert stored is not None
        stored.id, stored.field_ids = uuid.UUID(int=number), {}
        session.commit()

    found = _judged(
        session, table.id, _schema((2, "dept", StringType())), _schema((1, "id", LongType()))
    )

    assert found == tuple(
        BrokenPolicy(_TABLE, "column_mask", uuid.UUID(int=number), "dept", "removed")
        for number in (1, 2, 3)
    )


def test_a_bound_policy_with_unreadable_ids_is_judged_by_name(
    session: Session, principal: PrincipalRef, tmp_path: Path
) -> None:
    _catalog(session, principal, tmp_path)
    table = session.scalars(select(Table)).one()
    row = _policy(session, principal, RowFilter, "dept = 'a'", bound={"dept": 2})
    stored = session.get(RowFilter, row)
    assert stored is not None
    stored.field_ids = cast("dict[str, int]", {"dept": "x"})
    session.commit()
    before = _schema((2, "dept", StringType()))

    found = _judged(session, table.id, before, _schema((2, "team", StringType())))

    assert found == (BrokenPolicy(_TABLE, "row_filter", row, "dept", "removed"),)
