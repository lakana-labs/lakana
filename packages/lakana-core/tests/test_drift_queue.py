"""The queue of drift profiles: markers added by commits, claimed by workers (#341)."""

from __future__ import annotations

import dataclasses
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pyarrow as pa
import pytest
from core_test_helpers import python_task_run, stored_model_version
from health_test_helpers import (
    _ORDERS,
    _deployed,
    _environment_id,
    _rows,
    _table_id,
    health_catalog,
)
from model_drift_test_helpers import attempt_read
from pyiceberg.table.snapshots import Operation, Snapshot, Summary
from sqlalchemy import select
from sqlalchemy.orm import Session

from lakana_core.auth import PrincipalRef, RunContext
from lakana_core.catalog.service import CatalogService
from lakana_core.drift import queue as queue_module
from lakana_core.drift.profile import ColumnProfile, Profile
from lakana_core.drift.queue import (
    CLAIM_SECONDS,
    PREDICTIONS,
    SCORING,
    TRAINING,
    ScoringRead,
    claim_due,
    feature_sources,
    features_of,
    finish_profile,
    forget_references,
    mark_predictions_due,
    mark_scoring_due,
    mark_table_due,
    mark_training_due,
    model_version,
    tables_behind_each,
    training_reads,
)
from lakana_core.identifiers import NamespacePath, TableRef
from lakana_core.models import DriftProfile, MlModelVersion, Table, WriteMode
from lakana_core.projects.drift import DriftConfig, entry_drift
from lakana_core.projects.point_in_time import FeatureJoin, point_in_time_sql

_NOW = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
_HOURLY = DriftConfig(columns=("id",))


@pytest.fixture
def catalog(session: Session, tmp_path: Path, principal: PrincipalRef) -> CatalogService:
    """Provide an allow-all catalog with the empty table `silver.orders`.

    Parameters
    ----------
    session
        Database session.
    tmp_path
        Storage root.
    principal
        The creator.

    Returns
    -------
    CatalogService
        The catalog.
    """
    return health_catalog(session, tmp_path, principal)


def _snapshot(
    operation: Operation = Operation.APPEND, added: str | None = "1", *, mark: bool = False
) -> Snapshot:
    """Build a snapshot with a summary.

    Parameters
    ----------
    operation
        Its operation.
    added
        Its ``added-data-files``, or `None` for none in the summary.
    mark
        Whether it carries the mark of Lakana's own compactions.

    Returns
    -------
    Snapshot
        The snapshot.
    """
    extra = {} if added is None else {"added-data-files": added}
    if mark:
        extra |= {
            "lakana.compaction": str(uuid.uuid4()),
            "lakana.data-snapshot-id": "6",
            "lakana.data-committed-at": "0",
        }
    return Snapshot(
        snapshot_id=7,
        sequence_number=3,
        timestamp_ms=0,
        manifest_list="s3://b/m.avro",
        summary=Summary(operation, **extra),
    )


def _mark(session: Session, snapshot: Snapshot, now: datetime) -> DriftProfile | None:
    """Mark `silver.orders` due at a time, adding the marker.

    Parameters
    ----------
    session
        Database session.
    snapshot
        The snapshot.
    now
        The commit's time.

    Returns
    -------
    DriftProfile or None
        The marker.
    """
    table = session.get(Table, _table_id(session))
    assert table is not None
    marker = mark_table_due(
        session,
        table,
        snapshot,
        config=_HOURLY,
        now=now,
        environment_id=_environment_id(session),
        sequence_number=3,
    )
    if marker is not None:
        session.add(marker)
        session.commit()
    return marker


def test_every_thins_the_markers(catalog: CatalogService, session: Session) -> None:
    first = _mark(session, _snapshot(), _NOW)
    assert first is not None
    assert _mark(session, _snapshot(), _NOW + timedelta(minutes=59)) is None
    first.state = "done"
    session.commit()
    assert _mark(session, _snapshot(), _NOW + timedelta(minutes=30)) is None
    assert _mark(session, _snapshot(), _NOW + timedelta(hours=1, seconds=1)) is not None
    failed = session.scalars(select(DriftProfile).where(DriftProfile.id != first.id)).one()
    failed.state = "failed"
    first.created_at = _NOW - timedelta(days=1)
    session.commit()
    # A failed profile does not stand in for one.
    assert _mark(session, _snapshot(), _NOW + timedelta(hours=1, seconds=2)) is not None


def test_a_compaction_adds_none(catalog: CatalogService, session: Session) -> None:
    assert _mark(session, _snapshot(Operation.REPLACE, mark=True), _NOW) is None
    assert _mark(session, _snapshot(Operation.DELETE, added=None), _NOW) is None
    assert _mark(session, _snapshot(Operation.OVERWRITE, added="0"), _NOW) is None
    assert session.scalars(select(DriftProfile)).all() == []


def test_another_clients_replace_is_profiled(catalog: CatalogService, session: Session) -> None:
    # Only the commit's comparison of the files can say that it changed no rows.
    assert _mark(session, _snapshot(Operation.REPLACE), _NOW) is not None


def test_a_snapshot_without_a_summary_is_profiled(
    catalog: CatalogService, session: Session
) -> None:
    bare = Snapshot(snapshot_id=7, sequence_number=3, timestamp_ms=0, manifest_list="s3://b/m.avro")
    assert bare.summary is None
    assert _mark(session, bare, _NOW) is not None


def _due(session: Session, *, task_run_id: uuid.UUID | None = None, at: datetime = _NOW) -> None:
    """Add one due marker of `silver.orders`.

    Parameters
    ----------
    session
        Database session.
    task_run_id
        Its task run.
    at
        When it was added.
    """
    session.add(
        DriftProfile(
            id=uuid.uuid4(),
            environment_id=_environment_id(session),
            subject="table",
            table_id=_table_id(session),
            snapshot_id=1,
            sequence_number=1,
            task_run_id=task_run_id,
            state="due",
            attempts=0,
            reference=False,
            created_at=at,
        )
    )
    session.commit()


def test_claim_skips_locked_rows_and_counts_attempts(
    catalog: CatalogService, session: Session
) -> None:
    own = uuid.uuid4()
    _due(session, task_run_id=own, at=_NOW)
    _due(session, at=_NOW + timedelta(seconds=1))
    (mine,) = claim_due(session, limit=10, now=_NOW, task_run_id=own)
    assert (mine.task_run_id, mine.attempts, mine.claimed_at) == (own, 1, _NOW)
    session.commit()
    # The worker's own row is claimed; the sweep takes the other only.
    (left,) = claim_due(session, limit=10, now=_NOW)
    assert (left.task_run_id, left.attempts) == (None, 1)
    session.commit()
    assert claim_due(session, limit=10, now=_NOW + timedelta(seconds=CLAIM_SECONDS)) == []
    # A claim older than `CLAIM_SECONDS` is a worker that died: the sweep takes it over.
    later = _NOW + timedelta(seconds=CLAIM_SECONDS + 1)
    taken = claim_due(session, limit=1, now=later)
    assert [(row.id, row.attempts) for row in taken] == [(mine.id, 2)]
    session.commit()


def test_finish_stores_the_profile_and_forget_drops_the_flags(
    catalog: CatalogService, session: Session
) -> None:
    _due(session)
    (row,) = claim_due(session, limit=1, now=_NOW)
    row.reference = True
    column = ColumnProfile(name="id", kind="number", rows=1, nulls=0, counts_only=False)
    profile = Profile(rows=1, sampled=None, columns=(column,))
    assert finish_profile(session, row, profile, failed=False, now=_NOW, attempt=1) is True
    session.commit()
    assert (row.state, row.claimed_at, row.done_at, row.profile) == (
        "done",
        None,
        _NOW,
        profile.to_json(),
    )
    forget_references(session, _table_id(session))
    session.commit()
    session.refresh(row)
    assert row.reference is False


def test_a_claim_taken_over_writes_nothing(catalog: CatalogService, session: Session) -> None:
    """A worker whose claim grew old and was taken over leaves the row to the new holder."""
    _due(session)
    (first,) = claim_due(session, limit=1, now=_NOW)
    held = first.attempts
    session.commit()
    later = _NOW + timedelta(seconds=CLAIM_SECONDS + 1)
    (taken,) = claim_due(session, limit=1, now=later)
    session.commit()
    profile = Profile(rows=0, sampled=None, columns=())
    assert finish_profile(session, first, profile, failed=False, now=later, attempt=held) is False
    session.commit()
    session.refresh(taken)
    assert (taken.state, taken.attempts, taken.claimed_at) == ("due", 2, later)
    assert finish_profile(session, taken, None, failed=True, now=later, attempt=2) is True
    session.commit()
    session.refresh(taken)
    assert taken.state == "failed"


def test_a_marker_records_the_writing_task_run(
    catalog: CatalogService, session: Session, principal: PrincipalRef
) -> None:
    """The writer's task run is recorded, so its worker finds its own markers."""
    table = session.get(Table, _table_id(session))
    assert table is not None
    table.drift_config = {"columns": ["id"]}
    session.commit()
    task_run_id = uuid.uuid4()
    marker = catalog._drift_marker(
        table,
        _HOURLY,
        _environment_id(session),
        catalog.load_table(principal, _ORDERS).metadata,
        None,
    )
    assert marker is None  # the table has no snapshot yet
    catalog.append(principal, _ORDERS, _rows([1]))
    session.query(DriftProfile).delete()
    session.commit()
    marker = catalog._drift_marker(
        table,
        _HOURLY,
        _environment_id(session),
        catalog.load_table(principal, _ORDERS).metadata,
        RunContext(task_run_id=task_run_id, claim=1),
    )
    assert marker is not None
    assert marker.task_run_id == task_run_id


def test_a_table_created_with_rows_by_its_run_queues_its_first_profile(
    catalog: CatalogService, session: Session, principal: PrincipalRef
) -> None:
    """A create-mode write takes the deployment's `drift:` and queues the snapshot it made."""
    payments = TableRef("dev", NamespacePath.from_parts(["silver"]), "payments")
    _deployed(
        session,
        {"version": 17, "assets": [{"table": "silver.payments", "drift": entry_drift(_HOURLY)}]},
    )
    task = python_task_run(session, principal.id, asset="silver.payments", kind="sql")
    run = dataclasses.replace(principal, run_context=RunContext(task_run_id=task.id, claim=1))
    batch = pa.record_batch({"id": pa.array([1, 2, 3], pa.int64())})
    catalog.write_batches(
        run, payments, mode=WriteMode.CREATE, schema=batch.schema, batches=iter([batch])
    )
    (marker,) = session.scalars(select(DriftProfile)).all()
    table = session.get(Table, marker.table_id)
    assert table is not None and table.name == "payments"
    assert (marker.state, marker.task_run_id) == ("due", task.id)


def _version(session: Session, *, restricted: list[str] | None = None) -> MlModelVersion:
    """Store version 1 of `gold.m`, trained from `gold.s` with features of `gold.f`.

    Parameters
    ----------
    session
        Database session; committed.
    restricted
        The tables a policy restricted for its training reads.

    Returns
    -------
    MlModelVersion
        The record, with the snapshots its reads saw.
    """
    artifact_id = stored_model_version(
        session, "dev", "gold.m", 1, features=("revenue", "tenure_days")
    )
    version = session.scalars(
        select(MlModelVersion).where(MlModelVersion.artifact_id == artifact_id)
    ).one()
    version.inputs_json = {
        "train": {
            "name": "gold.s",
            "kind": "training_set",
            "snapshots": {"gold.s": 11, "gold.f": 12},
            "version": None,
        }
    }
    version.restricted_json = restricted or []
    session.commit()
    return version


def test_a_trained_version_gets_its_training_profile(
    catalog: CatalogService, session: Session, principal: PrincipalRef
) -> None:
    """One due row per training set, pinned at the record's snapshots, as the run's principal."""
    version = _version(session)
    task = python_task_run(session, principal.id, asset="gold.m")
    sql = "SELECT * FROM gold.s"
    (row,) = mark_training_due(
        session, version, task_run=task, principal_id=principal.id, reads={"train": sql}, now=_NOW
    )
    assert (row.subject, row.state, row.parameter) == (TRAINING, "due", "train")
    assert (row.table_id, row.model_version_id) == (version.artifact_id, version.id)
    assert (row.run_id, row.task_run_id) == (task.run_id, task.id)
    assert row.read == {
        "sql": sql,
        "pins": {"gold.s": 11, "gold.f": 12},
        "principal_id": str(principal.id),
        "columns": ["revenue", "tenure_days"],
        "restricted": [],
    }
    unread = mark_training_due(
        session, version, task_run=task, principal_id=principal.id, reads={"other": sql}, now=_NOW
    )
    assert unread[0].read is not None and unread[0].read["pins"] == {}


def test_the_training_marker_names_the_restricted_tables(
    catalog: CatalogService, session: Session, principal: PrincipalRef
) -> None:
    """The marker keeps the tables a policy restricted; the profile resolves views (D11)."""
    task = python_task_run(session, principal.id, asset="gold.m")
    version = _version(session, restricted=["gold.f"])
    (row,) = mark_training_due(
        session, version, task_run=task, principal_id=principal.id, reads={"train": "S"}, now=_NOW
    )
    assert row.read is not None and row.read["restricted"] == ["gold.f"]


def test_features_of_a_restricted_table_or_a_view_over_it_are_counts_only(
    catalog: CatalogService, session: Session, principal: PrincipalRef
) -> None:
    """A feature counts only when a table behind its source is restricted, or is not known."""
    version = _version(session)
    tables = {"gold.s": frozenset({"gold.s"}), "gold.f": frozenset({"gold.f"})}
    assert features_of(version, ["gold.s"], tables) == ["tenure_days"]
    assert features_of(version, ["GOLD.F"], tables) == ["revenue"]
    assert features_of(version, ["gold.s", "gold.f"], tables) == ["revenue", "tenure_days"]
    assert features_of(version, [], tables) == []
    over = {**tables, "gold.f": frozenset({"gold.f", "silver.base"})}
    assert features_of(version, ["silver.base"], over) == ["revenue"]
    assert features_of(version, ["silver.other"], over) == []
    unresolved = {"gold.s": frozenset({"gold.s"}), "gold.f": None}
    assert features_of(version, ["silver.other"], unresolved) == ["revenue"]
    assert features_of(version, ["silver.other"], {"gold.s": frozenset({"gold.s"})}) == ["revenue"]
    scored = {**tables, "gold.t": frozenset({"gold.t"})}
    assert features_of(version, ["gold.t"], scored, spines=["gold.t"]) == ["tenure_days"]
    version.training_json = [{"spine": "gold.s"}]
    assert features_of(version, ["gold.x"], tables) == ["revenue", "tenure_days"]


def test_each_table_or_view_resolves_to_the_tables_behind_it(
    catalog: CatalogService, session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A table is its own reach; a reach cut at the cap is not known."""
    assert tables_behind_each(session, "dev", ["gold.s"]) == {"gold.s": frozenset({"gold.s"})}
    monkeypatch.setattr(queue_module, "MAX_TABLES_BEHIND", 1)
    assert tables_behind_each(session, "dev", ["gold.s"]) == {"gold.s": None}


def test_a_versions_training_reads_are_built_from_its_record(
    catalog: CatalogService, session: Session
) -> None:
    """Each training set's point-in-time read; one the builder refuses, or a broken record, none."""
    version = _version(session)
    joins = [FeatureJoin("gold.f", ("customer_id",), "day", ("revenue",))]
    assert training_reads(version) == {"train": point_in_time_sql("gold.s", "as_of", joins)}
    assert feature_sources(version) == ["gold.f", "gold.s"]
    version.training_json = [
        *version.training_json,
        {"parameter": "empty", "spine": "gold.s", "time": "as_of", "tables": []},
    ]
    assert list(training_reads(version)) == ["train"]
    version.training_json = [{"spine": "gold.s"}]
    assert training_reads(version) == {}
    assert feature_sources(version) == []


def test_a_scoring_read_is_pinned_at_the_attempts_own_read(
    catalog: CatalogService, session: Session, principal: PrincipalRef
) -> None:
    """The pins come from the attempt's read of exactly that SQL; a policy on it counts."""
    version = _version(session)
    task = python_task_run(session, principal.id, asset="gold.scores")
    sql = "SELECT * FROM gold.s"
    attempt_read(session, principal.id, task, sql, {"gold.s": 21, "gold.f": 22}, ["gold.f"])
    attempt_read(session, principal.id, task, "SELECT 2", {"gold.s": 9})
    read = ScoringRead(
        parameter="scores",
        model="gold.m",
        version=1,
        pointer="champion",
        sql=sql,
        tables=("gold.s", "gold.f"),
    )
    asset = uuid.uuid4()
    (row,) = mark_scoring_due(
        session, task_run=task, reads=[read], principal_id=principal.id, now=_NOW, asset=asset
    )
    assert (row.subject, row.parameter, row.model_version_id) == (SCORING, "scores", version.id)
    assert row.read == {
        "sql": sql,
        "pins": {"gold.s": 21, "gold.f": 22},
        "principal_id": str(principal.id),
        "columns": ["revenue", "tenure_days"],
        "restricted": ["gold.f"],
        "tables": ["gold.s", "gold.f"],
        "asset": str(asset),
        "model": "gold.m",
        "pointer": "champion",
    }
    unread = dataclasses.replace(read, sql="SELECT 3")
    (row,) = mark_scoring_due(
        session, task_run=task, reads=[unread], principal_id=principal.id, now=_NOW, asset=asset
    )
    assert row.read is not None and (row.read["pins"], row.read["asset"]) == (None, str(asset))


def test_drift_false_profiles_nothing(
    catalog: CatalogService, session: Session, principal: PrincipalRef
) -> None:
    """`scoring_set(drift=False)` queues nothing; nor does a version without a record."""
    _version(session)
    task = python_task_run(session, principal.id, asset="gold.scores")
    off = ScoringRead(
        parameter="scores", model="gold.m", version=1, pointer=None, sql="S", drift=False
    )
    gone = dataclasses.replace(off, version=7, drift=True)
    unknown = dataclasses.replace(off, model="gold.nothing", drift=True)
    assert model_version(session, "dev", "no-namespace", 1) is None
    assert (
        mark_scoring_due(
            session,
            task_run=task,
            reads=[off, gone, unknown],
            principal_id=principal.id,
            now=_NOW,
            asset=uuid.uuid4(),
        )
        == []
    )


def test_a_scoring_run_queues_one_prediction_profile(
    catalog: CatalogService, session: Session, principal: PrincipalRef
) -> None:
    """One marker per run: the table at its write, the run's rows, by version and ``by:``."""
    task = python_task_run(session, principal.id, asset="gold.scores")
    table = session.get(Table, _table_id(session))
    assert table is not None
    config = entry_drift(DriftConfig(columns=("q50",), by=("horizon",)), predictions=True)
    kept = {"version": "model_version", "scored_at": "scored_at", "pointer": "model_pointer"}

    def marker(entry: object, columns: dict[str, str]) -> DriftProfile | None:
        """Queue the run's marker.

        Parameters
        ----------
        entry
            The entry's stored `drift:`.
        columns
            Lakana's columns of the rows.

        Returns
        -------
        DriftProfile or None
            The marker.
        """
        return mark_predictions_due(
            session,
            task_run=task,
            table=table,
            dotted="silver.orders",
            snapshot_id=31,
            entry_drift=entry,
            predictions=columns,
            scored_at=_NOW,
            model="gold.m",
            pointers={2: "challenger", 1: "champion"},
            principal_id=principal.id,
            now=_NOW,
        )

    row = marker(config, kept)
    assert row is not None
    assert (row.subject, row.table_id, row.snapshot_id, row.model_version_id) == (
        PREDICTIONS,
        table.id,
        31,
        None,
    )
    assert row.read == {
        "sql": 'SELECT * FROM "silver"."orders"',
        "pins": {"silver.orders": 31},
        "principal_id": str(principal.id),
        "columns": ["q50"],
        "by": ["horizon"],
        "lakanas": ["model_pointer", "model_version", "scored_at"],
        "version_column": "model_version",
        "scored_at_column": "scored_at",
        "scored_at": _NOW.isoformat(),
        "reference": "first_run",
        "threshold": 0.2,
        "model": "gold.m",
        "pointers": {"1": "champion", "2": "challenger"},
    }
    every = marker(entry_drift(DriftConfig(columns="all"), predictions=True), kept)
    assert every is not None and every.read is not None and every.read["columns"] is None
    assert marker({"columns": 5}, kept) is None
    assert marker(config, {"version": "model_version"}) is None
