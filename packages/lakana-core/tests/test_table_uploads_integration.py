"""A commit of a table upload that lands while somebody is about to give it up, on Postgres."""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import pyarrow as pa
import pytest
from scripts.test_support.postgres import shared_postgres
from sqlalchemy import Engine, select, text, update
from sqlalchemy.orm import Session

from lakana_core.auth import AllowAllAuthorization
from lakana_core.bootstrap import ensure_bootstrap_principal
from lakana_core.catalog import table_uploads
from lakana_core.catalog.service import CatalogService
from lakana_core.catalog.table_uploads import TableUploadService, UploadCommitRunning
from lakana_core.config import DatabaseConfig, StorageConfig
from lakana_core.db import create_engine, db_now
from lakana_core.identifiers import TableRef
from lakana_core.models import TableUpload, WriteMode
from lakana_core.storage.resolver import StorageResolver

pytestmark = pytest.mark.integration

_ROWS = pa.table({"id": pa.array([5], pa.int64())})


def _service(session: Session) -> TableUploadService:
    """Build the upload service of one request.

    Parameters
    ----------
    session
        The request's session.

    Returns
    -------
    TableUploadService
        The service, allowing everything.
    """
    catalog = CatalogService(session, StorageResolver(session), AllowAllAuthorization())
    storage = StorageResolver(session)
    return TableUploadService(
        session, catalog, storage, AllowAllAuthorization(), ttl_seconds=3600, max_rows=100
    )


def _wait_for_a_lock(engine: Engine) -> None:
    """Wait until some transaction of this database waits for another.

    Parameters
    ----------
    engine
        The database.

    Raises
    ------
    AssertionError
        If none does within 20 s.
    """
    waiting = text(
        "SELECT count(*) FROM pg_stat_activity"
        " WHERE datname = current_database() AND wait_event_type = 'Lock'"
    )
    end = time.monotonic() + 20
    while time.monotonic() < end:
        with engine.connect() as connection:
            if connection.scalar(waiting):
                return
        time.sleep(0.01)
    raise AssertionError("nobody waited for the commit")


def test_a_commit_in_its_last_step_is_not_marked_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The request that gives the commit up waits for the row, and then finds that it landed."""
    with shared_postgres(schema="orm") as pg:
        engine = create_engine(DatabaseConfig(url=pg.get_connection_url()))
        now = datetime.now(UTC)
        with Session(engine) as session:
            p = ensure_bootstrap_principal(session, "admin")
            service = _service(session)
            catalog = service._catalog
            storage = StorageConfig(scheme="file", root=f"file://{tmp_path}", options={})
            catalog.create_environment(p, name="dev", storage=storage)
            table = TableRef.from_dotted("dev", "gold.t")
            catalog.write_batches(p, table, mode=WriteMode.CREATE, schema=_ROWS.schema, batches=[])
            upload_id = service.begin(
                p,
                "dev",
                "gold.t",
                write="append",
                expected_snapshot_id=None,
                evolve_schema=False,
                sources=(),
                source_versions=None,
                now=now,
            ).id
            service.add_part(p, "dev", "gold.t", upload_id, 0, _ROWS, now=now)

            answers: list[Exception] = []

            def give_up() -> None:
                with Session(engine) as other:
                    try:
                        _service(other).commit(p, "dev", "gold.t", upload_id, now=now)
                    except Exception as exc:
                        answers.append(exc)

            asking = threading.Thread(target=give_up)
            real = table_uploads._SignOfLife.hold

            def hold(sign: table_uploads._SignOfLife) -> None:
                with Session(engine) as other:  # a doubt that nobody answered for long
                    long_ago = db_now(other) - 2 * table_uploads.COMMIT_PATIENCE
                    other.execute(update(TableUpload).values(commit_doubted_at=long_ago))
                    other.commit()
                real(sign)
                asking.start()
                _wait_for_a_lock(engine)

            monkeypatch.setattr(table_uploads._SignOfLife, "hold", hold)
            assert service.commit(p, "dev", "gold.t", upload_id, now=now).rows == 1
            asking.join(20)
            assert [type(answer) for answer in answers] == [UploadCommitRunning]
            assert session.scalar(select(TableUpload.commit_unknown)) is False
        engine.dispose()
