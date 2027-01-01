"""Reads by field id after changes to a table, on Postgres and SeaweedFS."""

import io
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pyarrow as pa
import pyarrow.ipc
import pyarrow.parquet as pq
import pytest
from pyiceberg.io.pyarrow import schema_to_pyarrow
from pyiceberg.manifest import DataFile, DataFileContent, FileFormat
from pyiceberg.schema import Schema
from pyiceberg.table import StaticTable, Transaction
from pyiceberg.table.update import AddSchemaUpdate, SetCurrentSchemaUpdate
from pyiceberg.typedef import Record
from pyiceberg.types import LongType, NestedField, StringType, StructType
from scripts.test_support.postgres import shared_postgres
from scripts.test_support.seaweedfs import shared_seaweedfs
from sqlalchemy.orm import Session

from lakana_core.auth import AllowAllAuthorization, PrincipalRef, SecurableKind
from lakana_core.bootstrap import ensure_bootstrap_admin_grant, ensure_bootstrap_principal
from lakana_core.catalog.query_service import QueryService
from lakana_core.catalog.service import CatalogService
from lakana_core.config import DatabaseConfig, StorageConfig
from lakana_core.db import create_engine
from lakana_core.grants.authorization import GrantAuthorization
from lakana_core.grants.roles import Role
from lakana_core.grants.service import GrantService
from lakana_core.identifiers import NamespacePath, TableRef
from lakana_core.identity.principals import PrincipalService
from lakana_core.models import PrincipalType, QueryRunStatus
from lakana_core.policy.column_masks import ColumnMaskService
from lakana_core.policy.row_filters import RowFilterService
from lakana_core.storage.resolver import StorageResolver
from lakana_worker.pipeline import run_one

pytestmark = pytest.mark.integration


def _customers(
    ids: list[int], regions: list[str], names: list[str], tier: list[str] | None
) -> pa.Table:
    """Build rows of `gold.customers`, with or without the `tier` column.

    Parameters
    ----------
    ids
        The ids.
    regions
        The regions.
    names
        The names, under `label` before the change and `name` after it.
    tier
        The tiers, or `None` for rows written before the column existed.

    Returns
    -------
    pa.Table
        The rows.
    """
    columns = {
        "id": pa.array(ids, pa.int64()),
        "region": regions,
        ("label" if tier is None else "name"): names,
    }
    if tier is not None:
        columns["tier"] = tier
    return pa.table(columns)


def test_a_rename_and_an_added_column_then_a_filtered_and_masked_read() -> None:
    """Old and new files through presigned URLs, a filter, a mask and real grants."""
    with (
        shared_postgres(schema="orm") as pg,
        shared_seaweedfs() as seaweedfs,
    ):
        engine = create_engine(DatabaseConfig(url=pg.get_connection_url()))
        seaweedfs.get_client().make_bucket("lakana")
        endpoint = f"http://{seaweedfs.get_config()['endpoint']}"
        with Session(engine) as session:
            admin = ensure_bootstrap_principal(session, "admin")
            ensure_bootstrap_admin_grant(session, admin, AllowAllAuthorization())
            catalog = CatalogService(session, StorageResolver(session), AllowAllAuthorization())
            catalog.create_environment(
                admin,
                name="dev",
                storage=StorageConfig(
                    scheme="s3",
                    root="s3://lakana/dev",
                    options={
                        "s3.endpoint": endpoint,
                        "s3.access-key-id": seaweedfs.access_key,
                        "s3.secret-access-key": seaweedfs.secret_key,
                    },
                ),
            )
            ref = TableRef(
                environment="dev", namespace=NamespacePath.from_parts(["gold"]), name="customers"
            )
            created = catalog.create_table(
                admin,
                ref,
                schema=Schema(
                    NestedField(1, "id", LongType(), required=False),
                    NestedField(2, "region", StringType(), required=False),
                    NestedField(3, "label", StringType(), required=False),
                ),
            )
            catalog.append(admin, ref, _customers([1, 2], ["EU", "US"], ["Alice", "Bob"], None))
            changed = Schema(
                NestedField(1, "id", LongType(), required=False),
                NestedField(2, "region", StringType(), required=False),
                NestedField(3, "name", StringType(), required=False),
                NestedField(4, "tier", StringType(), required=False),
                schema_id=created.metadata.current_schema_id + 1,
            )
            catalog.commit_table(
                admin,
                ref,
                requirements=[],
                updates=[AddSchemaUpdate(schema_=changed), SetCurrentSchemaUpdate(schema_id=-1)],
            )
            catalog.append(admin, ref, _customers([3], ["EU"], ["Carol"], ["gold"]))

            alice = PrincipalService(session, AllowAllAuthorization()).create_principal(
                admin, name="alice", type=PrincipalType.SERVICE_ACCOUNT
            )
            alice_ref = PrincipalRef(id=alice.id, name=alice.name, type=alice.type)
            GrantService(session, AllowAllAuthorization()).grant(
                admin,
                principal="alice",
                role=Role.ANALYST,
                kind=SecurableKind.ENVIRONMENT,
                environment="dev",
            )
            RowFilterService(session, AllowAllAuthorization(), catalog).create(
                admin,
                principal="alice",
                environment="dev",
                namespace="gold",
                table="customers",
                expression="region = 'EU'",
            )
            ColumnMaskService(session, AllowAllAuthorization(), catalog).create(
                admin,
                principal="alice",
                environment="dev",
                namespace="gold",
                table="customers",
                column="name",
                expression="NULL",
            )

            results = {}
            for reader in (admin, alice_ref):
                run = QueryService(session, GrantAuthorization(session)).submit_query(
                    reader, "dev", "SELECT * FROM gold.customers"
                )
                run_one(session, run.id, GrantAuthorization(session))
                session.refresh(run)
                assert run.status == QueryRunStatus.SUCCEEDED, run.error_message
                assert run.result_location is not None
                raw = (
                    StorageResolver(session)
                    .for_environment("dev")
                    .storage.read(run.result_location)
                )
                with pyarrow.ipc.open_file(io.BytesIO(raw)) as stream:
                    results[reader.name] = sorted(
                        stream.read_all().to_pylist(), key=lambda r: r["id"]
                    )

        assert results["admin"] == [
            {"id": 1, "region": "EU", "name": "Alice", "tier": None},
            {"id": 2, "region": "US", "name": "Bob", "tier": None},
            {"id": 3, "region": "EU", "name": "Carol", "tier": "gold"},
        ]
        assert results["alice"] == [
            {"id": 1, "region": "EU", "name": None, "tier": None},
            {"id": 3, "region": "EU", "name": None, "tier": "gold"},
        ]
        engine.dispose()


class _Places:
    """`gold.places` on SeaweedFS, with a struct `at` of two texts, changed by an Iceberg client.

    Parameters
    ----------
    session
        Database session.
    storage
        The environment's storage.
    second
        The name of the struct's second field; the first is `country`.
    """

    def __init__(self, session: Session, storage: StorageConfig, second: str) -> None:
        self.session, self.second = session, second
        self.admin = ensure_bootstrap_principal(session, "admin")
        ensure_bootstrap_admin_grant(session, self.admin, AllowAllAuthorization())
        self.resolver = StorageResolver(session)
        self.catalog = CatalogService(session, self.resolver, AllowAllAuthorization())
        self.catalog.create_environment(self.admin, name="dev", storage=storage)
        self.ref = TableRef(
            environment="dev", namespace=NamespacePath.from_parts(["gold"]), name="places"
        )
        at = StructType(
            NestedField(3, "country", StringType(), required=False),
            NestedField(4, second, StringType(), required=False),
        )
        fields = Schema(
            NestedField(1, "id", LongType(), required=False),
            NestedField(2, "at", at, required=False),
        )
        self.table = self.catalog.create_table(self.admin, self.ref, schema=fields)
        self.file_io = self.resolver.for_environment("dev").file_io

    def commit(self, change: Callable[[Transaction], object]) -> None:
        """Change the table with pyiceberg and commit it through the catalog.

        Parameters
        ----------
        change
            What to do.
        """
        static = StaticTable.from_metadata(
            self.table.metadata_location, self.file_io.properties
        ).transaction()
        change(static)
        self.table = self.catalog.commit_table(
            self.admin, self.ref, requirements=static._requirements, updates=static._updates
        )

    def rows(self, number: int, city: str) -> pa.Table:
        """Build one row of the current schema.

        Parameters
        ----------
        number
            Its id.
        city
            The value of the second field.

        Returns
        -------
        pa.Table
            The row, with field ids.
        """
        return pa.Table.from_pylist(
            [{"id": number, "at": {"country": "DE", self.second: city}}],
            schema=schema_to_pyarrow(self.table.metadata.schema()),
        )

    def append(self, number: int, city: str) -> None:
        """Append one row with pyiceberg.

        Parameters
        ----------
        number
            Its id.
        city
            The value of the second field.
        """
        data = self.rows(number, city)
        self.commit(lambda t: t.append(data))

    def add_file(self, number: int, city: str) -> None:
        """Append one row as a file that has the table's names as they are.

        Parameters
        ----------
        number
            Its id.
        city
            The value of the second field.
        """
        uri = f"{self.table.metadata.location}/data/{uuid.uuid4()}.parquet"
        buffer = io.BytesIO()
        pq.write_table(self.rows(number, city), buffer)
        with self.file_io.new_output(uri).create() as stream:
            stream.write(buffer.getvalue())
        file = DataFile.from_args(
            content=DataFileContent.DATA,
            file_path=uri,
            file_format=FileFormat.PARQUET,
            partition=Record(),
            record_count=1,
            file_size_in_bytes=len(buffer.getvalue()),
        )

        def added(transaction: Transaction) -> None:
            with transaction.update_snapshot().fast_append() as update:
                update.append_data_file(file)

        self.commit(added)

    def rename(self, name: str) -> None:
        """Rename the second field.

        Parameters
        ----------
        name
            Its new name.
        """

        def renamed(transaction: Transaction) -> None:
            with transaction.update_schema() as update:
                update.rename_column(f"at.{self.second}", name)

        self.commit(renamed)
        self.second = name

    def maintain(self) -> None:
        """Expire every snapshot but the newest."""
        later = datetime.now(UTC) + timedelta(minutes=1)
        self.catalog.maintain(self.admin, self.ref, now=later, keep_days=0, keep_last=1)
        self.table = self.catalog.load_table(self.admin, self.ref)

    def read(self, sql: str = "SELECT * FROM gold.places ORDER BY id") -> list[object] | str:
        """Run a query in the worker.

        Parameters
        ----------
        sql
            The query.

        Returns
        -------
        list or str
            Its rows, or why it failed.
        """
        run = QueryService(self.session, GrantAuthorization(self.session)).submit_query(
            self.admin, "dev", sql
        )
        run_one(self.session, run.id, GrantAuthorization(self.session))
        self.session.refresh(run)
        if run.status != QueryRunStatus.SUCCEEDED:
            return run.error_message or ""
        assert run.result_location is not None
        raw = self.resolver.for_environment("dev").storage.read(run.result_location)
        with pyarrow.ipc.open_file(io.BytesIO(raw)) as stream:
            return stream.read_all().to_pylist()


def test_the_live_files_decide_how_a_nested_column_reads() -> None:
    """Which layout a file has, and which names, is found out from the object store."""
    with (
        shared_postgres(schema="orm") as pg,
        shared_seaweedfs() as seaweedfs,
    ):
        engine = create_engine(DatabaseConfig(url=pg.get_connection_url()))
        seaweedfs.get_client().make_bucket("lakana")
        storage = StorageConfig(
            scheme="s3",
            root="s3://lakana/dev",
            options={
                "s3.endpoint": f"http://{seaweedfs.get_config()['endpoint']}",
                "s3.access-key-id": seaweedfs.access_key,
                "s3.secret-access-key": seaweedfs.secret_key,
            },
        )
        with Session(engine) as session:
            places = _Places(session, storage, "my-city")
            places.append(1, "Berlin")
            places.add_file(2, "Paris")
            written = [
                {"id": 1, "at": {"country": "DE", "my-city": "Berlin"}},
                {"id": 2, "at": {"country": "DE", "my-city": "Paris"}},
            ]
            for _ in range(2):  # the second time from what the first one learned
                assert places.read() == written
            assert places.read("""SELECT id FROM gold.places WHERE at."my-city" = 'Berlin'""") == [
                {"id": 1}
            ]

            places.rename("town")
            places.append(3, "Rome")
            assert "the field `town` of its column `at` was renamed" in places.read()
            places.maintain()
            assert "the field `town` of its column `at` was renamed" in places.read()

            again = places.rows(4, "Oslo")
            places.commit(lambda t: t.overwrite(again))
            places.maintain()
            assert places.read() == [{"id": 4, "at": {"country": "DE", "town": "Oslo"}}]
        engine.dispose()
