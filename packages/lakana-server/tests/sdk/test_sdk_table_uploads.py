"""A table write sent in parts through the SDK (`client.tables.begin_upload`)."""

from __future__ import annotations

import pyarrow as pa
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

import lakana
from lakana_core.models import AuditEvent, AuditEventType, TableUpload
from tests.api.platform.test_lockdown_api import _REASON, _protected
from tests.api.platform.test_tables_uploads import _SCHEMA, _ids, _setup, _snapshot


def test_the_sdk_writes_a_table_in_parts(lakana_client: lakana.Client, client: TestClient) -> None:
    _setup(client)
    with lakana_client.tables.begin_upload("dev", "gold.t", write="append") as upload:
        upload.part_max_bytes = 4096
        upload.add(_ids(100, 2000))
        upload.add(pa.record_batch([pa.array([7], pa.int64())], schema=_SCHEMA))
        result = upload.commit()
    assert result.rows == 2001
    assert _snapshot(client) == result.snapshot_id
    with Session(client.app.state.engine) as session:
        parts = session.scalars(select(TableUpload.parts)).one()
    assert parts > 2


def test_leaving_the_block_with_an_error_withdraws_the_upload(
    lakana_client: lakana.Client, client: TestClient
) -> None:
    _setup(client)
    before = _snapshot(client)
    with pytest.raises(RuntimeError), lakana_client.tables.begin_upload("dev", "gold.t") as upload:
        upload.add(_ids(5, 3))
        raise RuntimeError("the model failed")
    with Session(client.app.state.engine) as session:
        assert session.scalars(select(TableUpload)).all() == []
    assert _snapshot(client) == before


def test_break_glass_is_recorded_once_with_the_commit(
    lakana_client: lakana.Client, client: TestClient
) -> None:
    _protected(client)
    with pytest.raises(lakana.PermissionDenied, match="is protected"):
        lakana_client.tables.begin_upload("prod", "bronze.events")
    upload = lakana_client.tables.begin_upload("prod", "bronze.events", break_glass_reason=_REASON)
    upload.add(_ids(1, 1))
    upload.commit()
    with Session(client.app.state.engine) as session:
        events = session.scalars(
            select(AuditEvent).where(AuditEvent.event_type == AuditEventType.BREAK_GLASS_WRITE)
        ).all()
    assert [e.detail["reason"] for e in events] == [_REASON]


def test_a_part_with_other_columns_names_the_column(
    lakana_client: lakana.Client, client: TestClient
) -> None:
    _setup(client)
    upload = lakana_client.tables.begin_upload("dev", "gold.t")
    upload.add(_ids(0, 1))
    with pytest.raises(lakana.ValidationError, match="id is string here, int64 in part 0"):
        upload.add(pa.table({"id": ["a"]}))


def test_the_sdk_waits_for_the_type_the_server_gives_a_running_commit() -> None:
    """The SDK polls on the error type of a running commit; the two names must stay equal."""
    from lakana.resources import tables as sdk_tables
    from lakana_core.catalog.table_uploads import UploadCommitRunning, UploadOutcomeUnknown

    assert UploadCommitRunning.__name__ == sdk_tables._COMMIT_RUNNING
    assert UploadOutcomeUnknown.__name__ != sdk_tables._COMMIT_RUNNING
