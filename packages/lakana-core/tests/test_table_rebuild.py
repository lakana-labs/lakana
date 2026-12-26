"""Rebuild: drop a table a deployed project builds and queue a run of its asset, in one go.

A rebuild is an operational action on a table that git owns. It drops the table, which keeps
its undo period (`TABLE_DROPPED` with reason ``rebuild``), records `TABLE_REBUILT`, and queues a
run of exactly the asset that builds it. Nothing is written when the run cannot be queued, so a
person is never left with a dropped table and no run.
"""

from __future__ import annotations

import dataclasses
import logging
import uuid
from pathlib import Path
from unittest import mock

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from core_test_helpers import (
    ARTIFACT_REF,
    ActionAllowList,
    _minimal_schema,
    _prepared_catalog,
    artifact_service,
    deploy_assets,
    python_task_run,
    store_version,
)
from pyiceberg.schema import Schema
from pyiceberg.types import LongType, NestedField
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from lakana_core.auth import (
    Action,
    AllowAllAuthorization,
    AuthorizationService,
    PrincipalRef,
    RunContext,
    SecurableKind,
)
from lakana_core.catalog.rebuild import (
    NOT_BUILT_BY_A_PROJECT,
    REBUILD_ARTIFACT,
    REBUILD_RUN_ACTIVE,
    REBUILD_RUN_ACTIVE_UNREAD,
    REBUILD_SELECTION_MISMATCH,
    TableRebuild,
)
from lakana_core.catalog.service import CatalogService
from lakana_core.errors import (
    ConflictError,
    NameReservedError,
    NotFoundError,
    PermissionDenied,
    ValidationError,
)
from lakana_core.grants.authorization import GrantAuthorization
from lakana_core.grants.service import GrantService
from lakana_core.identifiers import NamespacePath, TableRef
from lakana_core.models import (
    AuditEvent,
    AuditEventType,
    Principal,
    PrincipalType,
    Run,
    Table,
    TableColumn,
    TableLocation,
    TableLocationState,
    TaskRun,
    WriteMode,
)
from lakana_core.policy.resolver import PolicyResolver
from lakana_core.policy.row_filters import RowFilterService
from lakana_core.runs.selection import Selection
from lakana_core.runs.service import NO_RUN_PRINCIPAL_MESSAGE, ActiveRunError, RunService

_SILVER = NamespacePath.from_parts(["silver"])
_CLEAN = TableRef("dev", _SILVER, "clean")
_REASON = "the source was corrected upstream"


def _catalog(session: Session, tmp_path: Path) -> CatalogService:
    """Build a catalog with the `dev` environment and the `silver` namespace.

    Parameters
    ----------
    session
        Database session.
    tmp_path
        The environment's storage root.

    Returns
    -------
    CatalogService
        An allow-all catalog.
    """
    return _prepared_catalog(session, tmp_path, AllowAllAuthorization(), namespaces=[_SILVER])


def _managed(catalog: CatalogService, principal: PrincipalRef) -> uuid.UUID:
    """Create `silver.clean` as a managed table with a location record.

    Parameters
    ----------
    catalog
        The catalog.
    principal
        Who creates it.

    Returns
    -------
    uuid.UUID
        Its id.
    """
    return catalog.create_table(principal, _CLEAN, schema=_minimal_schema()).uuid


def _rebuild(
    session: Session, catalog: CatalogService, authz: AuthorizationService | None = None
) -> TableRebuild:
    """Build the rebuild service over `catalog`.

    Parameters
    ----------
    session
        Database session.
    catalog
        The catalog.
    authz
        The authorization to check; allow-all by default.

    Returns
    -------
    TableRebuild
        The service, with a 7-day undo period.
    """
    authz = authz or AllowAllAuthorization()
    return TableRebuild(session, catalog, RunService(session, authz), authz, undo_days=7)


def _events(session: Session, kind: AuditEventType) -> list[AuditEvent]:
    """Read the audit events of one kind.

    Parameters
    ----------
    session
        Database session.
    kind
        The event type.

    Returns
    -------
    list of AuditEvent
        The events.
    """
    return list(session.scalars(select(AuditEvent).where(AuditEvent.event_type == kind)))


def _audit_rows(session: Session) -> int:
    """Count the audit rows.

    Parameters
    ----------
    session
        Database session.

    Returns
    -------
    int
        How many there are.
    """
    return session.execute(select(func.count()).select_from(AuditEvent)).scalar_one()


def _assert_intact(session: Session, table_id: uuid.UUID) -> None:
    """Assert that the table was not dropped: its row, no tombstone, no drop event.

    Parameters
    ----------
    session
        Database session.
    table_id
        The table's id.
    """
    session.rollback()
    assert session.get(Table, table_id) is not None
    dropped = session.scalars(
        select(TableLocation).where(TableLocation.state == TableLocationState.DROPPED)
    ).all()
    assert dropped == []
    assert _events(session, AuditEventType.TABLE_DROPPED) == []


def test_rebuild_drops_the_table_and_queues_a_run_of_its_asset(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    catalog = _catalog(session, tmp_path)
    table_id = _managed(catalog, principal)
    deploy_assets(session, "dev", "analytics", {"silver.clean": {}, "silver.other": {}})

    result = _rebuild(session, catalog).rebuild(principal, _CLEAN, reason=f"  {_REASON} ")

    assert result.ref == _CLEAN
    assert result.repository == "analytics"
    assert result.path == "assets/silver/clean.sql"
    run = session.get(Run, result.run_id)
    assert run is not None
    assert run.selection_json == {
        "patterns": ["silver.clean"],
        "upstream": False,
        "downstream": False,
    }
    tasks = session.scalars(select(TaskRun.asset).where(TaskRun.run_id == run.id)).all()
    assert list(tasks) == ["silver.clean"]
    assert session.get(Table, table_id) is None
    (dropped,) = catalog.list_dropped_tables(principal, "dev", _SILVER).items
    assert (dropped.name, dropped.restorable) == ("clean", True)
    (drop,) = _events(session, AuditEventType.TABLE_DROPPED)
    assert drop.detail["reason"] == "rebuild"
    assert drop.detail["rebuild_reason"] == _REASON
    (rebuilt,) = _events(session, AuditEventType.TABLE_REBUILT)
    assert rebuilt.detail == {"table_id": str(table_id), "reason": _REASON, "run_id": str(run.id)}
    assert rebuilt.securable_table == "clean"


def test_the_drop_a_refused_rebuild_suggests_quotes_a_name_with_a_space(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    """The name is one word of the command, and as it is in the text."""
    catalog = _catalog(session, tmp_path)
    ref = TableRef("dev", _SILVER, "clean rows")
    catalog.create_table(principal, ref, schema=_minimal_schema())
    deploy_assets(session, "dev", "analytics", {"silver.other": {}})

    with pytest.raises(ConflictError) as refused:
        _rebuild(session, catalog).rebuild(principal, ref, reason=_REASON)

    assert str(refused.value).startswith("`silver.clean rows` is not built")
    assert "`lakana table delete 'silver.clean rows' --env dev`" in str(refused.value)


def test_rebuild_of_a_table_no_project_builds_points_to_drop(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    catalog = _catalog(session, tmp_path)
    table_id = _managed(catalog, principal)
    deploy_assets(session, "dev", "analytics", {"silver.other": {}})

    with pytest.raises(ConflictError) as refused:
        _rebuild(session, catalog).rebuild(principal, _CLEAN, reason=_REASON)

    assert str(refused.value) == NOT_BUILT_BY_A_PROJECT.format(
        name="silver.clean", environment="dev"
    )
    _assert_intact(session, table_id)


def test_rebuild_of_an_artifact_is_refused(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    catalog = _prepared_catalog(
        session, tmp_path, AllowAllAuthorization(), namespaces=[ARTIFACT_REF.namespace]
    )
    store_version(artifact_service(session, tmp_path), principal, ARTIFACT_REF, {"m": b"one"})
    artifact_id = session.execute(
        select(Table.id).where(Table.name == ARTIFACT_REF.name)
    ).scalar_one()
    deploy_assets(
        session,
        "dev",
        "analytics",
        {ARTIFACT_REF.dotted(): {"kind": "python", "output": "artifact"}},
    )

    with pytest.raises(ConflictError) as refused:
        _rebuild(session, catalog).rebuild(principal, ARTIFACT_REF, reason=_REASON)

    assert str(refused.value) == REBUILD_ARTIFACT.format(name=ARTIFACT_REF.dotted())
    session.rollback()
    assert session.get(Table, artifact_id) is not None
    assert _events(session, AuditEventType.TABLE_REBUILT) == []
    assert session.scalars(select(Run)).all() == []


def test_rebuild_of_a_table_under_an_artifact_assets_name_queues_that_asset(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    catalog = _catalog(session, tmp_path)
    table_id = _managed(catalog, principal)
    deploy_assets(
        session,
        "dev",
        "analytics",
        {"silver.clean": {"kind": "python", "output": "artifact", "path": "assets/clean.py"}},
    )

    result = _rebuild(session, catalog).rebuild(principal, _CLEAN, reason=_REASON)

    assert result.path == "assets/clean.py"
    tasks = session.scalars(select(TaskRun.asset).where(TaskRun.run_id == result.run_id)).all()
    assert list(tasks) == ["silver.clean"]
    assert session.get(Table, table_id) is None


@pytest.mark.parametrize("allowed", [Action.DROP_TABLE, Action.RUN])
def test_rebuild_needs_drop_table_and_run(
    session: Session, tmp_path: Path, principal: PrincipalRef, allowed: Action
) -> None:
    catalog = _catalog(session, tmp_path)
    table_id = _managed(catalog, principal)
    deploy_assets(session, "dev", "analytics", {"silver.clean": {}})

    with pytest.raises(PermissionDenied):
        _rebuild(session, catalog, ActionAllowList(allowed)).rebuild(
            principal, _CLEAN, reason=_REASON
        )

    _assert_intact(session, table_id)


@pytest.mark.parametrize("seen_at_first", [True, False], ids=["there before", "lands meanwhile"])
def test_rebuild_while_a_row_filter_on_the_table_applies_to_you_drops_nothing(
    session: Session,
    tmp_path: Path,
    principal: PrincipalRef,
    monkeypatch: pytest.MonkeyPatch,
    seen_at_first: bool,
) -> None:
    """A rebuild drops the table, so it asks for the same role as a drop; no run is queued."""
    if not seen_at_first:
        monkeypatch.setattr(PolicyResolver, "any_applies", lambda *_, **__: False)
    catalog = _catalog(session, tmp_path)
    table_id = _managed(catalog, principal)
    deploy_assets(session, "dev", "analytics", {"silver.clean": {}})
    RowFilterService(session, AllowAllAuthorization(), catalog).create(
        principal,
        principal=principal.name,
        environment="dev",
        namespace="silver",
        table="clean",
        expression="false",
    )
    authz = ActionAllowList(Action.DROP_TABLE, Action.RUN)
    with pytest.raises(PermissionDenied, match="rebuilding the table") as refused:
        _rebuild(session, catalog, authz).rebuild(principal, _CLEAN, reason=_REASON)
    assert refused.value.code == "policy_applies_to_you"
    _assert_intact(session, table_id)
    assert session.scalars(select(Run)).all() == []


def test_rebuild_names_the_file_only_to_a_caller_who_may_read_the_table(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    """Ruling 2: without `READ_TABLE` the answer does not name the file."""
    catalog = _catalog(session, tmp_path)
    _managed(catalog, principal)
    deploy_assets(session, "dev", "analytics", {"silver.clean": {}})
    authz = ActionAllowList(Action.DROP_TABLE, Action.RUN)

    result = _rebuild(session, catalog, authz).rebuild(principal, _CLEAN, reason=_REASON)

    assert (result.repository, result.path) == ("analytics", None)


def _granted_user(session: Session, *table_actions: Action) -> PrincipalRef:
    """Make a user with `RUN` on `dev` and the given actions on `silver.clean` alone.

    Parameters
    ----------
    session
        Database session; commits.
    *table_actions
        The actions granted on the table itself.

    Returns
    -------
    PrincipalRef
        The user.
    """
    user = PrincipalRef(id=uuid.uuid4(), name="rebuilder", type=PrincipalType.USER)
    session.add(Principal(id=user.id, type=user.type, name=user.name, is_active=True))
    session.commit()
    grants = GrantService(session, AllowAllAuthorization())
    grants.grant(
        user,
        principal=user.name,
        action=Action.RUN,
        kind=SecurableKind.ENVIRONMENT,
        environment="dev",
    )
    for action in table_actions:
        grants.grant(
            user,
            principal=user.name,
            action=action,
            kind=SecurableKind.TABLE,
            environment="dev",
            namespace="silver",
            table="clean",
        )
    return user


@pytest.mark.parametrize(
    ("table_actions", "path"),
    [
        ((Action.DROP_TABLE, Action.READ_TABLE), "assets/silver/clean.sql"),
        ((Action.DROP_TABLE,), None),
    ],
)
def test_a_read_granted_on_the_table_itself_names_the_file(
    session: Session,
    tmp_path: Path,
    principal: PrincipalRef,
    table_actions: tuple[Action, ...],
    path: str | None,
) -> None:
    """The read is decided before the drop revokes the table's own grants and deletes its row."""
    catalog = _catalog(session, tmp_path)
    _managed(catalog, principal)
    deploy_assets(session, "dev", "analytics", {"silver.clean": {}})
    user = _granted_user(session, *table_actions)

    result = _rebuild(session, catalog, GrantAuthorization(session)).rebuild(
        user, _CLEAN, reason=_REASON
    )

    assert result.path == path


def _stored_starred(session: Session, catalog: CatalogService, principal: PrincipalRef) -> TableRef:
    """Create `silver.c*` as an older release stored it: a new name may not hold `*` (#609).

    Parameters
    ----------
    session
        Database session.
    catalog
        The catalog.
    principal
        The acting principal.

    Returns
    -------
    TableRef
        The stored table.
    """
    catalog.create_table(principal, TableRef("dev", _SILVER, "cstar"), schema=_minimal_schema())
    session.execute(update(Table).where(Table.name == "cstar").values(name="c*"))
    session.commit()
    return TableRef("dev", _SILVER, "c*")


def test_a_selection_of_more_than_its_asset_drops_nothing(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    """Were the pattern to take another asset too, the rebuild is refused before any write."""
    catalog = _catalog(session, tmp_path)
    _managed(catalog, principal)
    clean_id = catalog.load_table(principal, _CLEAN).uuid
    deploy_assets(session, "dev", "analytics", {"silver.clean": {}, "silver.cost": {}})

    with (
        mock.patch(
            "lakana_core.catalog.rebuild.Selection", lambda patterns: Selection(("silver.c*",))
        ),
        pytest.raises(ConflictError) as refused,
    ):
        _rebuild(session, catalog).rebuild(principal, _CLEAN, reason=_REASON)

    assert str(refused.value) == REBUILD_SELECTION_MISMATCH.format(name="silver.clean", assets=2)
    _assert_intact(session, clean_id)
    assert session.scalars(select(Run)).all() == []


def _run_principal(session: Session, principal: PrincipalRef, ref: TableRef) -> PrincipalRef:
    """Act as the running task of `ref`'s asset, as the rebuild's run does.

    Parameters
    ----------
    session
        Database session.
    principal
        The run's principal.
    ref
        The asset's table.

    Returns
    -------
    PrincipalRef
        `principal` with the task's run context.
    """
    task = python_task_run(session, principal.id, asset=ref.dotted(), kind="sql")
    return dataclasses.replace(principal, run_context=RunContext(task_run_id=task.id, claim=1))


@pytest.mark.parametrize("kind", ["table", "view", "external table"])
def test_a_rebuild_of_a_stored_reserved_name_keeps_working(
    session: Session,
    tmp_path: Path,
    principal: PrincipalRef,
    caplog: pytest.LogCaptureFixture,
    kind: str,
) -> None:
    """#963 refuses new names only: the rebuild drops it, and its run creates it again, warned."""
    catalog = _catalog(session, tmp_path)
    plain = TableRef("dev", _SILVER, "old")
    if kind == "table":
        catalog.create_table(principal, plain, schema=_minimal_schema())
    elif kind == "view":
        catalog.create_or_replace_view(
            principal, plain, sql="SELECT 1 AS id", references=[], columns=[]
        )
    else:
        (tmp_path / "raw" / "old").mkdir(parents=True)
        pq.write_table(pa.table({"id": [1]}), tmp_path / "raw" / "old" / "part-0.parquet")
        catalog.create_external_table(
            principal, plain, location_pattern="raw/old/*.parquet", format="parquet"
        )
    session.execute(update(Table).where(Table.name == "old").values(name="old__v1"))
    session.commit()
    stored = TableRef("dev", _SILVER, "old__v1")
    materialize = "view" if kind == "view" else "table"
    deploy_assets(session, "dev", "analytics", {"silver.old__v1": {"materialize": materialize}})
    authz = AllowAllAuthorization()
    # No undo period: the table keeps no tombstone that would let its name through.
    rebuild = TableRebuild(session, catalog, RunService(session, authz), authz, undo_days=0)

    result = rebuild.rebuild(principal, stored, reason=_REASON)

    assert session.get(Run, result.run_id) is not None
    assert session.scalars(select(Table).where(Table.name == "old__v1")).all() == []
    run = _run_principal(session, principal, stored)
    with caplog.at_level(logging.WARNING, logger="lakana_core.catalog.service"):
        if kind == "view":
            catalog.create_or_replace_view(
                run, stored, sql="SELECT 1 AS id", references=[], columns=[]
            )
        else:
            catalog.write_batches(
                run,
                stored,
                mode=WriteMode.CREATE,
                schema=_minimal_schema().as_arrow(),
                batches=iter(()),
            )
    assert session.scalars(select(Table.name).where(Table.name == "old__v1")).one() == "old__v1"
    (warning,) = [r.getMessage() for r in caplog.records if "old__v1" in r.getMessage()]
    assert warning == (
        "silver.old__v1 ends in two underscores and a word, which Lakana keeps for its own "
        "tables. A run of its asset created it because a current deployment declares it; from "
        "1.0.0 it is refused. Rename it in its project, in git, or rename the table: "
        "lakana table rename silver.old__v1 --to old_v1 --env dev"
    )


def test_a_run_may_not_take_a_reserved_name_no_deployment_declares(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    """Only the name its project declares, which existed when it was deployed."""
    catalog = _catalog(session, tmp_path)
    deploy_assets(session, "dev", "analytics", {"silver.clean": {}})
    new = TableRef("dev", _SILVER, "new__v1")
    run = _run_principal(session, principal, new)

    with pytest.raises(NameReservedError, match="`new__v1` ends in two underscores"):
        catalog.create_or_replace_view(run, new, sql="SELECT 1 AS id", references=[], columns=[])


def test_a_rebuild_of_a_name_no_new_table_may_have_drops_nothing(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    """The run could not create it again."""
    catalog = _catalog(session, tmp_path)
    starred = _stored_starred(session, catalog, principal)
    starred_id = catalog.load_table(principal, starred).uuid
    deploy_assets(session, "dev", "analytics", {"silver.c*": {}})

    with pytest.raises(ValidationError, match=r"U\+002A"):
        _rebuild(session, catalog).rebuild(principal, starred, reason=_REASON)

    _assert_intact(session, starred_id)
    assert session.scalars(select(Run)).all() == []


def test_a_dropped_tables_columns_may_be_created_again_but_not_a_refused_name(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    """A tombstone keeps the columns the table had from counting as new, and nothing else."""
    catalog = _catalog(session, tmp_path)
    _managed(catalog, principal)
    session.execute(
        update(TableColumn)
        .where(TableColumn.table_id == catalog.load_table(principal, _CLEAN).uuid)
        .values(name="amount\xa0eur")
    )
    session.commit()
    catalog.drop_table(principal, _CLEAN)
    starred = _stored_starred(session, catalog, principal)
    catalog.drop_table(principal, starred)
    old = NestedField(1, "amount\xa0eur", LongType(), required=False)
    unseen = NestedField(2, "x\u3164", LongType(), required=False)

    with pytest.raises(ValidationError, match=r"U\+002A"):
        catalog.create_table(principal, starred, schema=_minimal_schema())
    with pytest.raises(ValidationError, match=r"U\+3164"):
        catalog.create_table(principal, _CLEAN, schema=Schema(old, unseen))
    with pytest.raises(ValidationError, match=r"U\+00A0"):
        catalog.create_table(principal, TableRef("dev", _SILVER, "fresh"), schema=Schema(old))
    assert catalog.create_table(principal, _CLEAN, schema=Schema(old)).ref == _CLEAN


def test_a_dropped_table_with_a_refused_name_comes_back_only_under_another(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    """An upgrade does not stop for a dropped table, so its name is judged when it returns."""
    catalog = _catalog(session, tmp_path)
    starred = _stored_starred(session, catalog, principal)
    catalog.drop_table(principal, starred)

    with pytest.raises(ValidationError, match=r"U\+002A.* Restore it under another name"):
        catalog.undrop_table(principal, starred)
    assert catalog.undrop_table(principal, starred, new_name="c_star").ref.name == "c_star"


def test_a_row_gone_after_the_run_is_inserted_leaves_no_run(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    """The rebuild rolls back its own run when the row vanished under it; no caller needed."""
    catalog = _catalog(session, tmp_path)
    _managed(catalog, principal)
    deploy_assets(session, "dev", "analytics", {"silver.clean": {}})
    rebuild = _rebuild(session, catalog)
    gone = NotFoundError("Table 'clean' not found in silver.")

    with (
        mock.patch.object(CatalogService, "_lock_table_row", side_effect=gone),
        pytest.raises(NotFoundError),
    ):
        rebuild.rebuild(principal, _CLEAN, reason=_REASON)

    assert session.scalars(select(Run)).all() == []


def test_rebuild_while_a_run_is_active_drops_nothing(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    catalog = _catalog(session, tmp_path)
    table_id = _managed(catalog, principal)
    deploy_assets(session, "dev", "analytics", {"silver.clean": {}})
    active = RunService(session, AllowAllAuthorization()).start(
        principal, "dev", "analytics", Selection()
    )
    before = _audit_rows(session)

    with pytest.raises(ConflictError) as refused:
        _rebuild(session, catalog).rebuild(principal, _CLEAN, reason=_REASON)

    assert str(refused.value) == REBUILD_RUN_ACTIVE.format(
        run_id=active.id, repository="analytics", environment="dev", name="silver.clean"
    )
    _assert_intact(session, table_id)
    assert _audit_rows(session) == before
    assert len(session.scalars(select(Run)).all()) == 1


def test_an_active_run_that_ended_before_it_was_read_is_named_without_an_id(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    """F13: `ActiveRunError.run_id` is `None`; the sentence has no ``Run None``."""
    catalog = _catalog(session, tmp_path)
    table_id = _managed(catalog, principal)
    deploy_assets(session, "dev", "analytics", {"silver.clean": {}})
    rebuild = _rebuild(session, catalog)

    with (
        mock.patch.object(RunService, "insert_run", side_effect=ActiveRunError("gone", None)),
        pytest.raises(ConflictError) as refused,
    ):
        rebuild.rebuild(principal, _CLEAN, reason=_REASON)

    assert str(refused.value) == REBUILD_RUN_ACTIVE_UNREAD.format(
        repository="analytics", environment="dev", name="silver.clean"
    )
    _assert_intact(session, table_id)


def test_rebuild_in_a_protected_environment_without_a_run_principal_drops_nothing(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    catalog = _catalog(session, tmp_path)
    table_id = _managed(catalog, principal)
    deploy_assets(session, "dev", "analytics", {"silver.clean": {}})
    catalog.set_environment_protection(principal, "dev", True)
    glass = dataclasses.replace(principal, break_glass_reason="incident 9: rebuild by hand")
    before = _audit_rows(session)

    with pytest.raises(ConflictError) as refused:
        _rebuild(session, catalog).rebuild(glass, _CLEAN, reason=_REASON)

    assert str(refused.value) == NO_RUN_PRINCIPAL_MESSAGE.format(
        repository="analytics", environment="dev"
    )

    _assert_intact(session, table_id)
    assert _audit_rows(session) == before
    assert session.scalars(select(Run)).all() == []


def test_rebuild_in_a_protected_environment_needs_break_glass(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    catalog = _catalog(session, tmp_path)
    table_id = _managed(catalog, principal)
    deploy_assets(session, "dev", "analytics", {"silver.clean": {}})
    catalog.set_environment_protection(principal, "dev", True)

    with pytest.raises(PermissionDenied):
        _rebuild(session, catalog).rebuild(principal, _CLEAN, reason=_REASON)

    _assert_intact(session, table_id)
    assert session.scalars(select(Run)).all() == []


@pytest.mark.parametrize("reason", ["too short", "two\nlines", "one line, then\nanother one"])
def test_the_rebuild_reason_is_checked(
    session: Session, tmp_path: Path, principal: PrincipalRef, reason: str
) -> None:
    catalog = _catalog(session, tmp_path)
    table_id = _managed(catalog, principal)
    deploy_assets(session, "dev", "analytics", {"silver.clean": {}})

    with pytest.raises(ValidationError, match="The rebuild reason"):
        _rebuild(session, catalog).rebuild(principal, _CLEAN, reason=reason)

    _assert_intact(session, table_id)


def test_a_rebuild_after_a_deploy_that_switches_to_history_runs_the_new_version(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    """A deploy that makes a table a history table is not refused, so a rebuild reads it.

    The deploy keeps no check of the table's columns (a deploy has no output types); the run's
    history write refuses the table without the added columns and points at a rebuild, which
    then queues the version that writes history, not the one before it.
    """
    catalog = _catalog(session, tmp_path)
    _managed(catalog, principal)
    deploy_assets(session, "dev", "analytics", {"silver.clean": {}})
    history = {"write": "history", "key": ["id"], "history": {"valid_from": None}}
    switched = deploy_assets(session, "dev", "analytics", {"silver.clean": history})

    result = _rebuild(session, catalog).rebuild(principal, _CLEAN, reason=_REASON)

    run = session.get(Run, result.run_id)
    assert run is not None
    assert run.job_version_id == switched.id
