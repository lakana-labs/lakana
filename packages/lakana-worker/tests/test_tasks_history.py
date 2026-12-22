"""A SQL asset with `write: history`, run by the worker from its first run to a set-back."""

from __future__ import annotations

import uuid

import pyarrow as pa
import pytest
from check_run_helpers import _append_ids, _check, _drain, _ids, _outside_table, _writes
from pyiceberg.table import StaticTable
from sqlalchemy import select, update
from task_run_helpers import World, _engine, _entry, _exists, _start, _task

from lakana_core.auth import AllowAllAuthorization
from lakana_core.catalog.history import RUN_WROTE_MESSAGE
from lakana_core.catalog.identity import namespace_exists
from lakana_core.catalog.service import CatalogService
from lakana_core.config import DEFAULT_MAX_HISTORY_OPEN_VERSIONS, QueryLimitsConfig
from lakana_core.identifiers import TableRef
from lakana_core.models import (
    AuditEvent,
    AuditEventType,
    Environment,
    HistoryWaitingFill,
    QueryOrigin,
    QueryRun,
    QueryRunStatus,
    Run,
    RunStatus,
    TaskRun,
    TaskStatus,
    WriteMode,
)
from lakana_core.storage.resolver import StorageResolver
from lakana_worker import pipeline as pipeline_module
from lakana_worker.pipeline import install_history_cap, run_one


def _keeping(world: World, **extra: object) -> None:
    """Deploy `gold.dim_events` as a history asset on `id`, as a deploy writes it.

    Parameters
    ----------
    world
        The world.
    **extra
        Overrides of the manifest entry.
    """
    entry = {
        "references": ["bronze.events"],
        "materialize": "table",
        "write_mode": "history",
        "first_write_mode": "create",
        "incremental_key": None,
        "write": "history",
        "key": ["id"],
        "watermark": None,
        "history": {"valid_from": None, "close_missing": False},
        "retry_delay_seconds": 0,
        **extra,
    }
    world.set_manifest(_entry("gold.dim_events", "SELECT id FROM bronze.events", **entry))


def test_a_history_asset_creates_its_table_then_opens_versions_for_new_keys(world: World) -> None:
    _outside_table(world, "bronze.events", [1, 2, 3])
    _keeping(world)

    _start(world)
    _drain(world)

    first = _task(world, "gold.dim_events")
    assert first.status is TaskStatus.SUCCEEDED, first.error_message
    (write,) = _writes(world, first.id)
    assert (write.write_mode, write.history, write.rows_written) == (
        WriteMode.CREATE,
        {"key": ["id"], "valid_from": None, "close_missing": False},
        3,
    )
    _append_ids(world, "bronze.events", [4])

    _start(world)
    _drain(world)

    second = _task(world, "gold.dim_events")
    assert second.status is TaskStatus.SUCCEEDED, second.error_message
    (write,) = _writes(world, second.id)
    assert (write.write_mode, write.rows_written) == (WriteMode.HISTORY, 1)
    assert write.snapshot_id is not None
    assert _ids(world, "gold.dim_events") == [1, 2, 3, 4]


def test_a_failed_blocking_check_sets_a_history_write_back(world: World) -> None:
    _outside_table(world, "bronze.events", [1, 2])
    _keeping(world, retries=0)
    _start(world)
    _drain(world)
    assert _task(world, "gold.dim_events").status is TaskStatus.SUCCEEDED
    _append_ids(world, "bronze.events", [3])
    world.set_manifest(
        _entry(
            "gold.dim_events",
            "SELECT id FROM bronze.events",
            references=["bronze.events"],
            materialize="table",
            write_mode="history",
            first_write_mode="create",
            incremental_key=None,
            write="history",
            key=["id"],
            watermark=None,
            history={"valid_from": None, "close_missing": False},
            retry_delay_seconds=0,
            retries=0,
        ),
        checks=[
            _check(
                "no_threes", "SELECT id FROM gold.dim_events WHERE id = 3", table="gold.dim_events"
            )
        ],
    )

    _start(world)
    _drain(world)

    assert _task(world, "gold.dim_events").status is TaskStatus.FAILED
    assert _ids(world, "gold.dim_events") == [1, 2]


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        (
            {"history": None},
            "the project version keeps the history of gold.dim_events without a readable key",
        ),
        (
            {"key": []},
            "the project version keeps the history of gold.dim_events without a readable key",
        ),
        (
            {"first_write_mode": "replace"},
            "the project version's write mode 'replace' for gold.dim_events is not valid",
        ),
    ],
    ids=["no-history", "no-key", "history-written-as-replace"],
)
def test_a_history_entry_that_cannot_be_read_fails_without_writing(
    world: World, extra: dict[str, object], message: str
) -> None:
    _outside_table(world, "bronze.events", [1, 2])
    _keeping(world, retries=0, **extra)

    _start(world)
    _drain(world)

    task = _task(world, "gold.dim_events")
    assert task.status is TaskStatus.FAILED
    assert task.error_message is not None and task.error_message.startswith(message)
    assert not _exists(world, "gold.dim_events")


def test_a_history_result_over_max_write_rows_writes_nothing(world: World) -> None:
    _outside_table(world, "bronze.events", [1, 2, 3])
    _keeping(world, retries=0)

    _start(world)
    _drain(world, _engine(world, limits=QueryLimitsConfig(max_write_rows=2)))

    task = _task(world, "gold.dim_events")
    assert task.status is TaskStatus.FAILED
    assert task.error_message is not None
    assert task.error_message.startswith(
        "The write exceeds max_write_rows (2); nothing was committed."
    )
    assert not _exists(world, "gold.dim_events")


def test_the_configured_open_versions_cap_reaches_the_history_write(world: World) -> None:
    """`LAKANA_RUN__MAX_HISTORY_OPEN_VERSIONS`, installed at start, caps the run's write."""
    _outside_table(world, "bronze.events", [1, 2, 3])
    _keeping(world, retries=0)
    install_history_cap(2)

    _start(world)
    _drain(world)

    refused = _task(world, "gold.dim_events")
    assert refused.status is TaskStatus.FAILED
    assert refused.error_message is not None
    assert refused.error_message.startswith(
        "gold.dim_events would start with 3 open versions, more than "
        "LAKANA_RUN__MAX_HISTORY_OPEN_VERSIONS (2) allows."
    )
    install_history_cap(3)

    _start(world)
    _drain(world)

    assert _task(world, "gold.dim_events").status is TaskStatus.SUCCEEDED
    assert _ids(world, "gold.dim_events") == [1, 2, 3]


def test_the_configured_open_bytes_cap_reaches_the_history_write(world: World) -> None:
    """`LAKANA_RUN__MAX_HISTORY_OPEN_BYTES`, installed at start, caps what the run reads."""
    _outside_table(world, "bronze.events", [1, 2, 3])
    _keeping(world, retries=0)
    _start(world)
    _drain(world)
    assert _task(world, "gold.dim_events").status is TaskStatus.SUCCEEDED
    install_history_cap(DEFAULT_MAX_HISTORY_OPEN_VERSIONS, open_bytes=1)

    _start(world)
    _drain(world)

    refused = _task(world, "gold.dim_events")
    assert refused.status is TaskStatus.FAILED
    assert refused.error_message is not None
    assert refused.error_message.startswith("Reading the open versions of gold.dim_events passed")
    assert "LAKANA_RUN__MAX_HISTORY_OPEN_BYTES (1 bytes, 0.0 MiB) allows" in refused.error_message
    assert "the worker's memory limit (LAKANA_WORKER__MEMORY_LIMIT)" in refused.error_message


def _write_again(world: World, task_run_id: uuid.UUID) -> QueryRun:
    """Run a second history write of `gold.dim_events` for a task run, as a retried attempt does.

    The task run and its run are set back to running with the new write run as the task's
    current one: the state of a retry after an attempt whose commit landed but whose ending was
    lost.

    Parameters
    ----------
    world
        The world.
    task_run_id
        The task run whose attempt wrote the table already.

    Returns
    -------
    QueryRun
        The finished write run (detached).
    """
    with world.session() as session:
        environment = session.query(Environment).filter_by(name="dev").one()
        run = QueryRun(
            origin=QueryOrigin.TASK,
            id=uuid.uuid4(),
            environment_id=environment.id,
            principal_id=world.admin.id,
            sql_text="SELECT id FROM bronze.events",
            status=QueryRunStatus.QUEUED,
            write_mode=WriteMode.HISTORY,
            target_name="gold.dim_events",
            history={"key": ["id"], "valid_from": None, "close_missing": False},
            task_run_id=task_run_id,
        )
        session.add(run)
        session.flush()
        task = session.get(TaskRun, task_run_id)
        assert task is not None
        task.status, task.query_run_id = TaskStatus.RUNNING, run.id
        session.execute(update(Run).where(Run.id == task.run_id).values(status=RunStatus.RUNNING))
        session.commit()
        run_one(session, run.id, AllowAllAuthorization())
        session.refresh(run)
        session.expunge(run)
        return run


def test_a_second_history_write_of_one_sql_task_run_is_refused(world: World) -> None:
    """The write run's task run marks its snapshot, so a retried attempt opens no second version."""
    _outside_table(world, "bronze.events", [1, 2])
    _keeping(world)
    _start(world)
    _drain(world)
    task = _task(world, "gold.dim_events")
    assert task.status is TaskStatus.SUCCEEDED, task.error_message
    _append_ids(world, "bronze.events", [3])

    again = _write_again(world, task.id)

    assert again.status is QueryRunStatus.FAILED
    assert again.error_message == RUN_WROTE_MESSAGE.format(table="gold.dim_events")
    assert _ids(world, "gold.dim_events") == [1, 2]


def test_a_history_write_gives_its_memory_back_whether_or_not_it_lands(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    trimmed: list[str] = []
    monkeypatch.setattr(pipeline_module, "trim_heap", lambda: trimmed.append("trim"))
    _outside_table(world, "bronze.events", [1, 2, 3])
    _keeping(world, retries=0)
    install_history_cap(2)
    _start(world)
    _drain(world)
    assert _task(world, "gold.dim_events").status is TaskStatus.FAILED
    assert trimmed == ["trim"]
    install_history_cap(3)

    _start(world)
    _drain(world)

    assert _task(world, "gold.dim_events").status is TaskStatus.SUCCEEDED
    assert trimmed == ["trim", "trim"]


_PEOPLE = pa.schema(
    [pa.field("id", pa.int64()), pa.field("name", pa.string()), ("tier", pa.string())]
)
"""The source of the history asset that gains a column: `tier` is the column it adds."""


def _people(world: World, rows: list[tuple[int, str, str | None]]) -> None:
    """Write `bronze.people` (id, name, tier), replacing what it held.

    Parameters
    ----------
    world
        The world.
    rows
        Its rows.
    """
    data = pa.Table.from_pylist(
        [{"id": i, "name": n, "tier": t} for i, n, t in rows], schema=_PEOPLE
    )
    with world.session() as session:
        catalog = CatalogService(session, StorageResolver(session), AllowAllAuthorization())
        ref = TableRef.from_dotted("dev", "bronze.people")
        exists = namespace_exists(session, "dev", "bronze") and catalog.table_exists(
            world.admin, ref
        )
        if not namespace_exists(session, "dev", "bronze"):
            catalog.create_namespace(world.admin, "dev", ref.namespace)
        catalog.write_batches(
            world.admin,
            ref,
            mode=WriteMode.REPLACE if exists else WriteMode.CREATE,
            schema=data.schema,
            batches=data.to_batches(),
        )


def _keeping_people(
    world: World, columns: str, checks: list[dict[str, object]] | None = None
) -> None:
    """Deploy `gold.dim_people`, the history of `bronze.people` on `id`, with some columns.

    Parameters
    ----------
    world
        The world.
    columns
        The SELECT's columns.
    checks
        Checks of the table, as a deploy stores them.
    """
    world.set_manifest(
        _entry(
            "gold.dim_people",
            f"SELECT {columns} FROM bronze.people",
            references=["bronze.people"],
            materialize="table",
            write_mode="history",
            first_write_mode="create",
            incremental_key=None,
            write="history",
            key=["id"],
            watermark=None,
            history={"valid_from": None, "close_missing": False},
            retry_delay_seconds=0,
            retries=0,
        ),
        checks=checks,
    )


def _versions(world: World) -> list[tuple[int, str, str | None, bool]]:
    """Read every version of `gold.dim_people`.

    Parameters
    ----------
    world
        The world.

    Returns
    -------
    list of tuple
        ``(id, name, tier, is_current)`` per version, sorted; `tier` is `None` while the table
        has no such column.
    """
    with world.session() as session:
        loaded = CatalogService(
            session, StorageResolver(session), AllowAllAuthorization()
        ).load_table(world.admin, TableRef.from_dotted("dev", "gold.dim_people"))
        table = StaticTable.from_metadata(loaded.metadata_location).scan().to_arrow()
    tiers = (
        table.column("tier").to_pylist() if "tier" in table.column_names else [None] * len(table)
    )
    return sorted(
        zip(
            table.column("id").to_pylist(),
            table.column("name").to_pylist(),
            tiers,
            table.column("is_current").to_pylist(),
            strict=True,
        ),
        key=lambda row: (row[0], not row[3], row[1]),
    )


def _run_people(world: World) -> TaskRun:
    """Run the project once and give the history task.

    Parameters
    ----------
    world
        The world.

    Returns
    -------
    TaskRun
        The task run of `gold.dim_people`.
    """
    _start(world)
    _drain(world)
    return _task(world, "gold.dim_people")


def _history_detail(world: World, task: TaskRun) -> dict[str, object]:
    """Read the `TABLE_WRITE` event's detail of a task's history write.

    Parameters
    ----------
    world
        The world.
    task
        The task run.

    Returns
    -------
    dict
        The detail.
    """
    (write,) = _writes(world, task.id)
    with world.session() as session:
        events = session.scalars(
            select(AuditEvent).where(AuditEvent.event_type == AuditEventType.TABLE_WRITE)
        ).all()
        (event,) = [e for e in events if e.detail.get("snapshot_id") == write.snapshot_id]
        return dict(event.detail)


def test_adding_a_column_fills_the_current_versions_in_place_and_the_run_records_it(
    world: World,
) -> None:
    """The run that adds `tier` writes no version: the open ones take its value (#426)."""
    _people(world, [(1, "Ada", "gold"), (2, "Grace", "silver")])
    _keeping_people(world, "id, name")
    assert _run_people(world).status is TaskStatus.SUCCEEDED
    _keeping_people(world, "id, name, tier")

    task = _run_people(world)

    assert task.status is TaskStatus.SUCCEEDED, task.error_message
    assert _versions(world) == [(1, "Ada", "gold", True), (2, "Grace", "silver", True)]
    (write,) = _writes(world, task.id)
    assert write.rows_written == 2
    detail = _history_detail(world, task)
    assert (detail["versions_opened"], detail["versions_closed"], detail["versions_filled"]) == (
        0,
        0,
        2,
    )
    assert detail["columns_added"] == ["tier"]
    assert _run_people(world).status is TaskStatus.SUCCEEDED
    assert len(_versions(world)) == 2


def test_a_key_that_also_changed_keeps_null_on_its_closed_version(world: World) -> None:
    """Decision 2: the closed version keeps NULL, the new current version has the value."""
    _people(world, [(1, "Ada", None), (2, "Grace", None)])
    _keeping_people(world, "id, name")
    assert _run_people(world).status is TaskStatus.SUCCEEDED
    _people(world, [(1, "Ada", "gold"), (2, "Grace Hopper", "silver")])
    _keeping_people(world, "id, name, tier")

    task = _run_people(world)

    assert task.status is TaskStatus.SUCCEEDED, task.error_message
    assert _versions(world) == [
        (1, "Ada", "gold", True),
        (2, "Grace Hopper", "silver", True),
        (2, "Grace", None, False),
    ]
    detail = _history_detail(world, task)
    assert (detail["versions_opened"], detail["versions_closed"], detail["versions_filled"]) == (
        1,
        1,
        1,
    )


@pytest.mark.slow
def test_a_key_the_batch_lacks_is_filled_in_place_when_a_value_first_comes(
    world: World,
) -> None:
    """Decision 3: a NULL left by the run that added the column is filled later, not versioned."""
    _people(world, [(1, "Ada", None), (2, "Grace", None)])
    _keeping_people(world, "id, name")
    assert _run_people(world).status is TaskStatus.SUCCEEDED
    _people(world, [(1, "Ada", "gold")])
    _keeping_people(world, "id, name, tier")
    assert _run_people(world).status is TaskStatus.SUCCEEDED
    assert _versions(world) == [(1, "Ada", "gold", True), (2, "Grace", None, True)]
    _people(world, [(1, "Ada", "gold"), (2, "Grace", "silver"), (3, "Edsger", None)])

    task = _run_people(world)

    assert task.status is TaskStatus.SUCCEEDED, task.error_message
    assert _versions(world) == [
        (1, "Ada", "gold", True),
        (2, "Grace", "silver", True),
        (3, "Edsger", None, True),
    ]
    detail = _history_detail(world, task)
    assert (detail["versions_opened"], detail["versions_filled"]) == (1, 1)
    _people(world, [(1, "Ada", "gold"), (2, "Grace", "silver"), (3, "Edsger", "bronze")])

    later = _run_people(world)

    assert later.status is TaskStatus.SUCCEEDED, later.error_message
    assert _versions(world) == [
        (1, "Ada", "gold", True),
        (2, "Grace", "silver", True),
        (3, "Edsger", "bronze", True),
        (3, "Edsger", None, False),
    ]


@pytest.mark.parametrize(
    ("columns", "change"),
    [("id", "removed name"), ("id, CAST(name AS BIGINT) AS name", "name")],
    ids=["drop", "retype"],
)
def test_dropping_or_retyping_a_column_of_a_history_table_stays_refused(
    world: World, columns: str, change: str
) -> None:
    """Decision 1: only adding a column needs no step; the table keeps the rest."""
    _people(world, [(1, "1", None)])
    _keeping_people(world, "id, name")
    assert _run_people(world).status is TaskStatus.SUCCEEDED
    _keeping_people(world, columns)

    task = _run_people(world)

    assert task.status is TaskStatus.FAILED
    assert task.error_message is not None
    assert change in task.error_message
    assert _versions(world) == [(1, "1", None, True)]


def test_a_null_the_result_gives_when_the_column_is_added_is_a_value(world: World) -> None:
    """Only a key the run lacks waits; a NULL it returns is the key's value (#426)."""
    _people(world, [(1, "Ada", None), (2, "Grace", None)])
    _keeping_people(world, "id, name")
    assert _run_people(world).status is TaskStatus.SUCCEEDED
    _keeping_people(world, "id, name, tier")
    assert _run_people(world).status is TaskStatus.SUCCEEDED
    _people(world, [(1, "Ada", "gold"), (2, "Grace", None)])

    task = _run_people(world)

    assert task.status is TaskStatus.SUCCEEDED, task.error_message
    assert _versions(world) == [
        (1, "Ada", "gold", True),
        (1, "Ada", None, False),
        (2, "Grace", None, True),
    ]


def test_an_add_that_fills_nothing_records_the_column_and_a_later_value_fills_the_lacked_key(
    world: World,
) -> None:
    """A schema-only add has its event; the key it lacked is filled later (#426)."""
    _people(world, [(1, "Ada", None), (2, "Grace", None)])
    _keeping_people(world, "id, name")
    assert _run_people(world).status is TaskStatus.SUCCEEDED
    _people(world, [(1, "Ada", None)])
    _keeping_people(world, "id, name, tier")

    added = _run_people(world)

    assert added.status is TaskStatus.SUCCEEDED, added.error_message
    with world.session() as session:
        events = session.scalars(
            select(AuditEvent).where(AuditEvent.event_type == AuditEventType.TABLE_WRITE)
        ).all()
        details = [e.detail for e in events if e.detail.get("target") == "gold.dim_people"]
    assert details[-1]["columns_added"] == ["tier"]
    assert details[-1]["schema_diff"]["added"] == [{"name": "tier", "type": "string"}]
    _people(world, [(1, "Ada", None), (2, "Grace", "silver")])

    later = _run_people(world)

    assert later.status is TaskStatus.SUCCEEDED, later.error_message
    assert _versions(world) == [(1, "Ada", None, True), (2, "Grace", "silver", True)]


@pytest.mark.slow
def test_a_set_back_fill_leaves_the_key_seen_so_a_later_value_opens_a_version(
    world: World,
) -> None:
    """A run takes the keys it gives off the record; a set-back does not put them back.

    That errs toward opening a version rather than backdating a value (#426).
    """
    _people(world, [(1, "Ada", None), (2, "Grace", None)])
    _keeping_people(world, "id, name")
    assert _run_people(world).status is TaskStatus.SUCCEEDED
    _people(world, [(1, "Ada", "gold")])
    _keeping_people(world, "id, name, tier")
    assert _run_people(world).status is TaskStatus.SUCCEEDED
    _people(world, [(1, "Ada", "gold"), (2, "Grace", "lead")])
    no_lead = _check(
        "no_lead", "SELECT id FROM gold.dim_people WHERE tier = 'lead'", table="gold.dim_people"
    )
    _keeping_people(world, "id, name, tier", checks=[no_lead])

    assert _run_people(world).status is TaskStatus.FAILED
    assert _versions(world) == [(1, "Ada", "gold", True), (2, "Grace", None, True)]
    _people(world, [(1, "Ada", "gold"), (2, "Grace", "silver")])
    _keeping_people(world, "id, name, tier")

    assert _run_people(world).status is TaskStatus.SUCCEEDED
    assert _versions(world) == [
        (1, "Ada", "gold", True),
        (2, "Grace", "silver", True),
        (2, "Grace", None, False),
    ]


def test_a_lacked_key_that_comes_back_with_null_no_longer_waits(world: World) -> None:
    """Missing at the add, back with NULL, then a value: two versions for the key (#426)."""
    _people(world, [(1, "Ada", None), (2, "Grace", None)])
    _keeping_people(world, "id, name")
    assert _run_people(world).status is TaskStatus.SUCCEEDED
    _people(world, [(1, "Ada", "gold")])
    _keeping_people(world, "id, name, tier")
    assert _run_people(world).status is TaskStatus.SUCCEEDED
    _people(world, [(1, "Ada", "gold"), (2, "Grace", None)])
    assert _run_people(world).status is TaskStatus.SUCCEEDED
    with world.session() as session:
        assert session.scalars(select(HistoryWaitingFill)).all() == []
    _people(world, [(1, "Ada", "gold"), (2, "Grace", "silver")])

    assert _run_people(world).status is TaskStatus.SUCCEEDED
    assert _versions(world) == [
        (1, "Ada", "gold", True),
        (2, "Grace", "silver", True),
        (2, "Grace", None, False),
    ]


@pytest.mark.slow
def test_a_set_back_add_is_added_again_by_the_next_run(world: World) -> None:
    """A failed check sets the add back: the old schema returns, and a later add works."""
    _people(world, [(1, "Ada", "gold"), (2, "Grace", None)])
    _keeping_people(world, "id, name")
    assert _run_people(world).status is TaskStatus.SUCCEEDED
    _people(world, [(1, "Ada", "gold")])
    no_gold = _check(
        "no_gold", "SELECT id FROM gold.dim_people WHERE tier = 'gold'", table="gold.dim_people"
    )
    _keeping_people(world, "id, name, tier", checks=[no_gold])

    assert _run_people(world).status is TaskStatus.FAILED
    assert _versions(world) == [(1, "Ada", None, True), (2, "Grace", None, True)]
    with world.session() as session:
        (stale,) = session.scalars(select(HistoryWaitingFill)).all()
        stale_id = stale.field_id
    _people(world, [(1, "Ada", "silver")])
    _keeping_people(world, "id, name, tier")

    assert _run_people(world).status is TaskStatus.SUCCEEDED
    assert _versions(world) == [(1, "Ada", "silver", True), (2, "Grace", None, True)]
    with world.session() as session:
        assert stale_id not in {w.field_id for w in session.scalars(select(HistoryWaitingFill))}
    _people(world, [(1, "Ada", "silver"), (2, "Grace", "bronze")])

    assert _run_people(world).status is TaskStatus.SUCCEEDED
    assert _versions(world) == [(1, "Ada", "silver", True), (2, "Grace", "bronze", True)]


def test_a_dropped_and_undropped_history_table_keeps_its_waiting_versions(world: World) -> None:
    """The waiting record goes into the tombstone and comes back with the table (#426)."""
    _people(world, [(1, "Ada", None), (2, "Grace", None)])
    _keeping_people(world, "id, name")
    assert _run_people(world).status is TaskStatus.SUCCEEDED
    _people(world, [(1, "Ada", "gold")])
    _keeping_people(world, "id, name, tier")
    assert _run_people(world).status is TaskStatus.SUCCEEDED
    ref = TableRef.from_dotted("dev", "gold.dim_people")
    with world.session() as session:
        catalog = CatalogService(session, StorageResolver(session), AllowAllAuthorization())
        catalog.drop_table(world.admin, ref)
        assert session.scalars(select(HistoryWaitingFill)).all() == []
        catalog.undrop_table(world.admin, ref)
    _people(world, [(1, "Ada", "gold"), (2, "Grace", "silver")])

    task = _run_people(world)

    assert task.status is TaskStatus.SUCCEEDED, task.error_message
    assert _versions(world) == [(1, "Ada", "gold", True), (2, "Grace", "silver", True)]
