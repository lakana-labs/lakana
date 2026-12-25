"""A table write sent in parts over REST and the SDK (`.../tables/{name}/uploads`)."""

from __future__ import annotations

import io
from pathlib import Path

import pyarrow as pa
import pyarrow.ipc
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from lakana_core.catalog.table_uploads import UPLOAD_NOT_FOUND, UPLOAD_WRITE_MODE
from lakana_core.models import LineageEdge
from lakana_server.app import create_app
from lakana_server.settings import AppendConfig, Settings
from tests.conftest import AUTH_HEADER
from tests.server_test_helpers import create_environment, create_namespace, upload_artifact

_ARROW = {**AUTH_HEADER, "Content-Type": "application/vnd.apache.arrow.stream"}
_TABLES = "/api/v1/environments/dev/namespaces/gold/tables"
_SCHEMA = pa.schema([pa.field("id", pa.int64(), nullable=False)])


def _ids(start: int, count: int) -> pa.Table:
    """Build a non-nullable `id` column of consecutive ids.

    Parameters
    ----------
    start
        The first id.
    count
        How many.

    Returns
    -------
    pa.Table
        The rows.
    """
    return pa.table({"id": pa.array(range(start, start + count), pa.int64())}, schema=_SCHEMA)


def _ipc(table: pa.Table) -> bytes:
    """Serialize rows as an Arrow IPC stream.

    Parameters
    ----------
    table
        The rows.

    Returns
    -------
    bytes
        The stream.
    """
    sink = io.BytesIO()
    with pyarrow.ipc.new_stream(sink, table.schema) as writer:
        writer.write_table(table)
    return sink.getvalue()


def _setup(client: TestClient) -> None:
    """Create `dev` with `gold.t` holding one row.

    Parameters
    ----------
    client
        The test client.
    """
    create_environment(client)
    created = client.post(
        _TABLES,
        headers=AUTH_HEADER,
        json={"name": "t", "schema": [{"name": "id", "type": "long", "nullable": False}]},
    )
    assert created.status_code == 201, created.text
    appended = client.post(f"{_TABLES}/t/data", headers=_ARROW, content=_ipc(_ids(0, 1)))
    assert appended.status_code == 200, appended.text


def _snapshot(client: TestClient) -> str | None:
    """Read `gold.t`'s current snapshot id.

    Parameters
    ----------
    client
        The test client.

    Returns
    -------
    str or None
        The snapshot.
    """
    response = client.get(f"{_TABLES}/t", headers=AUTH_HEADER)
    assert response.status_code == 200, response.text
    return response.json()["snapshot_id"]


def test_an_upload_round_trips_over_http(client: TestClient) -> None:
    _setup(client)
    before = _snapshot(client)
    begun = client.post(f"{_TABLES}/t/uploads", headers=AUTH_HEADER, json={})
    assert begun.status_code == 201, begun.text
    body = begun.json()
    assert body["part_max_bytes"] == client.app.state.settings.append.max_bytes
    upload = body["upload_id"]
    for n in range(3):
        part = client.put(
            f"{_TABLES}/t/uploads/{upload}/parts/{n}",
            headers=_ARROW,
            content=_ipc(_ids(n * 10, 10)),
        )
        assert part.status_code == 200, part.text
        assert part.json() == {"parts": n + 1, "rows": (n + 1) * 10}
    assert _snapshot(client) == before
    committed = client.post(f"{_TABLES}/t/uploads/{upload}/commit", headers=AUTH_HEADER)
    assert committed.status_code == 201, committed.text
    assert committed.json()["rows"] == 30
    assert _snapshot(client) == committed.json()["snapshot_id"] != before
    again = client.post(f"{_TABLES}/t/uploads/{upload}/commit", headers=AUTH_HEADER)
    assert again.json() == committed.json()


def test_a_merge_cannot_be_sent_in_parts(client: TestClient) -> None:
    _setup(client)
    refused = client.post(f"{_TABLES}/t/uploads", headers=AUTH_HEADER, json={"write": "merge"})
    assert refused.status_code == 422
    assert refused.json()["detail"] == UPLOAD_WRITE_MODE.format(write="merge")


def test_a_part_out_of_order_and_an_unknown_upload_are_refused_before_the_body(
    client: TestClient,
) -> None:
    _setup(client)
    upload = client.post(f"{_TABLES}/t/uploads", headers=AUTH_HEADER, json={}).json()["upload_id"]
    late = client.put(f"{_TABLES}/t/uploads/{upload}/parts/2", headers=_ARROW, content=b"x")
    assert late.status_code == 409
    other = "00000000-0000-0000-0000-000000000001"
    unknown = client.put(f"{_TABLES}/t/uploads/{other}/parts/0", headers=_ARROW, content=b"x")
    assert unknown.status_code == 404
    assert unknown.json()["detail"] == UPLOAD_NOT_FOUND.format(upload_id=other)
    elsewhere = client.put(
        f"/api/v1/environments/dev/namespaces/gold/tables/u/uploads/{upload}/parts/0",
        headers=_ARROW,
        content=_ipc(_ids(0, 1)),
    )
    assert elsewhere.status_code == 404


def test_a_part_carrying_a_record_of_files_read_is_refused(client: TestClient) -> None:
    _setup(client)
    upload = client.post(f"{_TABLES}/t/uploads", headers=AUTH_HEADER, json={}).json()["upload_id"]
    rows = _ids(0, 1).replace_schema_metadata({b"lakana.files-read": b"[]"})
    refused = client.put(
        f"{_TABLES}/t/uploads/{upload}/parts/0", headers=_ARROW, content=_ipc(rows)
    )
    assert refused.status_code == 422


def test_an_aborted_upload_writes_nothing(client: TestClient) -> None:
    _setup(client)
    before = _snapshot(client)
    upload = client.post(f"{_TABLES}/t/uploads", headers=AUTH_HEADER, json={}).json()["upload_id"]
    client.put(f"{_TABLES}/t/uploads/{upload}/parts/0", headers=_ARROW, content=_ipc(_ids(5, 1)))
    aborted = client.delete(f"{_TABLES}/t/uploads/{upload}", headers=AUTH_HEADER)
    assert aborted.status_code == 204
    gone = client.post(f"{_TABLES}/t/uploads/{upload}/commit", headers=AUTH_HEADER)
    assert gone.status_code == 404
    assert _snapshot(client) == before


def test_a_part_over_the_body_limit_is_413(settings: Settings) -> None:
    capped = settings.model_copy(update={"append": AppendConfig(max_bytes=1024)})
    with TestClient(create_app(capped)) as client:
        _setup(client)
        upload = client.post(f"{_TABLES}/t/uploads", headers=AUTH_HEADER, json={}).json()
        assert upload["part_max_bytes"] == 1024
        large = client.put(
            f"{_TABLES}/t/uploads/{upload['upload_id']}/parts/0",
            headers=_ARROW,
            content=_ipc(_ids(0, 2000)),
        )
        assert large.status_code == 413


def test_the_part_files_live_under_the_environments_uploads(
    client: TestClient, tmp_path: Path
) -> None:
    _setup(client)
    upload = client.post(f"{_TABLES}/t/uploads", headers=AUTH_HEADER, json={}).json()["upload_id"]
    client.put(f"{_TABLES}/t/uploads/{upload}/parts/0", headers=_ARROW, content=_ipc(_ids(5, 1)))
    stored = list(tmp_path.rglob("part-000000.arrow"))
    assert [p.parent.name for p in stored] == [upload]


_RESERVED = (
    "Table name `t__v2` ends in two underscores and a word, which Lakana keeps for its own "
    "tables (such as a model's `__params`); choose another name, for example `t_v2`."
)


def test_an_upload_to_a_new_reserved_name_is_refused(client: TestClient) -> None:
    """The commit would create the table: refused with the rule of #963, nothing created."""
    _setup(client)
    begun = client.post(
        f"{_TABLES}/t__v2/uploads", headers=AUTH_HEADER, json={"expected_snapshot_id": "none"}
    )
    assert begun.status_code == 201, begun.text
    upload = begun.json()["upload_id"]
    part = client.put(
        f"{_TABLES}/t__v2/uploads/{upload}/parts/0", headers=_ARROW, content=_ipc(_ids(0, 1))
    )
    assert part.status_code == 200, part.text

    committed = client.post(f"{_TABLES}/t__v2/uploads/{upload}/commit", headers=AUTH_HEADER)

    assert committed.status_code == 422, committed.text
    assert committed.json()["detail"] == _RESERVED
    assert client.get(f"{_TABLES}/t__v2", headers=AUTH_HEADER).status_code == 404


def test_the_refusal_has_code_name_reserved(client: TestClient) -> None:
    """A create, a write that creates and an undrop under a new name answer the same body."""
    _setup(client)
    created = client.post(
        _TABLES,
        headers=AUTH_HEADER,
        json={"name": "t__v2", "schema": [{"name": "id", "type": "long", "nullable": False}]},
    )
    written = client.put(
        f"{_TABLES}/t__v2/data?expected_snapshot_id=none", headers=_ARROW, content=_ipc(_ids(0, 1))
    )
    assert client.delete(f"{_TABLES}/t", headers=AUTH_HEADER).status_code == 204
    undropped = client.post(f"{_TABLES}/t/undrop", headers=AUTH_HEADER, json={"new_name": "t__v2"})

    for response in (created, written, undropped):
        assert response.status_code == 422, response.text
        assert response.json()["code"] == "name_reserved"
        assert response.json()["detail"] == _RESERVED


def _two_model_versions(client: TestClient) -> None:
    """Store versions 1 and 2 of `models.churn`.

    Parameters
    ----------
    client
        The test client.
    """
    create_namespace(client, "dev", "models")
    for content in (b"one", b"two"):
        upload_artifact(client, "dev", "models.churn", {"m.bin": content}, is_directory=False)


def _model_edges(client: TestClient) -> list[int]:
    """Read the snapshots the lineage records of `models.churn` into `gold.t`.

    Parameters
    ----------
    client
        The test client.

    Returns
    -------
    list
        The source snapshot of each edge, sorted.
    """
    with Session(client.app.state.engine) as session:
        edges = session.execute(
            select(LineageEdge).where(LineageEdge.source_name == "models.churn")
        ).scalars()
        return sorted(edge.source_snapshot_id or 0 for edge in edges)


def test_lineage_names_two_versions_of_one_source(client: TestClient) -> None:
    """A table scored with a champion and a shadowed challenger names both versions."""
    _setup(client)
    _two_model_versions(client)
    begun = client.post(
        f"{_TABLES}/t/uploads",
        headers=AUTH_HEADER,
        json={"sources": ["models.churn"], "source_versions": {"models.churn": [2, 1]}},
    )
    assert begun.status_code == 201, begun.text
    upload = begun.json()["upload_id"]
    part = client.put(
        f"{_TABLES}/t/uploads/{upload}/parts/0", headers=_ARROW, content=_ipc(_ids(5, 1))
    )
    assert part.status_code == 200, part.text
    committed = client.post(f"{_TABLES}/t/uploads/{upload}/commit", headers=AUTH_HEADER)
    assert committed.status_code == 201, committed.text
    assert _model_edges(client) == [1, 2]


def test_an_arrow_write_names_two_versions_of_one_source(client: TestClient) -> None:
    _setup(client)
    _two_model_versions(client)
    written = client.post(
        f"{_TABLES}/t/data",
        headers=_ARROW,
        params={"source": ["models.churn"], "source_version": ["1:models.churn", "2:models.churn"]},
        content=_ipc(_ids(5, 1)),
    )
    assert written.status_code == 200, written.text
    assert _model_edges(client) == [1, 2]


def test_an_upload_refuses_an_empty_list_of_versions(client: TestClient) -> None:
    _setup(client)
    refused = client.post(
        f"{_TABLES}/t/uploads",
        headers=AUTH_HEADER,
        json={"sources": ["models.churn"], "source_versions": {"models.churn": []}},
    )
    assert refused.status_code == 422
