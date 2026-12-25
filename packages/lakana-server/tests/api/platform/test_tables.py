"""Tests for the tables platform API — list, read and drop.

`create_table`/`append_table_data` have their own test module,
`test_tables_append.py`; this one keeps the Iceberg-router-created-table
path — `_create_env_and_namespace` plus a raw `POST /v1/.../tables` call —
for `get_table`'s success path and the other list/drop tests below, which
predate the platform API's own JSON-schema create route and don't need it.
`_to_out` is unit-tested directly below, the same way `test_deps.py` tests
`lakana_server.deps` functions independently of any route — a stand-in that
carries only the attributes `_to_out` actually reads, not a real
`CatalogService.load_table` result.
"""

import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import cast

from fastapi.testclient import TestClient
from pyiceberg.schema import Schema
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session

from lakana_core.catalog.glossary import write_glossary
from lakana_core.catalog.model_metadata import write_model_entry
from lakana_core.catalog.service import LoadedTable
from lakana_core.identifiers import NamespacePath, TableRef
from lakana_core.models import (
    Environment,
    Namespace,
    Repository,
    RepositoryKind,
    Table,
    TableType,
)
from lakana_server.api.platform.schemas import TableOut
from lakana_server.api.platform.tables import _to_out
from lakana_server.settings import Settings
from tests.api.platform.test_tables_health import _table
from tests.conftest import AUTH_HEADER
from tests.server_test_helpers import (
    create_environment,
    create_table,
    deploy_file,
    scanned_descriptions,
)


def _create_env_and_namespace(
    client: TestClient,
    storage_root: str,
    env: str = "dev",
    path: str = "gold",
) -> None:
    """Create an environment and a namespace inside it.

    Parameters
    ----------
    client
        The test client.
    env
        Environment name.
    path
        Dot-joined namespace path.
    storage_root
        The environment's storage root URI.
    """
    client.post(
        "/api/v1/environments",
        headers=AUTH_HEADER,
        json={
            "name": env,
            "storage": {"scheme": "file", "root": storage_root, "options": {}},
        },
    )
    client.post(f"/api/v1/environments/{env}/namespaces", headers=AUTH_HEADER, json={"path": path})


def test_list_tables_is_empty_for_a_fresh_namespace(client: TestClient, storage_root: str) -> None:
    """Listing a namespace with no tables returns an empty list, not a 404."""
    _create_env_and_namespace(client, storage_root)
    response = client.get("/api/v1/environments/dev/namespaces/gold/tables", headers=AUTH_HEADER)
    assert response.status_code == 200
    assert response.json()["items"] == []


def test_get_unknown_table_is_404(client: TestClient, storage_root: str) -> None:
    """A missing table is a 404, not a 500 or an empty 200."""
    _create_env_and_namespace(client, storage_root)
    response = client.get(
        "/api/v1/environments/dev/namespaces/gold/tables/nope", headers=AUTH_HEADER
    )
    assert response.status_code == 404


def test_a_table_created_through_the_iceberg_router_is_visible_on_the_platform_api(
    client: TestClient, storage_root: str
) -> None:
    """Proves the two create paths land in the same catalog.

    A table created through the Iceberg router (the only way to create one
    before the platform API had its own table writes, and still the only way to commit new
    *metadata updates* to
    an existing table) is visible through the platform API's own list/get
    routes — the same catalog rows back both surfaces, whichever route
    created the row.
    """
    client.post(
        "/api/v1/environments",
        headers=AUTH_HEADER,
        json={
            "name": "dev",
            "storage": {"scheme": "file", "root": storage_root, "options": {}},
        },
    )
    client.post(
        "/v1/dev/namespaces", headers=AUTH_HEADER, json={"namespace": ["gold"], "properties": {}}
    )
    client.post(
        "/v1/dev/namespaces/gold/tables",
        headers=AUTH_HEADER,
        json={
            "name": "sales",
            "schema": {
                "type": "struct",
                "schema-id": 0,
                "fields": [{"id": 1, "name": "id", "type": "long", "required": True}],
            },
            "properties": {},
        },
    )

    listed = client.get("/api/v1/environments/dev/namespaces/gold/tables", headers=AUTH_HEADER)
    assert listed.status_code == 200
    assert [t["name"] for t in listed.json()["items"]] == ["sales"]

    fetched = client.get(
        "/api/v1/environments/dev/namespaces/gold/tables/sales", headers=AUTH_HEADER
    )
    assert fetched.status_code == 200
    assert fetched.json()["name"] == "sales"


def test_to_out_builds_the_response_body_from_a_loaded_table() -> None:
    """`_to_out` reads `ref.name`, `uuid`, `metadata_location` and the schema off its argument."""
    ref = TableRef(environment="dev", namespace=NamespacePath.from_parts(["gold"]), name="sales")
    table_uuid = uuid.uuid4()
    loaded = cast(
        LoadedTable,
        SimpleNamespace(
            ref=ref,
            uuid=table_uuid,
            metadata_location="file:///tmp/x.json",
            metadata=SimpleNamespace(schema=lambda: Schema(), current_snapshot_id=42),
            text_language=None,
        ),
    )
    assert _to_out("gold", loaded, language="en", main_language="en") == TableOut(
        name="sales",
        namespace="gold",
        uuid=str(table_uuid),
        metadata_location="file:///tmp/x.json",
        columns=[],
        snapshot_id="42",
    )


def test_get_table_reports_its_schema(client: TestClient) -> None:
    """`TableOut` carries the table's columns in the JSON column form."""
    create_environment(client)
    created = client.post(
        "/api/v1/environments/dev/namespaces/bronze/tables",
        headers=AUTH_HEADER,
        json={
            "name": "sales",
            "schema": [
                {"name": "id", "type": "long", "nullable": False},
                {"name": "amount", "type": "decimal(10,2)", "nullable": True},
            ],
        },
    )
    assert created.status_code == 201, created.text

    response = client.get(
        "/api/v1/environments/dev/namespaces/bronze/tables/sales", headers=AUTH_HEADER
    )

    assert response.status_code == 200, response.text
    assert [
        {k: v for k, v in column.items() if k in ("name", "type", "nullable")}
        for column in response.json()["schema"]
    ] == [
        {"name": "id", "type": "long", "nullable": False},
        {"name": "amount", "type": "decimal(10,2)", "nullable": True},
    ]
    assert created.json()["schema"] == response.json()["schema"]


def test_get_table_carries_owner_created_last_read_and_health(client: TestClient) -> None:
    _table(client)
    body = client.get(
        "/api/v1/environments/dev/namespaces/gold/tables/t", headers=AUTH_HEADER
    ).json()
    assert body["owner"]["name"] == "admin"  # the bootstrap administrator created it
    assert body["created_at"] is not None and body["readers_7d"] == 0
    assert body["last_read_at"] is None
    assert body["health_summary"] == {
        "state": "not_judged",
        "item": "not_judged",
        "text": "Not judged",
        "others": 0,
    }
    assert body["size_bytes"] is None  # no snapshot yet


def test_drop_table_removes_it(client: TestClient, storage_root: str) -> None:
    """The contract's `DELETE .../tables/{name}` row, exercised end-to-end.

    Creation still has to go through the Iceberg router — that is the one
    write path for table *content*. Deletion is a catalog-lifecycle act, the
    same kind the platform API already exposes for environments and
    namespaces, so it lives here too.
    """
    _create_env_and_namespace(client, storage_root)
    client.post(
        "/v1/dev/namespaces/gold/tables",
        headers=AUTH_HEADER,
        json={
            "name": "sales",
            "schema": {
                "type": "struct",
                "schema-id": 0,
                "fields": [{"id": 1, "name": "id", "type": "long", "required": True}],
            },
            "properties": {},
        },
    )

    dropped = client.delete(
        "/api/v1/environments/dev/namespaces/gold/tables/sales", headers=AUTH_HEADER
    )
    assert dropped.status_code == 204, dropped.text

    assert (
        client.get(
            "/api/v1/environments/dev/namespaces/gold/tables/sales", headers=AUTH_HEADER
        ).status_code
        == 404
    )
    # The Iceberg router reads the same catalog rows, so a table dropped on
    # one surface must be gone on the other — the two are one catalog, not
    # two views that can drift.
    assert (
        client.get("/v1/dev/namespaces/gold/tables/sales", headers=AUTH_HEADER).status_code == 404
    )


def test_drop_unknown_table_is_404(client: TestClient, storage_root: str) -> None:
    """Dropping a table that never existed is a 404, not a silent 204."""
    _create_env_and_namespace(client, storage_root)
    response = client.delete(
        "/api/v1/environments/dev/namespaces/gold/tables/nope", headers=AUTH_HEADER
    )
    assert response.status_code == 404


def test_register_external_table_infers_and_returns_the_schema(
    client: TestClient, tmp_path: Path
) -> None:
    """Registering a raw-zone table returns its inferred schema."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    _create_env_and_namespace(client, path="raw", storage_root=f"file://{tmp_path}")
    (tmp_path / "raw" / "events").mkdir(parents=True)
    pq.write_table(pa.table({"id": [1]}), tmp_path / "raw" / "events" / "a.parquet")

    response = client.post(
        "/api/v1/environments/dev/namespaces/raw/tables/external",
        json={"name": "events", "location_pattern": "raw/events/*.parquet", "format": "parquet"},
        headers=AUTH_HEADER,
    )

    assert response.status_code == 201, response.text
    assert response.json() == {
        "name": "events",
        "namespace": "raw",
        "location_pattern": "raw/events/*.parquet",
        "format": "parquet",
        "schema": {"id": "int64"},
    }


def test_register_external_table_with_no_matching_files_is_404(
    client: TestClient, tmp_path: Path
) -> None:
    """No file matching the pattern is a 404, not a 500."""
    _create_env_and_namespace(client, path="raw", storage_root=f"file://{tmp_path}")
    (tmp_path / "raw" / "events").mkdir(parents=True)

    response = client.post(
        "/api/v1/environments/dev/namespaces/raw/tables/external",
        json={"name": "events", "location_pattern": "raw/events/*.parquet", "format": "parquet"},
        headers=AUTH_HEADER,
    )

    assert response.status_code == 404


def test_register_external_table_with_a_path_traversal_pattern_is_422(
    client: TestClient, tmp_path: Path
) -> None:
    """A location pattern escaping the environment's storage root is a 422."""
    _create_env_and_namespace(client, path="raw", storage_root=f"file://{tmp_path}")

    response = client.post(
        "/api/v1/environments/dev/namespaces/raw/tables/external",
        json={"name": "evil", "location_pattern": "../../etc/*.parquet", "format": "parquet"},
        headers=AUTH_HEADER,
    )

    assert response.status_code == 422


def test_external_table_outside_raw_is_refused(client: TestClient, tmp_path: Path) -> None:
    """A pattern not shaped `raw/<dir…>/<glob>` is refused, even inside the storage root."""
    _create_env_and_namespace(client, path="gold", storage_root=f"file://{tmp_path}")

    response = client.post(
        "/api/v1/environments/dev/namespaces/gold/tables/external",
        json={
            "name": "customers",
            "location_pattern": "managed/gold/customers/*.parquet",
            "format": "parquet",
        },
        headers=AUTH_HEADER,
    )

    assert response.status_code == 422


def test_disjoint_claims_are_both_allowed(client: TestClient, tmp_path: Path) -> None:
    """Two external tables over non-overlapping `raw/` directories both register cleanly."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    _create_env_and_namespace(client, path="raw", storage_root=f"file://{tmp_path}")
    (tmp_path / "raw" / "customers").mkdir(parents=True)
    pq.write_table(pa.table({"id": [1]}), tmp_path / "raw" / "customers" / "a.parquet")
    (tmp_path / "raw" / "orders").mkdir(parents=True)
    pq.write_table(pa.table({"id": [1]}), tmp_path / "raw" / "orders" / "a.parquet")

    first = client.post(
        "/api/v1/environments/dev/namespaces/raw/tables/external",
        json={
            "name": "customers",
            "location_pattern": "raw/customers/*.parquet",
            "format": "parquet",
        },
        headers=AUTH_HEADER,
    )
    assert first.status_code == 201, first.text

    second = client.post(
        "/api/v1/environments/dev/namespaces/raw/tables/external",
        json={"name": "orders", "location_pattern": "raw/orders/*.parquet", "format": "parquet"},
        headers=AUTH_HEADER,
    )
    assert second.status_code == 201, second.text


def test_103_exploit_a_second_claim_over_another_tables_raw_directory_is_refused(
    client: TestClient, tmp_path: Path
) -> None:
    """The original exploit: a low-privileged principal cannot claim another table's files.

    `raw.customers` claims `raw/customers`, with an `ssn` column a
    lower-privileged principal (mallory, granted only `DATA_SCIENTIST` on
    an unrelated `sandbox` namespace) must never read. Before this fix,
    mallory could register her own external table, `sandbox.loot`, over
    the exact same `raw/customers/*.parquet` pattern (or a sub-claim
    beneath it, or any other zone under the storage root) and read the
    file under her own table's grants — a table she was never granted
    `READ_TABLE` on. `parse_external_location`'s `raw/<dir>/<glob>` shape
    plus `check_claim_free`'s overlap check close this off at create time.
    """
    import pyarrow as pa
    import pyarrow.parquet as pq

    _create_env_and_namespace(client, path="raw", storage_root=f"file://{tmp_path}")
    (tmp_path / "raw" / "customers" / "eu").mkdir(parents=True)
    pq.write_table(
        pa.table({"id": [1], "ssn": ["123-45-6789"]}), tmp_path / "raw" / "customers" / "a.parquet"
    )
    # A real file also sits under the `eu` sub-claim below, so the
    # sub-claim attempt further down is refused by the overlap check
    # itself (`check_claim_free`), not incidentally by "no file matches" —
    # a sub-claim must be refused precisely because it overlaps, whether
    # or not it happens to have its own files.
    pq.write_table(
        pa.table({"id": [1], "ssn": ["987-65-4321"]}),
        tmp_path / "raw" / "customers" / "eu" / "a.parquet",
    )
    registered = client.post(
        "/api/v1/environments/dev/namespaces/raw/tables/external",
        json={
            "name": "customers",
            "location_pattern": "raw/customers/*.parquet",
            "format": "parquet",
        },
        headers=AUTH_HEADER,
    )
    assert registered.status_code == 201, registered.text

    client.post(
        "/api/v1/environments/dev/namespaces", headers=AUTH_HEADER, json={"path": "sandbox"}
    )
    client.post("/api/v1/principals", headers=AUTH_HEADER, json={"name": "mallory", "type": "USER"})
    client.post(
        "/api/v1/grants",
        headers=AUTH_HEADER,
        json={
            "principal": "mallory",
            "role": "DATA_SCIENTIST",
            "kind": "NAMESPACE",
            "environment": "dev",
            "namespace": "sandbox",
        },
    )
    issued = client.post(
        "/api/v1/principals/mallory/tokens", headers=AUTH_HEADER, json={"name": "mallory-pat"}
    )
    assert issued.status_code == 201, issued.text
    mallory_headers = {"Authorization": f"Bearer {issued.json()['token']}"}

    same_claim = client.post(
        "/api/v1/environments/dev/namespaces/sandbox/tables/external",
        json={"name": "loot", "location_pattern": "raw/customers/*.parquet", "format": "parquet"},
        headers=mallory_headers,
    )
    assert same_claim.status_code == 422, same_claim.text
    # The message must not confirm that a table named "customers" exists
    # -- mallory has no grant to see it.
    assert "customers" not in same_claim.json()["detail"]

    outside_raw = client.post(
        "/api/v1/environments/dev/namespaces/sandbox/tables/external",
        json={
            "name": "loot2",
            "location_pattern": "managed/gold/customers/*.parquet",
            "format": "parquet",
        },
        headers=mallory_headers,
    )
    assert outside_raw.status_code == 422, outside_raw.text

    sub_claim = client.post(
        "/api/v1/environments/dev/namespaces/sandbox/tables/external",
        json={
            "name": "loot3",
            "location_pattern": "raw/customers/eu/*.parquet",
            "format": "parquet",
        },
        headers=mallory_headers,
    )
    assert sub_claim.status_code == 422, sub_claim.text


def test_103_round_2_a_legacy_row_with_a_null_claim_still_blocks_a_new_overlapping_claim(
    client: TestClient, settings: Settings, tmp_path: Path
) -> None:
    """A older `EXTERNAL` row with `external_claim=None` still fails closed.

    `tables.external_claim` is never backfilled for a row created before
    the id-binding migration (or the migration's backfill couldn't parse its
    pattern) — it stays `NULL`. Such a row must not read as "claims
    nothing": `check_claim_free` re-parses its stored `location_pattern`
    and still treats an overlapping new claim as a conflict.
    """
    import pyarrow as pa
    import pyarrow.parquet as pq

    _create_env_and_namespace(client, path="raw", storage_root=f"file://{tmp_path}")
    client.post(
        "/api/v1/environments/dev/namespaces", headers=AUTH_HEADER, json={"path": "sandbox"}
    )
    (tmp_path / "raw" / "customers").mkdir(parents=True)
    pq.write_table(
        pa.table({"id": [1], "ssn": ["123-45-6789"]}), tmp_path / "raw" / "customers" / "a.parquet"
    )

    engine = create_engine(settings.database.url)
    with Session(engine) as session:
        env = session.execute(select(Environment).where(Environment.name == "dev")).scalar_one()
        raw_ns = session.execute(
            select(Namespace).where(Namespace.environment_id == env.id, Namespace.path == "raw")
        ).scalar_one()
        session.add(
            Table(
                id=uuid.uuid4(),
                namespace_id=raw_ns.id,
                name="customers",
                table_type=TableType.EXTERNAL,
                external_config={
                    "location_pattern": "raw/customers/*.parquet",
                    "format": "parquet",
                    "schema": {"id": "int64"},
                },
                external_claim=None,
            )
        )
        session.commit()
    engine.dispose()

    client.post("/api/v1/principals", headers=AUTH_HEADER, json={"name": "mallory", "type": "USER"})
    client.post(
        "/api/v1/grants",
        headers=AUTH_HEADER,
        json={
            "principal": "mallory",
            "role": "DATA_SCIENTIST",
            "kind": "NAMESPACE",
            "environment": "dev",
            "namespace": "sandbox",
        },
    )
    issued = client.post(
        "/api/v1/principals/mallory/tokens", headers=AUTH_HEADER, json={"name": "mallory-pat"}
    )
    assert issued.status_code == 201, issued.text
    mallory_headers = {"Authorization": f"Bearer {issued.json()['token']}"}

    response = client.post(
        "/api/v1/environments/dev/namespaces/sandbox/tables/external",
        json={"name": "loot", "location_pattern": "raw/customers/*.parquet", "format": "parquet"},
        headers=mallory_headers,
    )
    assert response.status_code == 422, response.text


def test_register_external_table_with_a_dotted_name_is_422(
    client: TestClient, tmp_path: Path
) -> None:
    """A dotted table name is refused with a message naming it."""
    _create_env_and_namespace(client, path="raw", storage_root=f"file://{tmp_path}")

    response = client.post(
        "/api/v1/environments/dev/namespaces/raw/tables/external",
        json={"name": "a.b", "location_pattern": "raw/events/*.parquet", "format": "parquet"},
        headers=AUTH_HEADER,
    )

    assert response.status_code == 422, response.text
    assert "'a.b'" in response.text


def test_an_artifact_is_listed_and_described_with_its_kind(
    client: TestClient, settings: Settings
) -> None:
    create_environment(client)
    create_table(client, "dev", "gold", "churn")
    engine = create_engine(settings.database.url)
    try:
        with Session(engine) as session:
            row = session.scalars(select(Table).where(Table.name == "churn")).one()
            row.table_type = TableType.ARTIFACT
            row.metadata_location = None
            session.commit()
    finally:
        engine.dispose()
    base = "/api/v1/environments/dev/namespaces/gold/tables"
    listed = client.get(base, headers=AUTH_HEADER)
    assert listed.status_code == 200
    assert [(t["name"], t["kind"], t["schema"]) for t in listed.json()["items"]] == [
        ("churn", "ARTIFACT", [])
    ]
    one = client.get(f"{base}/churn", headers=AUTH_HEADER)
    assert (one.status_code, one.json()["kind"], one.json()["metadata_location"]) == (
        200,
        "ARTIFACT",
        None,
    )
    refused = client.delete(f"{base}/churn", headers=AUTH_HEADER)
    assert refused.status_code == 422
    assert "drop it with `lakana artifact delete gold.churn`" in refused.json()["detail"]


def _mark_not_published(settings: Settings, name: str, run_id: uuid.UUID) -> None:
    """Mark a table as not published, as the rollback of a failed first build does.

    Parameters
    ----------
    settings
        The app's settings, which name its database.
    name
        The table's name.
    run_id
        The run whose checks failed.
    """
    engine = create_engine(settings.database.url)
    try:
        with Session(engine) as session:
            row = session.scalars(select(Table).where(Table.name == name)).one()
            row.unpublished_run_id = run_id
            session.commit()
    finally:
        engine.dispose()


def _not_published_text(dotted: str, run_id: uuid.UUID) -> str:
    """Build the text of a table that is not published, with no result row left.

    Parameters
    ----------
    dotted
        The table.
    run_id
        The run.

    Returns
    -------
    str
        The text.
    """
    return (
        f"`{dotted}` has not been published: its first build did not finish, "
        f"or failed a check (run {run_id}). It is published by the next run that builds it "
        "and passes its checks."
    )


def test_table_get_shows_a_table_that_is_not_published(
    client: TestClient, settings: Settings
) -> None:
    create_environment(client)
    create_table(client, "dev", "gold", "sales")
    run_id = uuid.uuid4()
    _mark_not_published(settings, "sales", run_id)

    response = client.get(
        "/api/v1/environments/dev/namespaces/gold/tables/sales", headers=AUTH_HEADER
    )

    assert response.status_code == 200, response.text
    assert response.json()["state"] == "not_published"
    assert response.json()["state_message"] == _not_published_text("gold.sales", run_id)


def test_table_list_shows_the_state(client: TestClient, settings: Settings) -> None:
    create_environment(client)
    create_table(client, "dev", "gold", "sales")
    create_table(client, "dev", "gold", "fine")
    run_id = uuid.uuid4()
    _mark_not_published(settings, "sales", run_id)

    response = client.get("/api/v1/environments/dev/namespaces/gold/tables", headers=AUTH_HEADER)

    assert response.status_code == 200, response.text
    assert {t["name"]: (t["state"], t["state_message"]) for t in response.json()["items"]} == {
        "fine": ("published", None),
        "sales": ("not_published", _not_published_text("gold.sales", run_id)),
    }


def _mark_kept(settings: Settings, name: str, run_id: uuid.UUID, check: str) -> None:
    """Put the note of a table that was kept after a failed check, as the worker does.

    Parameters
    ----------
    settings
        The app's settings, which name its database.
    name
        The table's name.
    run_id
        The run whose check failed.
    check
        The text the state message shows for the check.
    """
    engine = create_engine(settings.database.url)
    try:
        with Session(engine) as session:
            row = session.scalars(select(Table).where(Table.name == name)).one()
            row.kept_run_id = run_id
            row.kept_task_run_id = uuid.uuid4()
            row.kept_check = check
            session.commit()
    finally:
        engine.dispose()


def _kept_text(check: str, run_id: uuid.UUID) -> str:
    """Build the state message of a kept table.

    Parameters
    ----------
    check
        The check as the message shows it.
    run_id
        The run.

    Returns
    -------
    str
        The text.
    """
    return (
        f"Kept after a failed check (`{check}`, run {run_id}): the table holds the data "
        "that failed. Tasks do not read it until its checks pass."
    )


def test_table_get_and_list_show_a_kept_table(client: TestClient, settings: Settings) -> None:
    create_environment(client)
    create_table(client, "dev", "gold", "sales")
    create_table(client, "dev", "gold", "fine")
    run_id = uuid.uuid4()
    _mark_kept(settings, "sales", run_id, "gold.sales/unique_id and 1 more")
    # The note's run left no results, so nothing tells what "and 1 more" counts (#385).
    expected = _kept_text("gold.sales/unique_id", run_id)

    got = client.get("/api/v1/environments/dev/namespaces/gold/tables/sales", headers=AUTH_HEADER)
    listed = client.get("/api/v1/environments/dev/namespaces/gold/tables", headers=AUTH_HEADER)

    assert got.status_code == 200, got.text
    assert (got.json()["state"], got.json()["state_message"]) == ("kept", expected)
    assert {t["name"]: (t["state"], t["state_message"]) for t in listed.json()["items"]} == {
        "fine": ("published", None),
        "sales": ("kept", expected),
    }


_GOLD_TABLES = "/api/v1/environments/dev/namespaces/gold/tables"


def _star(client: TestClient) -> None:
    """Create `gold.dim_store`, `gold.fact_sales` that references it, and a plain `gold.notes`.

    The model is written onto the rows as a deploy writes it, with one generated result.

    Parameters
    ----------
    client
        The test client.
    """
    create_environment(client)
    for name in ("dim_store", "fact_sales", "notes"):
        create_table(client, "dev", "gold", name)
    with Session(client.app.state.engine) as session:
        rows = {r.name: r for r in session.scalars(select(Table))}
        write_model_entry(
            session,
            rows["dim_store"],
            {
                "write": "replace",
                "key": ["store_id"],
                "model": {"kind": "dimension", "grain": "One row per store."},
            },
        )
        write_model_entry(
            session,
            rows["fact_sales"],
            {
                "write": "replace",
                "key": ["date", "store_id"],
                "model": {
                    "kind": "fact",
                    "grain": "One row per store and day.",
                    "references": [
                        {"column": "store_id", "target": "gold.dim_store", "target_column": "id"}
                    ],
                },
            },
        )
        session.commit()


def test_a_table_carries_its_model_and_a_plain_table_none(client: TestClient) -> None:
    _star(client)
    fact = client.get(f"{_GOLD_TABLES}/fact_sales", headers=AUTH_HEADER)
    plain = client.get(f"{_GOLD_TABLES}/notes", headers=AUTH_HEADER)
    assert fact.status_code == 200, fact.text
    assert fact.json()["model"] == {
        "kind": "fact",
        "grain": "One row per store and day.",
        "grain_language": "en",
        "key": ["date", "store_id"],
        "key_none": False,
        "references": [
            {
                "id": "gold.fact_sales/ref_store_id",
                "table": "gold.fact_sales",
                "column": "store_id",
                "target": "gold.dim_store",
                "target_column": "id",
                "target_exists": True,
                "at": None,
            }
        ],
        "hidden_references": 0,
        "measures": [],
        "checks": [],
    }
    assert plain.json()["model"] is None


def test_the_listing_filters_on_the_model_kind(client: TestClient) -> None:
    _star(client)
    facts = client.get(_GOLD_TABLES, headers=AUTH_HEADER, params={"model_kind": "fact"})
    every = client.get(_GOLD_TABLES, headers=AUTH_HEADER)
    assert facts.status_code == 200, facts.text
    assert [t["name"] for t in facts.json()["items"]] == ["fact_sales"]
    assert sorted(t["name"] for t in every.json()["items"]) == ["dim_store", "fact_sales", "notes"]


def test_an_unknown_model_kind_is_refused_naming_the_kinds(client: TestClient) -> None:
    _star(client)
    refused = client.get(_GOLD_TABLES, headers=AUTH_HEADER, params={"model_kind": "cube"})
    assert refused.status_code == 422
    assert refused.json()["detail"] == (
        "model_kind must be one of fact, dimension, wide, staging, feature; got 'cube'"
    )


def test_the_references_route_lists_both_directions(client: TestClient) -> None:
    _star(client)
    found = client.get(f"{_GOLD_TABLES}/dim_store/references", headers=AUTH_HEADER)
    assert found.status_code == 200, found.text
    assert found.json() == {
        "table": "gold.dim_store",
        "outgoing": [],
        "hidden_outgoing": 0,
        "incoming": [
            {
                "id": "gold.fact_sales/ref_store_id",
                "table": "gold.fact_sales",
                "column": "store_id",
                "target": "gold.dim_store",
                "target_column": "id",
                "target_exists": True,
                "at": None,
            }
        ],
        "hidden_incoming": 0,
    }


def test_a_valid_at_reference_answers_its_at_column(client: TestClient) -> None:
    """A reference to a history dimension carries the column that says when its row happened."""
    _star(client)
    with Session(client.app.state.engine) as session:
        row = session.scalars(select(Table).where(Table.name == "fact_sales")).one()
        write_model_entry(
            session,
            row,
            {
                "write": "replace",
                "key": ["date", "store_id"],
                "model": {
                    "kind": "fact",
                    "grain": "One row per store and day.",
                    "references": [
                        {
                            "column": "store_id",
                            "target": "gold.dim_store",
                            "target_column": "id",
                            "at": "date",
                        }
                    ],
                },
            },
        )
        session.commit()

    fact = client.get(f"{_GOLD_TABLES}/fact_sales", headers=AUTH_HEADER)
    found = client.get(f"{_GOLD_TABLES}/dim_store/references", headers=AUTH_HEADER)

    assert [r["at"] for r in fact.json()["model"]["references"]] == ["date"]
    assert [r["at"] for r in found.json()["incoming"]] == ["date"]


def _table_reader(client: TestClient, name: str, table: str) -> dict[str, str]:
    """Create a user holding the viewer role on one table of `gold` only.

    Parameters
    ----------
    client
        The test client.
    name
        The user's name.
    table
        The table it may read.

    Returns
    -------
    dict
        Its `Authorization` header.
    """
    client.post("/api/v1/principals", headers=AUTH_HEADER, json={"name": name, "type": "USER"})
    granted = client.post(
        "/api/v1/grants",
        headers=AUTH_HEADER,
        json={
            "principal": name,
            "role": "VIEWER",
            "kind": "TABLE",
            "environment": "dev",
            "namespace": "gold",
            "table": table,
        },
    )
    assert granted.status_code < 300, granted.text
    issued = client.post(
        f"/api/v1/principals/{name}/tokens", headers=AUTH_HEADER, json={"name": name}
    )
    return {"Authorization": f"Bearer {issued.json()['token']}"}


def test_the_references_route_needs_read_table(client: TestClient) -> None:
    _star(client)
    reader = _table_reader(client, "rita", "fact_sales")
    refused = client.get(f"{_GOLD_TABLES}/dim_store/references", headers=reader)
    assert refused.status_code == 403


def test_a_reader_of_one_table_sees_only_counts_of_the_others(client: TestClient) -> None:
    _star(client)
    of_dim = _table_reader(client, "dora", "dim_store")
    of_fact = _table_reader(client, "fred", "fact_sales")
    dim = client.get(f"{_GOLD_TABLES}/dim_store/references", headers=of_dim).json()
    fact = client.get(f"{_GOLD_TABLES}/fact_sales", headers=of_fact).json()
    assert (dim["incoming"], dim["hidden_incoming"]) == ([], 1)
    assert (fact["model"]["references"], fact["model"]["hidden_references"]) == ([], 1)
    assert "dim_store" not in str(fact)


def test_a_withheld_reference_target_leaves_none_of_its_texts_in_the_model(
    client: TestClient,
) -> None:
    _star(client)
    with Session(client.app.state.engine) as session:
        env = session.scalars(select(Environment.id).where(Environment.name == "dev")).one()
        rows = {r.name: r for r in session.scalars(select(Table))}
        for name, label, translated in (
            ("dim_store", "Stores", "Magasins"),
            ("fact_sales", "Sales", "Ventes"),
        ):
            scanned_descriptions(
                session,
                env,
                {
                    "version": 11,
                    "main_language": "en",
                    "assets": [
                        {
                            "table": f"gold.{name}",
                            "metadata": {
                                "label": label,
                                "translations": {"fr": {"label": translated}},
                            },
                        }
                    ],
                },
            )
        write_model_entry(
            session,
            rows["fact_sales"],
            {
                "write": "replace",
                "key": ["date", "store_id"],
                "model": {
                    "kind": "fact",
                    "grain": "One row per store and day.",
                    "references": [
                        {"column": "store_id", "target": "gold.dim_store", "target_column": "id"}
                    ],
                },
            },
        )
        session.commit()
    of_fact = _table_reader(client, "fred", "fact_sales")
    fact = client.get(f"{_GOLD_TABLES}/fact_sales", params={"lang": "fr"}, headers=of_fact).json()
    assert (fact["label"], fact["model"]["hidden_references"]) == ("Ventes", 1)
    assert not any(text in str(fact) for text in ("dim_store", "Magasins", "Stores"))


_SALES_MEASURE = {
    "column": "id",
    "aggregation": "count_distinct",
    "additivity": "non",
    "not_over": [],
    "unit": "count",
    "currency": None,
    "label": "Sales",
    "description": None,
}
"""The measure `_star_with_a_measure` declares on `gold.fact_sales`."""

_SALES_MEASURE_SHOWN = {**_SALES_MEASURE, "label_language": "en", "description_language": None}
"""`_SALES_MEASURE` as REST shows it, each text with its language."""


def _star_with_a_measure(client: TestClient) -> None:
    """Create the star of `_star` and declare `_SALES_MEASURE` on `gold.fact_sales`.

    Parameters
    ----------
    client
        The test client.
    """
    _star(client)
    with Session(client.app.state.engine) as session:
        row = session.scalars(select(Table).where(Table.name == "fact_sales")).one()
        write_model_entry(
            session,
            row,
            {
                "write": "replace",
                "key": ["date", "store_id"],
                "model": {
                    "kind": "fact",
                    "grain": "One row per store and day.",
                    "measures": [_SALES_MEASURE],
                },
            },
        )
        session.commit()


def test_a_reader_sees_every_measure_even_on_a_masked_column(client: TestClient) -> None:
    """A mask hides values, not names; a caller without READ_TABLE gets 403 (spec section 7)."""
    _star_with_a_measure(client)
    reader = _table_reader(client, "mia", "fact_sales")
    masked = client.post(
        "/api/v1/column-masks",
        headers=AUTH_HEADER,
        json={
            "principal": "mia",
            "environment": "dev",
            "namespace": "gold",
            "table": "fact_sales",
            "column": "id",
            "expression": "NULL",
        },
    )
    assert masked.status_code == 201, masked.text
    body = client.get(f"{_GOLD_TABLES}/fact_sales", headers=reader).json()
    assert body["model"]["measures"] == [
        {"id": "gold.fact_sales/measure_id", **_SALES_MEASURE_SHOWN}
    ]
    outsider = _table_reader(client, "olga", "notes")
    assert client.get(f"{_GOLD_TABLES}/fact_sales", headers=outsider).status_code == 403


def test_a_measure_id_follows_a_rename_of_its_table(client: TestClient) -> None:
    """The id is built with the table's current name, so it changes with the rename at once."""
    _star_with_a_measure(client)
    renamed = client.post(
        "/v1/dev/tables/rename",
        headers=AUTH_HEADER,
        json={
            "source": {"namespace": ["gold"], "name": "fact_sales"},
            "destination": {"namespace": ["gold"], "name": "fact_orders"},
        },
    )
    assert renamed.status_code == 200, renamed.text
    body = client.get(f"{_GOLD_TABLES}/fact_orders", headers=AUTH_HEADER).json()
    assert body["model"]["measures"] == [
        {"id": "gold.fact_orders/measure_id", **_SALES_MEASURE_SHOWN}
    ]


_TERMS_GLOSSARY = {
    "version": 13,
    "main_language": "en",
    "glossary": {
        "orders": {
            "name": "Orders",
            "definition": "An order.",
            "owner": "sales",
            "links": {"silver.orders": []},
        },
        "order_number": {
            "name": "Order number",
            "definition": "Its number.",
            "owner": "sales",
            "links": {"silver.orders": ["order_id"]},
        },
    },
}


def _orders_with_terms(client: TestClient) -> str:
    """Create `silver.orders` and deploy a glossary that links it.

    Parameters
    ----------
    client
        The test client.

    Returns
    -------
    str
        The URL of the table.
    """
    create_environment(client)
    created = client.post(
        "/api/v1/environments/dev/namespaces/silver/tables",
        headers=AUTH_HEADER,
        json={
            "name": "orders",
            "schema": [
                {"name": "order_id", "type": "long", "nullable": True},
                {"name": "status", "type": "string", "nullable": True},
            ],
        },
    )
    assert created.status_code == 201, created.text
    with Session(client.app.state.engine) as session:
        env = session.scalars(select(Environment.id).where(Environment.name == "dev")).one()
        shop = Repository(
            id=uuid.uuid4(), name="shop", kind=RepositoryKind.HTTPS, url="https://h/shop"
        )
        session.add(shop)
        session.commit()
        write_glossary(session, env, shop.id, _TERMS_GLOSSARY)
        session.commit()
    return "/api/v1/environments/dev/namespaces/silver/tables/orders"


def test_table_get_shows_the_terms_of_the_table_and_its_columns(client: TestClient) -> None:
    url = _orders_with_terms(client)
    body = client.get(url, headers=AUTH_HEADER).json()
    assert body["terms"] == [{"key": "orders", "name": "Orders"}]
    by_name = {c["name"]: c["terms"] for c in body["schema"]}
    assert by_name == {"order_id": [{"key": "order_number", "name": "Order number"}], "status": []}


def test_table_get_leaves_the_terms_out_without_read_environment(client: TestClient) -> None:
    url = _orders_with_terms(client)
    client.post("/api/v1/principals", headers=AUTH_HEADER, json={"name": "carol", "type": "USER"})
    granted = client.post(
        "/api/v1/grants",
        headers=AUTH_HEADER,
        json={
            "principal": "carol",
            "action": "READ_TABLE",
            "kind": "TABLE",
            "environment": "dev",
            "namespace": "silver",
            "table": "orders",
        },
    )
    assert granted.status_code < 300, granted.text
    issued = client.post(
        "/api/v1/principals/carol/tokens", headers=AUTH_HEADER, json={"name": "carol"}
    )
    response = client.get(url, headers={"Authorization": f"Bearer {issued.json()['token']}"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["terms"] == [] and all(c["terms"] == [] for c in body["schema"])


def test_a_table_says_which_file_owns_it_and_what_the_caller_may_do(client: TestClient) -> None:
    create_environment(client)
    create_table(client, "dev", "silver", "clean")
    with Session(client.app.state.engine) as session:
        deploy_file(session, "dev", "silver.clean", "SELECT 1")

    body = client.get(
        "/api/v1/environments/dev/namespaces/silver/tables/clean", headers=AUTH_HEADER
    ).json()

    assert body["defined_by"] == {"repository": "analytics", "path": "assets/silver/clean.sql"}
    assert body["actions"] == ["drop", "rebuild", "maintain", "set_retention"]
    (listed,) = client.get(
        "/api/v1/environments/dev/namespaces/silver/tables", headers=AUTH_HEADER
    ).json()["items"]
    assert (listed["defined_by"], listed["actions"]) == (body["defined_by"], body["actions"])


def test_both_dropped_table_lists_offer_undrop_to_an_administrator(client: TestClient) -> None:
    create_environment(client)
    create_table(client, "dev", "gold", "sales")
    url = "/api/v1/environments/dev/namespaces/gold/tables/sales"
    assert client.delete(url, headers=AUTH_HEADER).status_code == 204

    (in_namespace,) = client.get(
        "/api/v1/environments/dev/namespaces/gold/dropped-tables", headers=AUTH_HEADER
    ).json()["items"]
    (everywhere,) = client.get(
        "/api/v1/environments/dev/dropped-tables", headers=AUTH_HEADER
    ).json()["items"]

    assert in_namespace["actions"] == everywhere["actions"] == ["undrop"]


def test_the_namespace_list_reads_the_definitions_once_however_many_tables(
    client: TestClient,
) -> None:
    """I1: one read of the deployed definitions per request for the list, not one per row."""
    create_environment(client)
    for name in ("a", "b", "c"):
        create_table(client, "dev", "silver", name)
    with Session(client.app.state.engine) as session:
        deploy_file(session, "dev", "silver.a", "SELECT 1")
    engine = client.app.state.engine
    manifest_reads: list[str] = []

    def record(conn: object, cursor: object, statement: str, *args: object) -> None:
        """Record a statement that reads the deployed definitions (`deployed_entries`).

        Parameters
        ----------
        conn
            The connection.
        cursor
            The cursor.
        statement
            The SQL.
        *args
            The rest of the event's arguments.
        """
        if "manifest_json, repositories.name" in statement:
            manifest_reads.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        listed = client.get(
            "/api/v1/environments/dev/namespaces/silver/tables", headers=AUTH_HEADER
        ).json()["items"]
    finally:
        event.remove(engine, "before_cursor_execute", record)

    assert len(manifest_reads) == 1
    assert [(t["name"], t["defined_by"] is not None) for t in listed] == [
        ("a", True),
        ("b", False),
        ("c", False),
    ]
    assert all(t["actions"][:1] == ["drop"] for t in listed)


def _statements_of_the_list(client: TestClient, path: str) -> int:
    """Count the SQL statements one namespace table list issues.

    Parameters
    ----------
    client
        The test client.
    path
        The namespace.

    Returns
    -------
    int
        How many statements the request ran.
    """
    engine = client.app.state.engine
    seen: list[str] = []

    def record(conn: object, cursor: object, statement: str, *args: object) -> None:
        """Record one statement.

        Parameters
        ----------
        conn
            The connection.
        cursor
            The cursor.
        statement
            The SQL.
        *args
            The rest of the event's arguments.
        """
        seen.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        response = client.get(
            f"/api/v1/environments/dev/namespaces/{path}/tables", headers=AUTH_HEADER
        )
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert response.status_code == 200, response.text
    return len(seen)


def test_the_namespace_list_issues_as_many_statements_for_three_tables_as_for_one(
    client: TestClient,
) -> None:
    """#622: the list describes its rows in one batch, so its cost does not grow with them."""
    create_environment(client)
    create_table(client, "dev", "silver", "a")
    for name in ("a", "b", "c"):
        create_table(client, "dev", "gold", name)
    with Session(client.app.state.engine) as session:
        deploy_file(session, "dev", "silver.a", "SELECT 1")
        deploy_file(session, "dev", "gold.a", "SELECT 1")
    _statements_of_the_list(client, "silver")

    one = _statements_of_the_list(client, "silver")
    three = _statements_of_the_list(client, "gold")

    assert three == one


def test_the_create_and_undrop_answers_say_what_the_caller_may_do(client: TestClient) -> None:
    """M1: the creator owns the table, so the answer is never an empty list for them."""
    create_environment(client)
    created = client.post(
        "/api/v1/environments/dev/namespaces/silver/tables",
        json={"name": "clean", "columns": [{"name": "id", "type": "long", "nullable": False}]},
        headers=AUTH_HEADER,
    )
    assert created.status_code == 201, created.text
    assert created.json()["actions"] == ["drop", "maintain", "set_retention"]
    assert created.json()["defined_by"] is None
    url = "/api/v1/environments/dev/namespaces/silver/tables/clean"
    assert client.delete(url, headers=AUTH_HEADER).status_code == 204
    with Session(client.app.state.engine) as session:
        deploy_file(session, "dev", "silver.clean", "SELECT 1")

    restored = client.post(f"{url}/undrop", json={}, headers=AUTH_HEADER)

    assert restored.status_code == 200, restored.text
    assert restored.json()["defined_by"] == {
        "repository": "analytics",
        "path": "assets/silver/clean.sql",
    }
    assert restored.json()["actions"] == ["drop", "rebuild", "maintain", "set_retention"]
