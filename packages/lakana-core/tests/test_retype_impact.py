"""A run that retypes a column warns of what other repositories use it for (#446)."""

from __future__ import annotations

import dataclasses
import itertools
import uuid
from pathlib import Path

import pyarrow as pa
import pytest
from core_test_helpers import _prepared_catalog, python_task_run
from graph_test_helpers import TABLES, Grants, StarWorld, point, sales_manifest
from pyiceberg.schema import Schema
from pyiceberg.table.update import AddSchemaUpdate, AssertCurrentSchemaId, SetCurrentSchemaUpdate
from pyiceberg.types import LongType, NestedField
from sqlalchemy import select

from lakana_core.auth import Action, AllowAllAuthorization, PrincipalRef, RunContext, Securable
from lakana_core.catalog import retype_impact as retype_impact_module
from lakana_core.catalog.graph_service import GraphService
from lakana_core.catalog.retype_impact import ImpactUseView, ImpactWarningView
from lakana_core.errors import GraphBusyError, PermissionDenied
from lakana_core.identifiers import TableRef
from lakana_core.models import Environment, Run, TaskRun, WriteMode
from lakana_core.policy.schema_change import COLUMNS_CHANGED_NOTE
from lakana_core.runs.service import RunCaps, RunService

_DIM = "gold.dim_store"


def _retype_the_store_name(
    star: StarWorld, principal: PrincipalRef, tmp_path: Path, *, commit: bool = False
) -> uuid.UUID:
    """Let `sales` read `store_name`, then retype it (string to long) in a run of `stores`.

    `gold.fact_sales` lists its columns and traces `net_amount` to `gold.dim_store.store_name`,
    so its asset, its measure `net_amount` and the term `net_revenue` on that column use it.

    Parameters
    ----------
    star
        The world.
    principal
        The run principal.
    tmp_path
        The storage root.
    commit
        Retype through an Iceberg commit (`commit_table`, as a Python task's PyIceberg does)
        rather than a write of the catalog's own (`write_batches`).

    Returns
    -------
    uuid.UUID
        The run.
    """
    sales = sales_manifest()
    sales["assets"][2]["lineage"] = {
        "net_amount": [{"table": _DIM, "column": "store_name"}],
    }
    point(star.session, star.env_id, star.repos["sales"], sales)
    catalog = _prepared_catalog(star.session, tmp_path, AllowAllAuthorization())
    star.session.scalars(select(Environment)).one().is_protected = False
    star.session.commit()
    task = python_task_run(star.session, principal.id, asset=_DIM)
    run = star.session.get(Run, task.run_id)
    assert run is not None
    run.repository_id = star.repos["stores"].id
    star.session.commit()
    bound = dataclasses.replace(principal, run_context=RunContext(task_run_id=task.id, claim=1))
    if commit:
        ref = TableRef.from_dotted("dev", _DIM)
        metadata = catalog.load_table(principal, ref).metadata
        retyped = NestedField(metadata.last_column_id + 1, "store_name", LongType(), required=False)
        kept = [f for f in metadata.schema().fields if f.name != "store_name"]
        next_id = max(s.schema_id for s in metadata.schemas) + 1
        catalog.commit_table(
            bound,
            ref,
            requirements=[AssertCurrentSchemaId(current_schema_id=metadata.current_schema_id)],
            updates=[
                AddSchemaUpdate(schema_=Schema(*kept, retyped, schema_id=next_id)),
                SetCurrentSchemaUpdate(schema_id=-1),
            ],
        )
        return task.run_id
    rows = pa.table(
        {"store_id": pa.array([1], pa.int64()), "store_name": pa.array([7], pa.int64())}
    )
    catalog.write_batches(
        bound,
        TableRef.from_dotted("dev", _DIM),
        mode=WriteMode.REPLACE,
        schema=rows.schema,
        batches=rows.to_batches(),
        evolve_schema=True,
    )
    return task.run_id


def _warnings(
    star: StarWorld, principal: PrincipalRef, run_id: uuid.UUID, grants: Grants
) -> tuple[str | None, tuple[ImpactWarningView, ...]]:
    """Read the retyped task's note and impact warnings as a reader with `grants`.

    Parameters
    ----------
    star
        The world.
    principal
        The reader.
    run_id
        The run.
    grants
        What the reader may do.

    Returns
    -------
    tuple
        The task's `schema_note` and `impact_warnings`.
    """
    star.session.expire_all()
    service = RunService(star.session, grants, caps=RunCaps(max_retries=5, max_timeout_seconds=600))
    (task,) = [t for t in service.get(principal, "dev", run_id).tasks if t.asset == _DIM]
    return task.schema_note, task.impact_warnings


@pytest.mark.parametrize("commit", [False, True], ids=["write", "iceberg_commit"])
def test_a_retyping_run_names_what_other_repositories_use_the_column_for(
    star: StarWorld, principal: PrincipalRef, tmp_path: Path, commit: bool
) -> None:
    run_id = _retype_the_store_name(star, principal, tmp_path, commit=commit)

    note, (warning,) = _warnings(star, principal, run_id, Grants(others=True))
    assert note == COLUMNS_CHANGED_NOTE
    assert (warning.table, warning.column) == (_DIM, "store_name")
    assert warning.uses == (
        ImpactUseView("asset", "gold.fact_sales", "sales"),
        ImpactUseView("term", "net_revenue", "sales"),
        ImpactUseView("measure", "gold.fact_sales.net_amount", "sales"),
    )
    assert warning.message == (
        "This run changed the type of column `store_name` of `gold.dim_store`, which other "
        "repositories use; tell their owners, and see everything it affects with: lakana graph "
        "impact --env dev gold.dim_store --column store_name — what uses it: asset "
        "`gold.fact_sales` (sales), glossary term `net_revenue` (sales), measure "
        "`gold.fact_sales.net_amount` (sales)"
    )


@pytest.mark.parametrize(
    "grants",
    [
        Grants(set(TABLES) - {"gold.fact_sales"}, others=True),
        Grants(others=True, environment=False),
    ],
    ids=["no_read_of_the_fact", "no_read_environment"],
)
def test_the_warning_is_withheld_from_a_reader_who_may_not_see_what_it_names(
    star: StarWorld, principal: PrincipalRef, tmp_path: Path, grants: Grants
) -> None:
    run_id = _retype_the_store_name(star, principal, tmp_path)

    note, warnings = _warnings(star, principal, run_id, grants)
    assert note == COLUMNS_CHANGED_NOTE  # the note is everyone's; only the uses are withheld
    assert warnings == ()


@pytest.mark.parametrize("error", [RuntimeError("storage gone"), GraphBusyError("busy")])
def test_a_run_whose_impact_cannot_be_computed_still_writes_and_says_so(
    star: StarWorld,
    principal: PrincipalRef,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
) -> None:
    def fail(*_args: object, **_kwargs: object) -> None:
        raise error

    monkeypatch.setattr(GraphService, "breakage", fail)
    run_id = _retype_the_store_name(star, principal, tmp_path)

    task = star.session.scalars(select(TaskRun).where(TaskRun.run_id == run_id)).one()
    assert task.schema_change_json is not None  # the write landed with its note
    _, (warning,) = _warnings(star, principal, run_id, Grants(others=True))
    assert (warning.table, warning.column, warning.uses) == (_DIM, "store_name", ())
    assert warning.message == (
        "This run changed the type of column `store_name` of `gold.dim_store`, and Lakana could "
        "not check in time what other repositories use it; see it with: lakana graph impact "
        "--env dev gold.dim_store --column store_name"
    )


def test_a_write_outside_a_run_computes_no_impact(
    star: StarWorld, principal: PrincipalRef, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[object] = []
    monkeypatch.setattr(GraphService, "breakage", lambda *args, **_kw: asked.append(args) or {})
    catalog = _prepared_catalog(star.session, tmp_path, AllowAllAuthorization())
    star.session.scalars(select(Environment)).one().is_protected = False
    star.session.commit()
    rows = pa.table(
        {"store_id": pa.array([1], pa.int64()), "store_name": pa.array([7], pa.int64())}
    )
    catalog.write_batches(
        principal,
        TableRef.from_dotted("dev", _DIM),
        mode=WriteMode.REPLACE,
        schema=rows.schema,
        batches=rows.to_batches(),
        evolve_schema=True,
    )
    assert asked == []


def test_the_graph_service_of_the_check_answers_visibility_and_permits_no_action(
    principal: PrincipalRef,
) -> None:
    sees = retype_impact_module._SeesTheGraph()
    scope = Securable.environment_scope("dev")
    assert sees.permits(principal, Action.READ_ENVIRONMENT, scope)
    assert not sees.permits(principal, Action.MANAGE_POLICY, Securable.instance_scope())
    with pytest.raises(PermissionDenied):
        sees.authorize(principal, Action.READ_ENVIRONMENT, scope)


def test_a_check_past_its_budget_records_each_column_as_unchecked(
    star: StarWorld, principal: PrincipalRef, monkeypatch: pytest.MonkeyPatch
) -> None:
    # conftest lifts the budget for every other test; this one runs out of the real 2 s.
    monkeypatch.setattr(retype_impact_module, "RETYPE_BUDGET_SECONDS", 2.0)
    ticks = itertools.count(0.0, 3.0)
    bound = dataclasses.replace(
        principal, run_context=RunContext(task_run_id=uuid.uuid4(), claim=1)
    )
    found = retype_impact_module.retype_impact(
        star.session, bound, "dev", _DIM, ["store_name"], clock=lambda: next(ticks)
    )
    assert found == ({"table": _DIM, "column": "store_name", "unchecked": True},)


def test_a_column_name_the_graph_cannot_read_is_recorded_as_unchecked(
    star: StarWorld, principal: PrincipalRef
) -> None:
    bound = dataclasses.replace(
        principal, run_context=RunContext(task_run_id=uuid.uuid4(), claim=1)
    )
    found = retype_impact_module.retype_impact(
        star.session, bound, "dev", _DIM, ["a‎b", "store_name"]
    )
    assert found == ({"table": _DIM, "column": "a‎b", "unchecked": True, "unreadable": True},)


def test_an_unreadable_column_name_gets_its_own_line_not_the_timeout_one() -> None:
    entries = retype_impact_module.stored_entries(
        {"impact": [{"table": _DIM, "column": "a‎b", "unchecked": True, "unreadable": True}]}
    )
    (view,) = retype_impact_module.impact_for_reader(
        entries, "dev", lambda _t: True, reads_environment=True
    )
    assert "could not check in time" not in view.message
    assert "control or format character" in view.message
    assert f"lakana graph impact --env dev {_DIM}" in view.message


def test_stored_entries_skip_what_this_module_did_not_write() -> None:
    use = {
        "table": _DIM,
        "column": "c",
        "kind": "measure",
        "name": "m",
        "repository": "r",
        "tables": [_DIM],
    }
    stored = {"impact": [7, {"table": 1, "column": "c"}, {**use, "kind": "mask"}, use]}
    (entry,) = retype_impact_module.stored_entries(stored)
    assert entry.use == ImpactUseView("measure", "m", "r")


def test_a_stored_use_naming_a_table_that_is_no_table_name_is_withheld(
    star: StarWorld, principal: PrincipalRef, tmp_path: Path
) -> None:
    run_id = _retype_the_store_name(star, principal, tmp_path)
    task = star.session.scalars(select(TaskRun).where(TaskRun.run_id == run_id)).one()
    held = dict(task.schema_change_json or {})
    held["impact"] = [{**entry, "tables": ["not a table"]} for entry in held["impact"]]
    task.schema_change_json = held
    star.session.commit()
    assert _warnings(star, principal, run_id, Grants(others=True))[1] == ()
