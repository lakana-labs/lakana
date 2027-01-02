"""A table's new profile judged against its reference, as ``drift`` health signals (#341)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from health_test_helpers import _environment_id, _table_id, health_catalog
from pyiceberg.table.metadata import TableMetadataV2
from pyiceberg.table.snapshots import Operation, Snapshot
from sqlalchemy import select
from sqlalchemy.orm import Session

from lakana_core.auth import PrincipalRef
from lakana_core.catalog.health_signals import alert_text, value_free_alert
from lakana_core.catalog.health_summary import refresh_health_key
from lakana_core.catalog.service import CatalogService
from lakana_core.drift.profile import QUANTILES, ColumnProfile, Profile
from lakana_core.drift.table_drift import (
    ERROR,
    REFERENCE_GONE,
    failure_rows,
    judge_table_profile,
    keep_reference,
    record_drift,
    reference_for,
    reference_snapshot,
)
from lakana_core.models import DriftProfile, NotificationDelivery, Table, TableHealthSignal
from lakana_core.projects.drift import DriftConfig, entry_drift

_NOW = datetime(2026, 11, 3, 6, 0, tzinfo=UTC)
_AMOUNT = DriftConfig(columns=("amount",))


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


def _amounts(scale: float = 1.0, rows: int = 1_000) -> Profile:
    """Build a profile of ``amount`` with evenly spread values.

    Parameters
    ----------
    scale
        What the values are multiplied by.
    rows
        The rows.

    Returns
    -------
    Profile
        The profile.
    """
    column = ColumnProfile(
        name="amount",
        kind="number",
        rows=rows,
        nulls=0,
        counts_only=False,
        quantiles=tuple(scale * (10.0 + p) for p in range(QUANTILES)),
    )
    return Profile(rows=rows, sampled=None, columns=(column,))


def _profiled(
    session: Session,
    profile: Profile | None,
    *,
    snapshot_id: int,
    sequence: int,
    state: str = "done",
    reference: bool = False,
) -> DriftProfile:
    """Store a profile row of `silver.orders`.

    Parameters
    ----------
    session
        Database session.
    profile
        The profile, or `None` for a due row.
    snapshot_id
        Its snapshot.
    sequence
        Its sequence number.
    state
        Its state.
    reference
        Its reference flag.

    Returns
    -------
    DriftProfile
        The committed row.
    """
    row = DriftProfile(
        id=uuid.uuid4(),
        environment_id=_environment_id(session),
        subject="table",
        table_id=_table_id(session),
        snapshot_id=snapshot_id,
        sequence_number=sequence,
        state=state,
        attempts=1,
        reference=reference,
        profile=None if profile is None else profile.to_json(),
        created_at=_NOW + timedelta(minutes=sequence),
    )
    session.add(row)
    session.commit()
    return row


def _table(session: Session) -> Table:
    """Load `silver.orders`.

    Parameters
    ----------
    session
        Database session.

    Returns
    -------
    Table
        Its row.
    """
    table = session.get(Table, _table_id(session))
    assert table is not None
    return table


def test_the_first_profile_has_no_history(catalog: CatalogService, session: Session) -> None:
    row = _profiled(session, None, snapshot_id=11, sequence=1, state="due")
    rows = judge_table_profile(session, _table(session), row, _amounts(), _AMOUNT, now=_NOW)
    assert [(r.signal, r.column_name, r.state, r.effect) for r in rows] == [
        ("drift", "amount", "no_history", "warn")
    ]
    assert rows[0].snapshot_id == 11 and rows[0].sequence_number == 1
    assert rows[0].observed is not None and rows[0].observed["rows"] == 1_000
    assert rows[0].observed["profile_id"] == str(row.id)
    assert rows[0].band is None


def test_a_shifted_load_fires_drift_with_the_alert(
    catalog: CatalogService, session: Session
) -> None:
    _profiled(session, _amounts(), snapshot_id=11, sequence=1)
    _profiled(session, _amounts(2.0), snapshot_id=99, sequence=9, reference=True)
    row = _profiled(session, None, snapshot_id=12, sequence=2, state="due")
    table = _table(session)
    assert reference_for(session, table, _AMOUNT, row) is not None
    rows = judge_table_profile(session, table, row, _amounts(100.0), _AMOUNT, now=_NOW)
    (fired,) = rows
    assert fired.state == "fired"
    assert fired.band is not None and fired.band["reference_snapshot_id"] == 11
    assert fired.band["reference"] == "previous"
    text = alert_text(
        "silver.orders",
        fired.signal,
        fired.column_name,
        fired.state,
        fired.observed,
        fired.band,
        snapshot_id=fired.snapshot_id,
        observed_at=fired.observed_at,
    )
    assert text == (
        "silver.orders: drift of amount: median 6,000, usually 60; middle 80 % 2,000\N{EN DASH}"
        "10,000, usually 20\N{EN DASH}100 (PSI 8.28, alerts from 0.20; snapshot 12 against "
        "snapshot 11, 03 Nov 06:00 UTC); check the source for changed units, meaning or mix of "
        "amount; if the change is expected, the next load is compared with this one"
    )
    table.drift_config = entry_drift(_AMOUNT)
    record_drift(session, table, rows, now=_NOW)
    session.commit()
    assert session.scalars(select(TableHealthSignal.state)).all() == ["fired"]
    assert table.health_item == "needs_a_look"
    # No job builds the table: nobody is told.
    assert session.scalars(select(NotificationDelivery)).all() == []
    # The word counts drift only while the table has `drift:`.
    table.drift_config = None
    refresh_health_key(session, table.id)
    session.commit()
    session.refresh(table)
    assert table.health_item != "needs_a_look"


def test_without_a_sequence_number_the_previous_is_the_one_queued_before(
    catalog: CatalogService, session: Session
) -> None:
    before = _profiled(session, _amounts(), snapshot_id=11, sequence=1)
    _profiled(session, _amounts(), snapshot_id=13, sequence=3)
    row = _profiled(session, None, snapshot_id=12, sequence=2, state="due")
    row.sequence_number = None
    session.commit()
    assert reference_for(session, _table(session), _AMOUNT, row) is before


def test_a_gone_reference_snapshot_says_so(catalog: CatalogService, session: Session) -> None:
    _profiled(session, _amounts(), snapshot_id=11, sequence=1)
    row = _profiled(session, None, snapshot_id=12, sequence=2, state="due")
    pinned = DriftConfig(columns=("amount",), reference="2026-10-01T00:00:00Z")
    (gone,) = judge_table_profile(session, _table(session), row, _amounts(), pinned, now=_NOW)
    assert gone.state == "no_metrics"
    assert gone.observed is not None and gone.observed["reason"] == REFERENCE_GONE


def test_a_kept_reference_is_the_one_compared_with(
    catalog: CatalogService, session: Session
) -> None:
    old = _profiled(session, _amounts(), snapshot_id=11, sequence=1)
    _profiled(session, _amounts(100.0), snapshot_id=12, sequence=2)
    row = _profiled(session, None, snapshot_id=13, sequence=3, state="due")
    pinned = DriftConfig(columns=("amount",), reference="2026-10-01T00:00:00Z")
    table = _table(session)
    assert keep_reference(session, table, 404) is None
    assert keep_reference(session, table, 11) is old
    session.commit()
    (fired,) = judge_table_profile(session, table, row, _amounts(100.0), pinned, now=_NOW)
    assert fired.state == "fired"
    assert fired.band is not None and fired.band["reference_snapshot_id"] == 11
    assert fired.band["reference"] == "2026-10-01T00:00:00Z"


def test_an_empty_load_records_too_few_rows(catalog: CatalogService, session: Session) -> None:
    _profiled(session, _amounts(), snapshot_id=11, sequence=1)
    row = _profiled(session, None, snapshot_id=12, sequence=2, state="due")
    (few,) = judge_table_profile(session, _table(session), row, _amounts(rows=0), _AMOUNT, now=_NOW)
    assert few.state == "no_metrics"
    assert few.observed is not None and few.observed["reason"] == "too_few_rows"


def test_a_new_column_has_no_history(catalog: CatalogService, session: Session) -> None:
    _profiled(session, _amounts(), snapshot_id=11, sequence=1)
    row = _profiled(session, None, snapshot_id=12, sequence=2, state="due")
    extra = ColumnProfile(name="tax", kind="category", rows=1_000, nulls=10, counts_only=True)
    profile = Profile(rows=1_000, sampled=None, columns=(*_amounts().columns, extra))
    every = DriftConfig(columns="all")
    rows = judge_table_profile(session, _table(session), row, profile, every, now=_NOW)
    assert [(r.column_name, r.state) for r in rows] == [("amount", "ok"), ("tax", "no_history")]
    assert rows[1].observed is not None and rows[1].observed["null_rate"] == pytest.approx(0.01)


def test_a_failed_profile_records_one_row(catalog: CatalogService, session: Session) -> None:
    row = _profiled(session, None, snapshot_id=12, sequence=2, state="failed")
    (failed,) = failure_rows(_table(session), row, now=_NOW)
    assert (failed.column_name, failed.state) == (None, "no_metrics")
    assert failed.observed == {"reason": ERROR, "profile_id": str(row.id)}
    record_drift(session, _table(session), [], now=_NOW)
    assert session.scalars(select(TableHealthSignal)).all() == []


def _metadata(log: list[tuple[int, int, int | None, str]]) -> TableMetadataV2:
    """Build table metadata with a snapshot log.

    Parameters
    ----------
    log
        Per snapshot: its id, its time in ms, its parent and its operation.

    Returns
    -------
    TableMetadataV2
        The metadata.
    """
    snapshots = [
        {
            "snapshot-id": sid,
            "parent-snapshot-id": parent,
            "sequence-number": index + 1,
            "timestamp-ms": at,
            "manifest-list": f"s3://b/t/metadata/{sid}.avro",
            "summary": {"operation": operation, "added-data-files": "1"},
        }
        for index, (sid, at, parent, operation) in enumerate(log)
    ]
    return TableMetadataV2.model_validate(
        {
            "format-version": 2,
            "table-uuid": str(uuid.uuid4()),
            "location": "s3://b/t",
            "last-sequence-number": len(log),
            "last-updated-ms": log[-1][1],
            "last-column-id": 1,
            "schemas": [{"type": "struct", "schema-id": 0, "fields": []}],
            "current-schema-id": 0,
            "partition-specs": [{"spec-id": 0, "fields": []}],
            "default-spec-id": 0,
            "last-partition-id": 999,
            "sort-orders": [{"order-id": 0, "fields": []}],
            "default-sort-order-id": 0,
            "current-snapshot-id": log[-1][0],
            "snapshots": snapshots,
            "snapshot-log": [{"snapshot-id": sid, "timestamp-ms": at} for sid, at, _, _ in log],
        }
    )


def test_a_reference_time_names_the_snapshot_current_then() -> None:
    def rewrites(snapshot: Snapshot, parent: Snapshot | None) -> bool:
        """Take the operation's word, and note that the parent is the snapshot below.

        Parameters
        ----------
        snapshot
            The snapshot.
        parent
            The one before it.

        Returns
        -------
        bool
            Whether it is a `replace`.
        """
        assert parent is None or parent.snapshot_id == snapshot.parent_snapshot_id
        return snapshot.summary is not None and snapshot.summary.operation == Operation.REPLACE

    day = 86_400_000
    metadata = _metadata(
        [(1, day, None, "append"), (2, 2 * day, 1, "replace"), (3, 3 * day, 2, "append")]
    )
    at = datetime.fromtimestamp(0, UTC)
    found = reference_snapshot(metadata, at + timedelta(days=2, hours=1), rewrites)
    # The compaction adds no rows: its parent is the reference.
    assert found is not None and found.snapshot_id == 1
    found = reference_snapshot(metadata, at + timedelta(days=3), rewrites)
    assert found is not None and found.snapshot_id == 3
    assert reference_snapshot(metadata, at, rewrites) is None
    gone = _metadata([(1, day, None, "append"), (2, 2 * day, 7, "replace")])
    assert reference_snapshot(gone, at + timedelta(days=2), rewrites) is None


_DOCS = Path(__file__).resolve().parents[3] / "docs" / "site"


def test_the_docs_quote_the_alerts_as_they_are_written() -> None:
    observed = {
        "measure": "psi",
        "psi": 4.02,
        "null_rate": 0.0,
        "rows": 1_000,
        "nulls": 0,
        "kind": "number",
        "low": 30.0,
        "median": 42.1,
        "high": 80.0,
    }
    band = {
        "threshold": 0.2,
        "null_rate": 0.0,
        "null_rate_shift": 0.1,
        "kind": "number",
        "low": 12.0,
        "median": 18.5,
        "high": 40.0,
        "reference": "previous",
        "reference_snapshot_id": 4690,
    }
    at = datetime(2026, 11, 3, 6, 0, tzinfo=UTC)
    alert = alert_text(
        "gold.orders", "drift", "amount", "fired", observed, band, snapshot_id=4711, observed_at=at
    )
    quiet = value_free_alert(
        "gold.orders", "drift", "amount", snapshot_id=4711, observed_at=at, environment="prod"
    )
    reference = (_DOCS / "reference" / "table-health.md").read_text(encoding="utf-8")
    how_to = (_DOCS / "how-to" / "notice-a-broken-pipeline.md").read_text(encoding="utf-8")
    assert alert is not None
    assert f"> {alert}\n" in reference and f"> {alert}\n" in how_to
    assert f"> {quiet}\n" in reference
