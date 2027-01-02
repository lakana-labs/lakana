"""Reads of a table whose schema changed between its data files, written with pyiceberg.

Every Iceberg table is read by field id, so the five schema changes Iceberg allows on a
top-level column read as the current schema says, under no policy, a row filter and a column
mask alike. A field inside a nested column is read by name, so a change to one fails closed.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path

import duckdb
import pyarrow as pa
import pyarrow.ipc
import pyarrow.parquet as pq
import pytest
from pyiceberg.manifest import DataFile, DataFileContent, FileFormat
from pyiceberg.schema import Schema
from pyiceberg.table import StaticTable, Transaction
from pyiceberg.table.update import SetCurrentSchemaUpdate
from pyiceberg.table.update.schema import UpdateSchema
from pyiceberg.typedef import Record
from pyiceberg.types import (
    DecimalType,
    DoubleType,
    FloatType,
    IcebergType,
    IntegerType,
    ListType,
    LongType,
    MapType,
    NestedField,
    StringType,
    StructType,
    TimestamptzType,
)
from sqlalchemy.orm import Session

import lakana_worker.pipeline as pipeline_module
from lakana_core.auth import AllowAllAuthorization, PrincipalRef
from lakana_core.catalog.field_ids import duckdb_type_of, restored
from lakana_core.catalog.footers import folded
from lakana_core.catalog.preview import submit_preview
from lakana_core.catalog.query_service import QueryService, WriteMode, WriteTarget
from lakana_core.catalog.service import CatalogService, LoadedTable
from lakana_core.config import StorageConfig
from lakana_core.errors import UnsupportedTableError
from lakana_core.identifiers import NamespacePath, TableRef
from lakana_core.models import (
    ColumnMask,
    Principal,
    PrincipalType,
    QueryRun,
    QueryRunStatus,
    RowFilter,
)
from lakana_core.policy.column_masks import ColumnMaskService
from lakana_core.policy.field_binding import (
    BY_NAME,
    UNREADABLE_POLICY_MESSAGE,
    PolicySchema,
)
from lakana_core.policy.resolver import PolicyResolver, ResolvedPolicy
from lakana_core.policy.row_filters import RowFilterService
from lakana_core.storage.fsspec_storage import FsspecStorage
from lakana_core.storage.resolver import StorageResolver
from lakana_worker.pipeline import run_one


@pytest.fixture
def principal(session: Session) -> PrincipalRef:
    """Provide the acting principal, with a persisted row.

    Parameters
    ----------
    session
        Database session.

    Returns
    -------
    PrincipalRef
        The administrator, named ``admin``.
    """
    principal_id = uuid.uuid4()
    session.add(Principal(id=principal_id, type=PrincipalType.USER, name="admin"))
    session.commit()
    return PrincipalRef(id=principal_id, name="admin", type=PrincipalType.USER)


@pytest.fixture
def catalog(session: Session, principal: PrincipalRef, tmp_path: Path) -> CatalogService:
    """Provide a catalog with a `dev` environment rooted in `tmp_path`.

    Parameters
    ----------
    session
        Database session.
    principal
        The acting principal.
    tmp_path
        The environment's storage root.

    Returns
    -------
    CatalogService
        The catalog; it allows everything.
    """
    service = CatalogService(session, StorageResolver(session), AllowAllAuthorization())
    service.create_environment(
        principal,
        name="dev",
        storage=StorageConfig(scheme="file", root=f"file://{tmp_path}", options={}),
    )
    return service


def _ref(name: str) -> TableRef:
    """Name a table of `gold`.

    Parameters
    ----------
    name
        The table's name.

    Returns
    -------
    TableRef
        The reference in ``dev``.
    """
    return TableRef(environment="dev", namespace=NamespacePath.from_parts(["gold"]), name=name)


def _optional(field_id: int, name: str, field_type: IcebergType) -> NestedField:
    """Build an optional column.

    Parameters
    ----------
    field_id
        Its field id.
    name
        Its name.
    field_type
        Its type.

    Returns
    -------
    NestedField
        The column.
    """
    return NestedField(field_id, name, field_type, required=False)


def _append(
    catalog: CatalogService,
    principal: PrincipalRef,
    ref: TableRef,
    table: LoadedTable,
    data: pa.Table,
) -> LoadedTable:
    """Append rows with pyiceberg and commit them through the catalog, as an Iceberg client does.

    Parameters
    ----------
    catalog
        The catalog.
    principal
        The acting principal.
    ref
        The table.
    table
        The table as it is now.
    data
        Rows that fit the table's current schema.

    Returns
    -------
    LoadedTable
        The table after the commit.
    """
    transaction = StaticTable.from_metadata(table.metadata_location).transaction()
    transaction.append(data)
    return catalog.commit_table(
        principal, ref, requirements=transaction._requirements, updates=transaction._updates
    )


def _evolve(
    catalog: CatalogService,
    principal: PrincipalRef,
    ref: TableRef,
    table: LoadedTable,
    change: Callable[[UpdateSchema], object],
) -> LoadedTable:
    """Change the table's schema with pyiceberg and commit it through the catalog.

    Parameters
    ----------
    catalog
        The catalog.
    principal
        The acting principal.
    ref
        The table.
    table
        The table as it is now.
    change
        What to do to the schema.

    Returns
    -------
    LoadedTable
        The table after the commit.
    """
    transaction = StaticTable.from_metadata(table.metadata_location).transaction()
    with transaction.update_schema() as update:
        change(update)
    return catalog.commit_table(
        principal, ref, requirements=transaction._requirements, updates=transaction._updates
    )


def _created(
    catalog: CatalogService, principal: PrincipalRef, name: str, third: NestedField, rows: pa.Table
) -> tuple[TableRef, LoadedTable]:
    """Create `gold.<name>` with `id`, `region` and one more column, holding two rows.

    Parameters
    ----------
    catalog
        The catalog.
    principal
        The acting principal.
    name
        The table's name.
    third
        The column the test changes, field id 3.
    rows
        Ids 1 and 2, regions EU and US, and the third column.

    Returns
    -------
    tuple of TableRef and LoadedTable
        The table and its state after the first append.
    """
    ref = _ref(name)
    created = catalog.create_table(
        principal,
        ref,
        schema=Schema(_optional(1, "id", LongType()), _optional(2, "region", StringType()), third),
    )
    return ref, _append(catalog, principal, ref, created, rows)


def _rows(ids: list[int], **columns: pa.Array) -> pa.Table:
    """Build rows with ids, alternating regions and the given columns.

    Parameters
    ----------
    ids
        The ids.
    **columns
        Further columns, in order.

    Returns
    -------
    pa.Table
        The rows.
    """
    regions = ["EU" if index % 2 == 0 else "US" for index in range(len(ids))]
    return pa.table({"id": pa.array(ids, pa.int64()), "region": regions, **columns})


def _added(catalog: CatalogService, principal: PrincipalRef) -> tuple[str, list[object]]:
    """Add a column after the first file; it reads NULL there.

    Parameters
    ----------
    catalog
        The catalog.
    principal
        The acting principal.

    Returns
    -------
    tuple
        The changed column and its values for ids 1 to 4.
    """
    ref = _ref("added")
    created = catalog.create_table(
        principal,
        ref,
        schema=Schema(_optional(1, "id", LongType()), _optional(2, "region", StringType())),
    )
    table = _append(catalog, principal, ref, created, _rows([1, 2]))
    table = _evolve(catalog, principal, ref, table, lambda u: u.add_column("tier", StringType()))
    _append(catalog, principal, ref, table, _rows([3, 4], tier=pa.array(["gold", "silver"])))
    return "tier", [None, None, "gold", "silver"]


def _renamed(catalog: CatalogService, principal: PrincipalRef) -> tuple[str, list[object]]:
    """Rename a column after the first file; it keeps its data under the new name.

    Parameters
    ----------
    catalog
        The catalog.
    principal
        The acting principal.

    Returns
    -------
    tuple
        The changed column and its values for ids 1 to 4.
    """
    third = _optional(3, "label", StringType())
    ref, table = _created(
        catalog, principal, "renamed", third, _rows([1, 2], label=pa.array(["a", "b"]))
    )
    table = _evolve(catalog, principal, ref, table, lambda u: u.rename_column("label", "name"))
    _append(catalog, principal, ref, table, _rows([3, 4], name=pa.array(["c", "d"])))
    return "name", ["a", "b", "c", "d"]


def _readded(catalog: CatalogService, principal: PrincipalRef) -> tuple[str, list[object]]:
    """Drop a column and add it again; it is a new column, NULL in the old file.

    Parameters
    ----------
    catalog
        The catalog.
    principal
        The acting principal.

    Returns
    -------
    tuple
        The changed column and its values for ids 1 to 4.
    """
    third = _optional(3, "tier", StringType())
    rows = _rows([1, 2], tier=pa.array(["x-old", "y-old"]))
    ref, table = _created(catalog, principal, "dropped_and_added_again", third, rows)
    table = _evolve(catalog, principal, ref, table, lambda u: u.delete_column("tier"))
    table = _evolve(catalog, principal, ref, table, lambda u: u.add_column("tier", LongType()))
    _append(catalog, principal, ref, table, _rows([3, 4], tier=pa.array([30, 40], pa.int64())))
    return "tier", [None, None, 30, 40]


def _int_to_long(catalog: CatalogService, principal: PrincipalRef) -> tuple[str, list[object]]:
    """Widen an int column to long; it reads as long in both files.

    Parameters
    ----------
    catalog
        The catalog.
    principal
        The acting principal.

    Returns
    -------
    tuple
        The changed column and its values for ids 1 to 4.
    """
    third = _optional(3, "qty", IntegerType())
    ref, table = _created(
        catalog, principal, "int_to_long", third, _rows([1, 2], qty=pa.array([5, 6], pa.int32()))
    )
    table = _evolve(catalog, principal, ref, table, lambda u: u.update_column("qty", LongType()))
    _append(catalog, principal, ref, table, _rows([3, 4], qty=pa.array([7, 8], pa.int64())))
    return "qty", [5, 6, 7, 8]


def _float_to_double(catalog: CatalogService, principal: PrincipalRef) -> tuple[str, list[object]]:
    """Widen a float column to double; it reads as double in both files.

    Parameters
    ----------
    catalog
        The catalog.
    principal
        The acting principal.

    Returns
    -------
    tuple
        The changed column and its values for ids 1 to 4.
    """
    third = _optional(3, "price", FloatType())
    rows = _rows([1, 2], price=pa.array([1.5, 2.5], pa.float32()))
    ref, table = _created(catalog, principal, "float_to_double", third, rows)
    table = _evolve(
        catalog, principal, ref, table, lambda u: u.update_column("price", DoubleType())
    )
    _append(catalog, principal, ref, table, _rows([3, 4], price=pa.array([3.5, 4.5], pa.float64())))
    return "price", [1.5, 2.5, 3.5, 4.5]


_CHANGES = {
    "added": _added,
    "renamed": _renamed,
    "dropped_and_added_again": _readded,
    "int_to_long": _int_to_long,
    "float_to_double": _float_to_double,
}
_WIDENED = {"int_to_long": pa.int64(), "float_to_double": pa.float64()}


def _query(session: Session, principal: PrincipalRef, sql: str) -> QueryRun:
    """Submit a query and run it in the worker.

    Parameters
    ----------
    session
        Database session.
    principal
        The caller.
    sql
        The query.

    Returns
    -------
    QueryRun
        The finished run, refreshed.
    """
    run = QueryService(session, AllowAllAuthorization()).submit_query(principal, "dev", sql)
    run_one(session, run.id, AllowAllAuthorization())
    session.refresh(run)
    return run


def _result(tmp_path: Path, run: QueryRun) -> pa.Table:
    """Read the rows a successful run wrote.

    Parameters
    ----------
    tmp_path
        The environment's storage root.
    run
        The run, which must have succeeded.

    Returns
    -------
    pa.Table
        The result.
    """
    assert run.status == QueryRunStatus.SUCCEEDED, run.error_message
    assert run.result_location is not None
    with pyarrow.ipc.open_file(tmp_path / run.result_location) as reader:
        return reader.read_all()


@pytest.mark.parametrize("order", ["listed", "reversed"])
@pytest.mark.parametrize("policy", ["none", "row_filter", "column_mask"])
@pytest.mark.parametrize("change", sorted(_CHANGES))
def test_a_read_follows_the_schema_change_by_field_id(
    monkeypatch: pytest.MonkeyPatch,
    session: Session,
    principal: PrincipalRef,
    catalog: CatalogService,
    tmp_path: Path,
    change: str,
    policy: str,
    order: str,
) -> None:
    """Each change, read plainly, through a row filter and through a mask on the changed column.

    Parameters
    ----------
    monkeypatch
        Replaces the file listing.
    session
        Database session.
    principal
        The reader, also the policies' principal.
    catalog
        The catalog.
    tmp_path
        The storage root.
    change
        The schema change between the two files.
    policy
        What applies to the reader.
    order
        Whether the data files are read in the order the manifests list them or the reverse; by-name
        reads used to take a column's type and presence from the first file.
    """
    column, values = _CHANGES[change](catalog, principal)
    listings: list[tuple[list[str], list[str]]] = []
    if order == "reversed":
        real = pipeline_module.list_data_files

        def reverse(*args: object, **kwargs: object) -> list[str]:
            listed = real(*args, **kwargs)  # ty: ignore[invalid-argument-type]
            listings.append((listed, list(reversed(listed))))
            return list(reversed(listed))

        monkeypatch.setattr(pipeline_module, "list_data_files", reverse)
    if policy == "row_filter":
        RowFilterService(session, AllowAllAuthorization(), catalog).create(
            principal,
            principal="admin",
            environment="dev",
            namespace="gold",
            table=change,
            expression="region = 'EU'",
        )
    if policy == "column_mask":
        ColumnMaskService(session, AllowAllAuthorization(), catalog).create(
            principal,
            principal="admin",
            environment="dev",
            namespace="gold",
            table=change,
            column=column,
            expression="NULL",
        )

    read = _result(tmp_path, _query(session, principal, f"SELECT * FROM gold.{change}"))

    # The reversed order must really differ from the listed one, or the parameter tests nothing.
    assert all(listed != reversed_ for listed, reversed_ in listings)
    assert bool(listings) == (order == "reversed")

    rows = sorted(read.to_pylist(), key=lambda row: row["id"])
    ids = [1, 3] if policy == "row_filter" else [1, 2, 3, 4]
    assert [row["id"] for row in rows] == ids
    expected = [None] * len(ids) if policy == "column_mask" else [values[i - 1] for i in ids]
    assert [row[column] for row in rows] == expected
    if policy != "column_mask" and change in _WIDENED:
        assert read.schema.field(column).type == _WIDENED[change]


@pytest.mark.parametrize("change", sorted(_CHANGES))
def test_a_compaction_leaves_what_a_query_returns(
    session: Session,
    principal: PrincipalRef,
    catalog: CatalogService,
    tmp_path: Path,
    change: str,
) -> None:
    _CHANGES[change](catalog, principal)
    sql = f"SELECT * FROM gold.{change} ORDER BY id"
    before = _result(tmp_path, _query(session, principal, sql))
    assert catalog.compact(principal, _ref(change)).files_after == 1
    assert _result(tmp_path, _query(session, principal, sql)).equals(before)


def _with_a_default(catalog: CatalogService, principal: PrincipalRef, ref: TableRef) -> None:
    """Add a column with a default value to a table.

    Parameters
    ----------
    catalog
        The catalog.
    principal
        The acting principal.
    ref
        The table.
    """
    table = catalog.load_table(principal, ref)
    _evolve(
        catalog, principal, ref, table, lambda u: u.add_column("v", LongType(), default_value=7)
    )


def _once_partitioned(catalog: CatalogService, principal: PrincipalRef, ref: TableRef) -> None:
    """Partition a table by a new column, append a file without that column, and end it again.

    Parameters
    ----------
    catalog
        The catalog.
    principal
        The acting principal.
    ref
        The table.
    """

    def commit(change: Callable[[Transaction], object]) -> None:
        """Commit a change.

        Parameters
        ----------
        change
            What to do.
        """
        table = catalog.load_table(principal, ref)
        transaction = StaticTable.from_metadata(table.metadata_location).transaction()
        change(transaction)
        catalog.commit_table(
            principal, ref, requirements=transaction._requirements, updates=transaction._updates
        )

    value = pa.array([7, 7], pa.int64())
    commit(lambda tx: tx.update_schema().add_column("v", LongType()).commit())
    commit(lambda tx: tx.update_spec().add_identity("v").commit())
    commit(lambda tx: tx.append(_rows([3, 4], v=value)))
    commit(lambda tx: tx.update_spec().remove_field("v").commit())
    root = Path(catalog.load_table(principal, ref).metadata.location.removeprefix("file://"))
    [file] = [path for path in root.rglob("*.parquet") if "v" in pq.read_schema(path).names]
    pq.write_table(pq.read_table(file).select(["id", "region"]), file)


@pytest.mark.parametrize("change", [_with_a_default, _once_partitioned])
def test_a_compaction_does_not_fill_in_what_a_query_reads_as_null(
    session: Session,
    principal: PrincipalRef,
    catalog: CatalogService,
    tmp_path: Path,
    change: Callable[[CatalogService, PrincipalRef, TableRef], None],
) -> None:
    ref = _ref("filled")
    created = catalog.create_table(
        principal,
        ref,
        schema=Schema(_optional(1, "id", LongType()), _optional(2, "region", StringType())),
    )
    for ids in ([0], [1, 2]):
        created = _append(catalog, principal, ref, created, _rows(ids))
    change(catalog, principal, ref)
    sql = "SELECT * FROM gold.filled ORDER BY id"
    before = _result(tmp_path, _query(session, principal, sql))
    assert set(before["v"].to_pylist()) == {None}
    with pytest.raises(UnsupportedTableError, match="does not have the column `v`"):
        catalog.compact(principal, ref)
    assert _result(tmp_path, _query(session, principal, sql)).equals(before)


_ADDRESS = StructType(
    NestedField(10, "country", StringType(), required=False),
    NestedField(11, "city", StringType(), required=False),
)


def test_a_renamed_field_inside_a_struct_column_fails_closed_until_the_rows_are_written_again(
    session: Session, principal: PrincipalRef, catalog: CatalogService, tmp_path: Path
) -> None:
    """DuckDB matches a struct's fields by name: the old file would read `town` as NULL."""
    ref = _ref("customers")
    created = catalog.create_table(
        principal,
        ref,
        schema=Schema(_optional(1, "id", LongType()), _optional(2, "address", _ADDRESS)),
    )
    city = pa.struct([pa.field("country", pa.string()), pa.field("city", pa.string())])
    town = pa.struct([pa.field("country", pa.string()), pa.field("town", pa.string())])
    old = pa.table(
        {
            "id": pa.array([1], pa.int64()),
            "address": pa.array([{"country": "DE", "city": "Berlin"}], city),
        }
    )
    table = _append(catalog, principal, ref, created, old)
    table = _evolve(
        catalog, principal, ref, table, lambda u: u.rename_column("address.city", "town")
    )
    new = pa.table(
        {
            "id": pa.array([2], pa.int64()),
            "address": pa.array([{"country": "FR", "town": "Paris"}], town),
        }
    )
    table = _append(catalog, principal, ref, table, new)

    refused = _query(session, principal, "SELECT * FROM gold.customers")

    assert refused.status == QueryRunStatus.FAILED
    assert refused.error_message == (
        "'gold.customers' cannot be read: the field `town` of its column `address` was renamed, "
        "moved, or dropped and added again after some of its data files were written, and Lakana "
        "reads the fields inside a nested column by name. Ask the owner of the table to write all "
        "of its rows again (an overwrite), so that every data file has the new layout."
    )
    assert str(tmp_path) not in refused.error_message
    assert ".parquet" not in refused.error_message

    rows = pa.table(
        {
            "id": pa.array([1, 2], pa.int64()),
            "address": pa.array(
                [{"country": "DE", "town": "Berlin"}, {"country": "FR", "town": "Paris"}], town
            ),
        }
    )
    transaction = StaticTable.from_metadata(table.metadata_location).transaction()
    transaction.overwrite(rows)
    catalog.commit_table(
        principal, ref, requirements=transaction._requirements, updates=transaction._updates
    )

    read = _result(tmp_path, _query(session, principal, "SELECT * FROM gold.customers"))
    assert sorted(row["address"]["town"] for row in read.to_pylist()) == ["Berlin", "Paris"]


_NESTED_CHANGES: dict[str, list[tuple[str, ...]]] = {
    "renamed": [("rename", "city", "town")],
    "swapped": [("rename", "city", "x"), ("rename", "country", "city"), ("rename", "x", "country")],
    "added_again": [("delete", "city"), ("add", "city")],
}
"""What happens to the fields `country` and `city` inside a nested column, step by step."""


class _Nested:
    """`gold.places` with an `id` and a nested column `at` of structs, as an Iceberg client has it.

    Parameters
    ----------
    catalog
        The catalog.
    principal
        The acting principal.
    kind
        ``struct``, ``list`` or ``map``: what holds the fields.
    struct
        The fields; `country` and `city` otherwise.
    """

    def __init__(
        self,
        catalog: CatalogService,
        principal: PrincipalRef,
        kind: str,
        struct: StructType = _ADDRESS,
    ) -> None:
        self.catalog, self.principal, self.kind = catalog, principal, kind
        self.ref = _ref("places")
        column: IcebergType = struct
        if kind == "list":
            column = ListType(20, struct, element_required=False)
        if kind == "map":
            column = MapType(20, StringType(), 21, struct, value_required=False)
        fields = Schema(_optional(1, "id", LongType()), _optional(2, "at", column))
        self.table = catalog.create_table(principal, self.ref, schema=fields)
        self.inside = {"struct": "at", "list": "at.element", "map": "at.value"}[kind]

    def rows(
        self, *rows: tuple[int, *tuple[str | None, ...]], spelled: Mapping[str, str] | None = None
    ) -> pa.Table:
        """Build rows of the table's current schema.

        Parameters
        ----------
        *rows
            The id and the values of the nested fields, in the schema's order.
        spelled
            Other names for nested fields, by the name they have.

        Returns
        -------
        pa.Table
            The rows.
        """
        schema = self.table.metadata.schema()
        struct = schema.find_type(self.inside)
        assert isinstance(struct, StructType)
        names = [(spelled or {}).get(field.name, field.name) for field in struct.fields]
        text = schema.model_dump_json()
        for old, new in (spelled or {}).items():
            text = text.replace(f'"name":"{old}"', f'"name":"{new}"')
        data = []
        for number, *values in rows:
            value: object = dict(zip(names, values, strict=True))
            value = {"struct": value, "list": [value], "map": [("k", value)]}[self.kind]
            data.append({"id": number, "at": value})
        named = Schema.model_validate_json(text)
        return pa.Table.from_pylist(data, schema=named.as_arrow())

    def commit(self, change: Callable[[Transaction], object]) -> None:
        """Change the table with pyiceberg and commit it through the catalog.

        Parameters
        ----------
        change
            What to do.
        """
        transaction = StaticTable.from_metadata(self.table.metadata_location).transaction()
        change(transaction)
        self.table = self.catalog.commit_table(
            self.principal,
            self.ref,
            requirements=transaction._requirements,
            updates=transaction._updates,
        )

    def append(self, *rows: tuple[int, *tuple[str | None, ...]]) -> None:
        """Append rows as one file.

        Parameters
        ----------
        *rows
            As for `rows`.
        """
        data = self.rows(*rows)
        self.commit(lambda t: t.append(data))

    def add_duckdb_file(
        self, *rows: tuple[int, *tuple[str | None, ...]], spelled: Mapping[str, str] | None = None
    ) -> None:
        """Add rows as a file that DuckDB writes, which leaves every name as it is.

        Parameters
        ----------
        *rows
            As for `rows`.
        spelled
            As for `rows`.
        """
        data = self.rows(*rows, spelled=spelled)
        names = spelled or {}
        column = self.table.metadata.schema().find_field("at").field_type
        struct = self.table.metadata.schema().find_type(self.inside)
        assert isinstance(struct, StructType)
        inside = "".join(
            f""", "{names.get(field.name, field.name).replace('"', '""')}": {field.field_id}"""
            for field in struct.fields
        )
        if isinstance(column, ListType):
            inside = f", element: {{__duckdb_field_id: {column.element_id}{inside}}}"
        if isinstance(column, MapType):
            value = f"{{__duckdb_field_id: {column.value_id}{inside}}}"
            inside = f", key: {column.key_id}, value: {value}"
        columns = f'{{id: 1, "at": {{__duckdb_field_id: 2{inside}}}}}'
        uri = f"{self.table.metadata.location}/data/{uuid.uuid4()}.parquet"
        path = Path(uri.removeprefix("file://"))
        with duckdb.connect() as connection:
            connection.register("data", data)
            connection.execute(
                f"COPY (SELECT * FROM data) TO '{path}' (FORMAT parquet, FIELD_IDS {columns})"
            )
        file = DataFile.from_args(
            content=DataFileContent.DATA,
            file_path=uri,
            file_format=FileFormat.PARQUET,
            partition=Record(),
            record_count=data.num_rows,
            file_size_in_bytes=path.stat().st_size,
        )

        def added(transaction: Transaction) -> None:
            with transaction.update_snapshot().fast_append() as update:
                update.append_data_file(file)

        self.commit(added)

    def change(self, name: str) -> None:
        """Change the nested fields.

        Parameters
        ----------
        name
            A key of `_NESTED_CHANGES`.
        """
        for step, field, *to in _NESTED_CHANGES[name]:
            path = f"{self.inside}.{field}"
            with_step: dict[str, Callable[[UpdateSchema], object]] = {
                "rename": lambda u, p=path, new=to: u.rename_column(p, new[0]),
                "delete": lambda u, p=path: u.delete_column(p),
                "add": lambda u, f=field: u.add_column(("at", f), StringType()),
            }
            self.table = _evolve(
                self.catalog, self.principal, self.ref, self.table, with_step[step]
            )

    def expire(self, **keep: int) -> None:
        """Run maintenance eight days from now.

        Parameters
        ----------
        **keep
            `keep_days` and `keep_last`; the defaults otherwise.
        """
        later = datetime.now(UTC) + timedelta(days=8)
        self.catalog.maintain(self.principal, self.ref, now=later, **keep)  # ty: ignore[invalid-argument-type]
        self.table = self.catalog.load_table(self.principal, self.ref)

    def merge_manifests(self, number: int) -> None:
        """Append a row in a commit that writes all manifests again as one.

        Parameters
        ----------
        number
            The row's id.
        """
        data = self.rows((number, "FR", "Nice"))

        def merged(transaction: Transaction) -> None:
            transaction.set_properties(
                {
                    "commit.manifest-merge.enabled": "true",
                    "commit.manifest.min-count-to-merge": "2",
                }
            )
            transaction.append(data)

        self.commit(merged)


_NAMES = ["plain", "my-city", "my city", "my.city", "2nd", "a_x2Db", "größe", """q"x'); --"""]
_NAMES += ["co\u2082", "a\U0001f600"]
"""Names of fields inside a nested column; Iceberg's writers replace characters in most."""

_AS_JAVA_WRITES = {"my-city": "my_x2Dcity", "co\u2082": "co_x2082", "a\U0001f600": "a_xD83D_xDE00"}
"""How Iceberg's Java library writes some of them."""


def _named_places(catalog: CatalogService, principal: PrincipalRef, kind: str) -> _Nested:
    """Create the table with a field for each of `_NAMES`, and one row from each kind of writer.

    Parameters
    ----------
    catalog
        The catalog.
    principal
        The acting principal.
    kind
        As for `_Nested`.

    Returns
    -------
    _Nested
        The table: row 1 from pyiceberg, which replaces characters, and row 2 from DuckDB, which
        does not.
    """
    fields = [_optional(30 + n, name, StringType()) for n, name in enumerate(_NAMES)]
    places = _Nested(catalog, principal, kind, StructType(*fields))
    places.append((1, *(f"iceberg {name}" for name in _NAMES)))
    places.add_duckdb_file((2, *(f"duckdb {name}" for name in _NAMES)))
    paths = [Path(path) for path in Path(f"{places.table.metadata.location[7:]}/data").iterdir()]
    names = {column.path_in_schema for path in paths for column in _leaves(path)}
    assert any("my-city" in name for name in names)
    assert any("my_x2Dcity" in name for name in names)
    return places


def _leaves(path: Path) -> list[pq.ColumnChunkMetaData]:
    """List the leaf columns of a file.

    Parameters
    ----------
    path
        The file.

    Returns
    -------
    list
        Their metadata.
    """
    group = pq.read_metadata(path).row_group(0)
    return [group.column(index) for index in range(group.num_columns)]


@pytest.mark.parametrize("kind", ["struct", "list", "map"])
def test_a_field_reads_under_its_own_name_whatever_a_writer_called_it(
    session: Session, principal: PrincipalRef, catalog: CatalogService, tmp_path: Path, kind: str
) -> None:
    places = _named_places(catalog, principal, kind)
    places.add_duckdb_file((3, *(f"java {name}" for name in _NAMES)), spelled=_AS_JAVA_WRITES)
    writers = enumerate(("iceberg", "duckdb", "java"), 1)
    expected = places.rows(*((n, *(f"{one} {name}" for name in _NAMES)) for n, one in writers))
    service = QueryService(session, AllowAllAuthorization())
    preview = submit_preview(session, AllowAllAuthorization(), principal, places.ref)
    run_one(session, preview.id, AllowAllAuthorization())
    session.refresh(preview)
    for run in (_query(session, principal, "SELECT * FROM gold.places"), preview):
        read = _result(tmp_path, run)
        assert read.sort_by("id").to_pylist() == expected.to_pylist()

    first = {"struct": "at", "list": "at[1]", "map": "at['k']"}[kind]
    # One query for all names, because each query starts a process; every part has its own filter.
    parts = []
    for place, name in enumerate(_NAMES):
        quoted, text = name.replace('"', '""'), name.replace("'", "''")
        where = f"""{first}."{quoted}" = 'java {text}'"""
        parts.append(f"SELECT {place} AS place, id FROM gold.places WHERE {where}")
    found = _result(tmp_path, _query(session, principal, " UNION ALL ".join(parts)))
    assert sorted((row["place"], row["id"]) for row in found.to_pylist()) == [
        (place, 3) for place in range(len(_NAMES))
    ]

    write = service.submit_write(
        principal,
        "dev",
        f"""SELECT id, {first}."my-city" AS city FROM gold.places""",
        WriteTarget(table="gold.copied", mode=WriteMode.CREATE),
    )
    run_one(session, write.id, AllowAllAuthorization())
    session.refresh(write)
    assert write.status == QueryRunStatus.SUCCEEDED, write.error_message
    copied = _result(tmp_path, _query(session, principal, "SELECT * FROM gold.copied"))
    assert sorted(copied["city"].to_pylist()) == [
        "duckdb my-city",
        "iceberg my-city",
        "java my-city",
    ]


@pytest.mark.parametrize(
    ("dropped", "in_file", "added"),
    [
        ("a\U0001f600", "a_xD83D_xDE00", "a_xd83d_xde00"),
        ("__xB2", "__xB2", "__XB2"),
        ("my-city", "my_x2Dcity", "my_x2dcity"),
    ],
    ids=["halves", "underscores", "hyphen"],
)
def test_a_new_field_never_reads_a_dropped_one_whose_name_differs_in_case(
    session: Session,
    principal: PrincipalRef,
    catalog: CatalogService,
    tmp_path: Path,
    dropped: str,
    in_file: str,
    added: str,
) -> None:
    struct = StructType(_optional(3, "k", StringType()), _optional(4, dropped, StringType()))
    places = _Nested(catalog, principal, "struct", struct)
    Path(f"{places.table.metadata.location[7:]}/data").mkdir(parents=True, exist_ok=True)
    places.add_duckdb_file((1, "k", "dropped"), spelled={dropped: in_file})
    read = _result(tmp_path, _query(session, principal, "SELECT * FROM gold.places"))
    assert read.to_pylist() == [{"id": 1, "at": {"k": "k", dropped: "dropped"}}]

    def renewed(update: UpdateSchema) -> None:
        update.delete_column(("at", dropped))

    places.table = _evolve(catalog, principal, places.ref, places.table, renewed)
    places.table = _evolve(
        catalog,
        principal,
        places.ref,
        places.table,
        lambda update: update.add_column(("at", added), StringType()),
    )
    RowFilterService(session, AllowAllAuthorization(), catalog).create(
        principal,
        principal=principal.name,
        environment="dev",
        namespace="gold",
        table="places",
        expression="id = 1",
    )
    sql = f"SELECT id FROM gold.places WHERE at.{added} = 'dropped'"
    run = _query(session, principal, sql)
    assert run.status == QueryRunStatus.FAILED
    assert "was renamed, moved, or dropped and added again" in (run.error_message or "")


@pytest.mark.parametrize(("policy", "ids"), [("row_filter", [1]), ("column_mask", [None, None])])
def test_a_read_under_a_policy_gives_a_field_its_own_name(
    session: Session,
    principal: PrincipalRef,
    catalog: CatalogService,
    tmp_path: Path,
    policy: str,
    ids: list[int | None],
) -> None:
    _named_places(catalog, principal, "struct")
    if policy == "row_filter":
        RowFilterService(session, AllowAllAuthorization(), catalog).create(
            principal,
            principal=principal.name,
            environment="dev",
            namespace="gold",
            table="places",
            expression="id = 1",
        )
    else:
        ColumnMaskService(session, AllowAllAuthorization(), catalog).create(
            principal,
            principal=principal.name,
            environment="dev",
            namespace="gold",
            table="places",
            column="id",
            expression="NULL",
        )
    sql = """SELECT id, at."my city" AS city FROM gold.places ORDER BY city DESC"""
    read = _result(tmp_path, _query(session, principal, sql))
    assert read["id"].to_pylist() == ids
    assert read["city"].to_pylist() == ["iceberg my city", "duckdb my city"][: len(ids)]


def test_a_value_gets_the_tables_names_back_at_every_depth() -> None:
    """A renamed field is found in map keys, in lists of lists and in structs inside structs."""

    def named(field_id: int, name: str, field_type: IcebergType) -> NestedField:
        """Build an optional field.

        Parameters
        ----------
        field_id
            Its id.
        name
            Its name.
        field_type
            Its type.

        Returns
        -------
        NestedField
            The field.
        """
        return NestedField(field_id, name, field_type, required=False)

    key = StructType(named(1, "k-1", LongType()))
    value = ListType(2, ListType(3, StructType(named(4, "v 1", LongType()))))
    column = StructType(
        named(5, "m", MapType(6, key, 7, value)), named(8, "s", StructType(named(9, "x.y", key)))
    )
    written = {1: ("k_1",), 4: ("v1", "v_1"), 5: ("m",), 8: ("S", "s2"), 9: ("xy",)}
    rows = [
        "{'m': MAP {{'k_1': 1}: [[{'v1': 2, 'v_1': NULL}, NULL, {'v1': NULL, 'v_1': 3}],"
        " NULL, []]}, 'S': NULL, 's2': {'xy': {'k_1': 4}}}",
        "NULL",
        "{'m': NULL, 'S': NULL, 's2': NULL}",
    ]
    listed = ", ".join(f"({row}::{duckdb_type_of(column, written)})" for row in rows)
    value = restored(column, "c", written)
    with duckdb.connect() as connection:
        given = f"SELECT {value} AS c FROM (VALUES {listed}) t(c)"
        connection.execute(f"SELECT typeof(c), c FROM ({given})")
        read = connection.fetchall()
        own = connection.execute(f"SELECT typeof(NULL::{duckdb_type_of(column)})").fetchone()
    assert {kind for kind, _ in read} == set(own or ())
    assert [row for _, row in read] == [
        {
            "m": {"key": [{"k-1": 1}], "value": [[[{"v 1": 2}, None, {"v 1": 3}], None, []]]},
            "s": {"x.y": {"k-1": 4}},
        },
        None,
        {"m": None, "s": None},
    ]


@pytest.mark.parametrize("asked", ["a", "A", "\u00e4", "\u00c4", "\u0130", "\u212a"])
@pytest.mark.parametrize("written", ["a", "\u00e4", "i", "k"])
def test_duckdb_finds_a_field_by_the_letters_that_footers_folds(
    tmp_path: Path, asked: str, written: str
) -> None:
    path = tmp_path / "f.parquet"
    value = pa.array([{written: 7, "z": 1}])
    column = pa.field("c", value.type, metadata={"PARQUET:field_id": "1"})
    pq.write_table(pa.table([value], schema=pa.schema([column])), path)
    typed = duckdb_type_of(
        StructType(_optional(2, asked, LongType()), _optional(3, "z", LongType()))
    )
    with duckdb.connect() as connection:
        connection.execute(
            f"SET VARIABLE s = MAP {{1: {{name: 'c', type: '{typed}', default_value: NULL}}}}"
        )
        [(read,)] = connection.execute(
            f"SELECT c FROM read_parquet('{path}', schema = getvariable('s'))"
        ).fetchall()
    assert (read[asked] == 7) == (folded(asked) == folded(written))


def test_nested_columns_inside_each_other_keep_values_nulls_and_empty_ones(
    session: Session, principal: PrincipalRef, catalog: CatalogService, tmp_path: Path
) -> None:
    key = StructType(_optional(10, "k", LongType()))
    value = ListType(12, StructType(_optional(13, "v", LongType())), element_required=False)
    deep = StructType(
        _optional(3, "in-ner", StructType(_optional(4, "x-y", LongType()))),
        _optional(5, "same", LongType()),
        _optional(6, "list", ListType(7, LongType(), element_required=False)),
        _optional(8, "m-p", MapType(9, key, 11, value, value_required=False)),
    )
    ref = _ref("deep")
    table = catalog.create_table(
        principal, ref, schema=Schema(_optional(1, "id", LongType()), _optional(2, "d", deep))
    )
    full = {
        "in-ner": {"x-y": 5},
        "same": 6,
        "list": [7, None],
        "m-p": [({"k": 1}, [{"v": 2}, None, {"v": None}]), ({"k": 2}, None)],
    }
    nothing = {"in-ner": None, "same": None, "list": None, "m-p": None}
    rows = pa.Table.from_pylist(
        [
            {"id": 1, "d": full},
            {"id": 2, "d": None},
            {"id": 3, "d": nothing},
            {"id": 4, "d": nothing | {"in-ner": {"x-y": None}, "list": [], "m-p": []}},
        ],
        schema=table.metadata.schema().as_arrow(),
    )
    _append(catalog, principal, ref, table, rows)
    read = _result(tmp_path, _query(session, principal, "SELECT * FROM gold.deep"))
    assert read.sort_by("id").to_pylist() == rows.to_pylist()


def test_two_fields_that_share_a_name_in_the_files_refuse_the_read(
    session: Session, principal: PrincipalRef, catalog: CatalogService, tmp_path: Path
) -> None:
    """Each file is unambiguous, but without regard to case they use one name for both fields."""
    places = _Nested(
        catalog, principal, "struct", StructType(_optional(3, "my-city", StringType()))
    )
    places.append((1, "Berlin"))
    places.table = _evolve(
        catalog,
        principal,
        places.ref,
        places.table,
        lambda u: u.add_column(("at", "my_x2dcity"), StringType()),
    )
    places.add_duckdb_file((2, "Paris", "Lyon"))
    sql = "SELECT * FROM gold.places"
    run = _query(session, principal, sql)
    assert run.status == QueryRunStatus.FAILED
    assert "for more than one field" in (run.error_message or "")
    places.commit(lambda t: t.delete("id = 1"))
    read = _result(tmp_path, _query(session, principal, sql))
    assert read.to_pylist() == [{"id": 2, "at": {"my-city": "Paris", "my_x2dcity": "Lyon"}}]


@pytest.mark.parametrize("kind", ["struct", "list", "map"])
@pytest.mark.parametrize("change", sorted(_NESTED_CHANGES))
def test_a_live_file_with_other_nested_fields_refuses_every_read(
    session: Session, principal: PrincipalRef, catalog: CatalogService, kind: str, change: str
) -> None:
    places = _Nested(catalog, principal, kind)
    places.append((1, "DE", "Berlin"))
    places.change(change)
    for number in range(2, 8):
        places.append((number, "FR", "Paris"))
    places.expire()
    assert len(places.table.metadata.snapshots) == 5

    service = QueryService(session, AllowAllAuthorization())
    runs = [
        service.submit_query(principal, "dev", "SELECT * FROM gold.places"),
        service.submit_query(principal, "dev", "SELECT at FROM gold.places WHERE id = 1"),
        submit_preview(session, AllowAllAuthorization(), principal, places.ref),
        service.submit_write(
            principal,
            "dev",
            "SELECT id, to_json(at) AS at FROM gold.places",
            WriteTarget(table="gold.copied", mode=WriteMode.CREATE),
        ),
    ]
    for run in runs:
        run_one(session, run.id, AllowAllAuthorization())
        session.refresh(run)
        assert run.status == QueryRunStatus.FAILED
        assert "was renamed, moved, or dropped and added again" in (run.error_message or "")


@pytest.mark.parametrize("kind", ["struct", "list", "map"])
@pytest.mark.parametrize("change", sorted(_NESTED_CHANGES))
def test_a_file_that_a_rewritten_manifest_carries_over_keeps_its_own_nested_fields(
    session: Session, principal: PrincipalRef, catalog: CatalogService, kind: str, change: str
) -> None:
    """The manifest then names the newer schema, and the snapshot that added the file is gone."""
    places = _Nested(catalog, principal, kind)
    places.append((1, "DE", "Berlin"))
    places.change(change)
    places.merge_manifests(2)
    sql = "SELECT * FROM gold.places"
    assert "was renamed" in (_query(session, principal, sql).error_message or "")
    places.expire(keep_days=0, keep_last=1)
    assert "was renamed" in (_query(session, principal, sql).error_message or "")


@pytest.mark.parametrize("merge", [False, True])
@pytest.mark.parametrize("kind", ["struct", "list", "map"])
def test_a_table_without_a_file_of_the_older_nested_fields_reads_right(
    session: Session,
    principal: PrincipalRef,
    catalog: CatalogService,
    tmp_path: Path,
    kind: str,
    merge: bool,
) -> None:
    places = _Nested(catalog, principal, kind)
    places.append((1, "DE", "Berlin"))
    places.change("swapped")
    again = places.rows((1, "DE", "Berlin"))
    places.commit(lambda t: t.overwrite(again))
    places.append((2, "FR", "Paris"))
    if merge:
        places.merge_manifests(3)
    places.expire(keep_days=0, keep_last=1)

    first = {"struct": "at", "list": "at[1]", "map": "at['k']"}[kind]
    sql = f"SELECT id, {first}.country AS country, {first}.city AS city FROM gold.places"
    read = _result(tmp_path, _query(session, principal, sql)).to_pylist()
    expected = [(1, "Berlin", "DE"), (2, "Paris", "FR"), (3, "Nice", "FR")][: 3 if merge else 2]
    assert sorted(tuple(row.values()) for row in read) == expected


def test_a_table_reads_again_once_the_older_file_is_deleted_and_not_before(
    session: Session, principal: PrincipalRef, catalog: CatalogService, tmp_path: Path
) -> None:
    places = _Nested(catalog, principal, "struct")
    for number in (1, 2):
        places.append((number, "DE", "Berlin"))
    places.change("renamed")
    places.append((3, "FR", "Paris"))
    sql = "SELECT * FROM gold.places"
    places.commit(lambda t: t.delete("id = 1"))
    assert "was renamed" in (_query(session, principal, sql).error_message or "")
    places.commit(lambda t: t.delete("id = 2"))
    read = _result(tmp_path, _query(session, principal, sql))
    assert read.to_pylist() == [{"id": 3, "at": {"country": "FR", "town": "Paris"}}]


def test_a_struct_whose_fields_never_changed_reads_whole_after_its_column_was_renamed(
    session: Session, principal: PrincipalRef, catalog: CatalogService, tmp_path: Path
) -> None:
    """The column's own rename is a field-id matter; its fields keep their names."""
    ref = _ref("places")
    created = catalog.create_table(
        principal,
        ref,
        schema=Schema(_optional(1, "id", LongType()), _optional(2, "address", _ADDRESS)),
    )
    city = pa.struct([pa.field("country", pa.string()), pa.field("city", pa.string())])
    old = pa.table(
        {
            "id": pa.array([1], pa.int64()),
            "address": pa.array([{"country": "DE", "city": "Berlin"}], city),
        }
    )
    table = _append(catalog, principal, ref, created, old)
    _evolve(catalog, principal, ref, table, lambda u: u.rename_column("address", "home"))

    read = _result(tmp_path, _query(session, principal, "SELECT * FROM gold.places"))

    assert read.to_pylist() == [{"id": 1, "home": {"country": "DE", "city": "Berlin"}}]


@pytest.mark.parametrize(
    "field_type",
    [
        DecimalType(38, 9),
        DecimalType(10, 0),
        TimestamptzType(),
        StructType(
            NestedField(10, "a b", IntegerType(), required=False),
            NestedField(11, 'q"x', StringType(), required=False),
        ),
        ListType(20, MapType(30, StringType(), 31, DoubleType())),
        ListType(
            40, StructType(NestedField(41, "inner list", ListType(42, LongType()), required=False))
        ),
    ],
)
def test_every_duckdb_type_the_map_names_round_trips_through_duckdb(
    field_type: IcebergType,
) -> None:
    """DuckDB reads the rendered type back as the same type, with nothing dropped.

    DuckDB's `::` cast ignores text after a complete type, so a mis-rendered type would be cut
    short without an error; comparing `typeof` with the rendered text shows any such cut.

    Parameters
    ----------
    field_type
        An Iceberg type.
    """
    duckdb_type = duckdb_type_of(field_type)
    assert duckdb_type is not None
    row = duckdb.connect().execute(f"SELECT typeof(NULL::{duckdb_type})").fetchone()
    assert row is not None
    assert row[0].replace(" ", "") == duckdb_type.replace(" ", "")


def _column_gone(table: str, column: str) -> str:
    """Give the text of the refusal of a read whose bound policy's column is gone.

    Parameters
    ----------
    table
        The table's dotted name.
    column
        The policy's column, as written.

    Returns
    -------
    str
        The message.
    """
    return (
        f"`{table}` has a row filter or column mask on a column that was dropped or replaced "
        f"(created for `{column}`); an administrator creates it again for the column it is "
        "meant for, or revokes it"
    )


def _unbind(session: Session, policy_id: uuid.UUID, binding: str) -> None:
    """Make a policy one of an earlier release: not bound to field ids.

    Parameters
    ----------
    session
        Database session.
    policy_id
        The row filter's or column mask's id.
    binding
        The state to store.
    """
    row = session.get(ColumnMask, policy_id) or session.get(RowFilter, policy_id)
    assert row is not None
    row.binding = binding
    row.field_ids = None
    if isinstance(row, ColumnMask):
        row.column_field_id = None
    session.commit()


def _people(catalog: CatalogService, principal: PrincipalRef, name: str) -> tuple[TableRef, str]:
    """Create `gold.<name>` with `id`, `dept`, `ssn` and `email`, holding two rows.

    Parameters
    ----------
    catalog
        The catalog.
    principal
        The acting principal.
    name
        The table's name.

    Returns
    -------
    tuple of TableRef and str
        The table, and the metadata location after the append.
    """
    ref = _ref(name)
    created = catalog.create_table(
        principal,
        ref,
        schema=Schema(
            _optional(1, "id", LongType()),
            _optional(2, "dept", StringType()),
            _optional(3, "ssn", StringType()),
            _optional(4, "email", StringType()),
        ),
    )
    rows = pa.table(
        {
            "id": pa.array([1, 2], pa.int64()),
            "dept": ["a", "b"],
            "ssn": ["111", "222"],
            "email": ["x@example.org", "y@example.org"],
        }
    )
    return ref, _append(catalog, principal, ref, created, rows).metadata_location


def _rename(
    catalog: CatalogService, principal: PrincipalRef, ref: TableRef, *pairs: tuple[str, str]
) -> None:
    """Rename columns one after the other, each as a commit of its own.

    Parameters
    ----------
    catalog
        The catalog.
    principal
        The acting principal.
    ref
        The table.
    *pairs
        Each column's old and new name.
    """
    for old, new in pairs:
        table = catalog.load_table(principal, ref)
        _evolve(catalog, principal, ref, table, lambda u, o=old, n=new: u.rename_column(o, n))


def _mask(
    session: Session, catalog: CatalogService, principal: PrincipalRef, table: str, column: str
) -> uuid.UUID:
    """Mask a column of `gold.<table>` for the admin, with the text `hidden`.

    Parameters
    ----------
    session
        Database session.
    catalog
        The catalog.
    principal
        The acting principal.
    table
        The table.
    column
        The column to mask.

    Returns
    -------
    uuid.UUID
        The mask's id.
    """
    return (
        ColumnMaskService(session, AllowAllAuthorization(), catalog)
        .create(
            principal,
            principal="admin",
            environment="dev",
            namespace="gold",
            table=table,
            column=column,
            expression="'hidden'",
        )
        .id
    )


def _assert_refused(run: QueryRun, message: str) -> None:
    """Assert a run failed with the given refusal and wrote no result.

    Parameters
    ----------
    run
        The finished run.
    message
        The refusal: `_column_gone` or `UNREADABLE_POLICY_MESSAGE`.
    """
    assert run.status == QueryRunStatus.FAILED
    assert run.error_message == message
    assert run.result_location is None


def _filter(
    session: Session, catalog: CatalogService, principal: PrincipalRef, expression: str
) -> uuid.UUID:
    """Filter `gold.staff` for the admin.

    Parameters
    ----------
    session
        Database session.
    catalog
        The catalog.
    principal
        The acting principal.
    expression
        The row filter.

    Returns
    -------
    uuid.UUID
        The filter's id.
    """
    return (
        RowFilterService(session, AllowAllAuthorization(), catalog)
        .create(
            principal,
            principal="admin",
            environment="dev",
            namespace="gold",
            table="staff",
            expression=expression,
        )
        .id
    )


def test_a_mask_follows_its_column_when_another_takes_its_name(
    session: Session, principal: PrincipalRef, catalog: CatalogService, tmp_path: Path
) -> None:
    """`ssn` -> `ssn_old`, `email` -> `ssn`: the mask stays on field 3, now `ssn_old`."""
    ref, _ = _people(catalog, principal, "staff")
    _mask(session, catalog, principal, "staff", "ssn")
    _rename(catalog, principal, ref, ("ssn", "ssn_old"), ("email", "ssn"))

    rows = sorted(
        _result(tmp_path, _query(session, principal, "SELECT * FROM gold.staff")).to_pylist(),
        key=lambda row: row["id"],
    )

    assert [row["ssn_old"] for row in rows] == ["hidden", "hidden"]
    assert [row["ssn"] for row in rows] == ["x@example.org", "y@example.org"]


def test_a_rename_that_touches_no_policy_column_reads_as_before(
    session: Session, principal: PrincipalRef, catalog: CatalogService, tmp_path: Path
) -> None:
    """A mask on `ssn`; `email` -> `email2` leaves it covering the same column."""
    ref, _ = _people(catalog, principal, "staff")
    _mask(session, catalog, principal, "staff", "ssn")
    _rename(catalog, principal, ref, ("email", "email2"))

    read = _result(tmp_path, _query(session, principal, "SELECT * FROM gold.staff"))

    rows = sorted(read.to_pylist(), key=lambda row: row["id"])
    assert [row["ssn"] for row in rows] == ["hidden", "hidden"]
    assert [row["email2"] for row in rows] == ["x@example.org", "y@example.org"]


def test_a_row_filter_follows_its_renamed_column(
    session: Session, principal: PrincipalRef, catalog: CatalogService, tmp_path: Path
) -> None:
    """`dept = 'a'`, `dept` -> `department`: one row, id 1."""
    ref, _ = _people(catalog, principal, "staff")
    _filter(session, catalog, principal, "dept = 'a'")
    _rename(catalog, principal, ref, ("dept", "department"))

    read = _result(tmp_path, _query(session, principal, "SELECT * FROM gold.staff"))

    assert [(row["id"], row["department"]) for row in read.to_pylist()] == [(1, "a")]


def test_a_column_dropped_and_added_again_under_a_policy_name_refuses_the_read(
    session: Session, principal: PrincipalRef, catalog: CatalogService, tmp_path: Path
) -> None:
    """The name `ssn` now belongs to another field id."""
    ref, _ = _people(catalog, principal, "staff")
    _mask(session, catalog, principal, "staff", "ssn")
    table = catalog.load_table(principal, ref)
    table = _evolve(catalog, principal, ref, table, lambda u: u.delete_column("ssn"))
    _evolve(catalog, principal, ref, table, lambda u: u.add_column("ssn", StringType()))

    run = _query(session, principal, "SELECT * FROM gold.staff")

    _assert_refused(run, _column_gone("gold.staff", "ssn"))


def test_a_dropped_masked_column_refuses_the_read(
    session: Session, principal: PrincipalRef, catalog: CatalogService, tmp_path: Path
) -> None:
    """Drop `ssn`: the mask's field is gone, so even a read of `id` alone is refused."""
    ref, _ = _people(catalog, principal, "staff")
    _mask(session, catalog, principal, "staff", "ssn")
    table = catalog.load_table(principal, ref)
    _evolve(catalog, principal, ref, table, lambda u: u.delete_column("ssn"))

    run = _query(session, principal, "SELECT id FROM gold.staff")

    _assert_refused(run, _column_gone("gold.staff", "ssn"))


def test_a_retype_by_replacement_refuses_the_read(
    session: Session, principal: PrincipalRef, catalog: CatalogService, tmp_path: Path
) -> None:
    """A write with `evolve_schema` turns `ssn` from string to long: a new field, refused.

    The mask is bob's, so the admin's write is not refused for a policy of its own.
    """
    bob_id = uuid.uuid4()
    session.add(Principal(id=bob_id, type=PrincipalType.USER, name="bob"))
    session.commit()
    bob = PrincipalRef(id=bob_id, name="bob", type=PrincipalType.USER)
    _people(catalog, principal, "staff")
    ColumnMaskService(session, AllowAllAuthorization(), catalog).create(
        principal,
        principal="bob",
        environment="dev",
        namespace="gold",
        table="staff",
        column="ssn",
        expression="'hidden'",
    )
    write = QueryService(session, AllowAllAuthorization()).submit_write(
        principal,
        "dev",
        "SELECT id, dept, CAST(ssn AS BIGINT) AS ssn, email FROM gold.staff",
        WriteTarget(table="gold.staff", mode=WriteMode.REPLACE, evolve_schema=True),
    )
    run_one(session, write.id, AllowAllAuthorization())
    session.refresh(write)
    assert write.status == QueryRunStatus.SUCCEEDED, write.error_message

    _assert_refused(
        _query(session, bob, "SELECT id FROM gold.staff"), _column_gone("gold.staff", "ssn")
    )


def test_a_column_read_by_a_mask_expression_follows_its_rename(
    session: Session, principal: PrincipalRef, catalog: CatalogService, tmp_path: Path
) -> None:
    """Mask on `ssn` = `dept || '-x'`; `dept` -> `team`: applied with `team`'s values."""
    ref, _ = _people(catalog, principal, "staff")
    ColumnMaskService(session, AllowAllAuthorization(), catalog).create(
        principal,
        principal="admin",
        environment="dev",
        namespace="gold",
        table="staff",
        column="ssn",
        expression="dept || '-x'",
    )
    _rename(catalog, principal, ref, ("dept", "team"))

    read = _result(tmp_path, _query(session, principal, "SELECT * FROM gold.staff"))

    rows = sorted(read.to_pylist(), key=lambda row: row["id"])
    assert [row["ssn"] for row in rows] == ["a-x", "b-x"]


def test_a_policy_created_after_the_rename_reads(
    session: Session, principal: PrincipalRef, catalog: CatalogService, tmp_path: Path
) -> None:
    """The policy records the schema it was written against, so the earlier rename is not its."""
    ref, _ = _people(catalog, principal, "staff")
    _rename(catalog, principal, ref, ("ssn", "ssn_old"), ("email", "ssn"))
    _mask(session, catalog, principal, "staff", "ssn")

    read = _result(tmp_path, _query(session, principal, "SELECT * FROM gold.staff"))

    assert {row["ssn"] for row in read.to_pylist()} == {"hidden"}
    assert {row["ssn_old"] for row in read.to_pylist()} == {"111", "222"}


def test_a_schema_set_back_to_the_one_a_policy_was_written_for_reads_again(
    session: Session, principal: PrincipalRef, catalog: CatalogService, tmp_path: Path
) -> None:
    """A column replaced by a new one of its name refuses the read; the set-back undoes it."""
    ref, _ = _people(catalog, principal, "staff")
    _mask(session, catalog, principal, "staff", "ssn")
    original = catalog.load_table(principal, ref)
    table = _evolve(catalog, principal, ref, original, lambda u: u.delete_column("ssn"))
    table = _evolve(catalog, principal, ref, table, lambda u: u.add_column("ssn", StringType()))
    _assert_refused(
        _query(session, principal, "SELECT * FROM gold.staff"), _column_gone("gold.staff", "ssn")
    )

    first = original.metadata.current_schema_id
    catalog.commit_table(
        principal,
        ref,
        requirements=[],
        updates=[SetCurrentSchemaUpdate(schema_id=first)],
    )

    read = _result(tmp_path, _query(session, principal, "SELECT * FROM gold.staff"))
    assert {row["ssn"] for row in read.to_pylist()} == {"hidden"}


def test_a_schema_set_back_before_the_policys_column_refuses_the_read(
    session: Session, principal: PrincipalRef, catalog: CatalogService, tmp_path: Path
) -> None:
    """Review Focus 2: add `tier`, mask it, set the schema back to one without it: gone."""
    ref, _ = _people(catalog, principal, "staff")
    original = catalog.load_table(principal, ref)
    _evolve(catalog, principal, ref, original, lambda u: u.add_column("tier", StringType()))
    _mask(session, catalog, principal, "staff", "tier")

    catalog.commit_table(
        principal,
        ref,
        requirements=[],
        updates=[SetCurrentSchemaUpdate(schema_id=original.metadata.current_schema_id)],
    )

    _assert_refused(
        _query(session, principal, "SELECT * FROM gold.staff"),
        _column_gone("gold.staff", "tier"),
    )


def test_a_column_renamed_and_renamed_back_reads_as_before(
    session: Session, principal: PrincipalRef, catalog: CatalogService, tmp_path: Path
) -> None:
    """Spec "rename undone": the mask covers `ssn` again."""
    ref, _ = _people(catalog, principal, "staff")
    _mask(session, catalog, principal, "staff", "ssn")
    _rename(catalog, principal, ref, ("ssn", "x"), ("x", "ssn"))

    read = _result(tmp_path, _query(session, principal, "SELECT * FROM gold.staff"))

    assert {row["ssn"] for row in read.to_pylist()} == {"hidden"}


@pytest.mark.parametrize("binding", ["pending", "unbound", BY_NAME])
def test_a_mask_not_bound_to_a_field_refuses_until_it_is_replaced(
    session: Session,
    principal: PrincipalRef,
    catalog: CatalogService,
    tmp_path: Path,
    binding: str,
) -> None:
    """A mask of an earlier release that a restored table brought back is never read by name."""
    _people(catalog, principal, "staff")
    stale = _mask(session, catalog, principal, "staff", "ssn")
    _unbind(session, stale, binding)
    everything = "SELECT * FROM gold.staff"

    _assert_refused(_query(session, principal, everything), UNREADABLE_POLICY_MESSAGE)
    _mask(session, catalog, principal, "staff", "ssn")
    # The old mask is still in force, so the read is still refused.
    _assert_refused(_query(session, principal, everything), UNREADABLE_POLICY_MESSAGE)
    ColumnMaskService(session, AllowAllAuthorization(), catalog).revoke(principal, stale)

    read = _result(tmp_path, _query(session, principal, everything))
    assert {row["ssn"] for row in read.to_pylist()} == {"hidden"}


def test_the_policy_is_resolved_against_the_fields_the_read_projects(
    session: Session,
    principal: PrincipalRef,
    catalog: CatalogService,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review Focus 5: the projected fields and the same metadata's current schema reach it."""
    ref, _ = _people(catalog, principal, "staff")
    _mask(session, catalog, principal, "staff", "ssn")
    _rename(catalog, principal, ref, ("dept", "team"))
    schemas: list[PolicySchema | None] = []
    projected: list[tuple[NestedField, ...]] = []
    real_resolve = PolicyResolver.resolve
    real_read_fields = pipeline_module.read_fields

    def resolve(self: PolicyResolver, *args: object, **kwargs: object) -> ResolvedPolicy:
        schema = kwargs.get("schema")
        assert schema is None or isinstance(schema, PolicySchema)
        schemas.append(schema)
        return real_resolve(self, *args, **kwargs)  # ty: ignore[invalid-argument-type]

    def read_fields(table: str, fields: list[NestedField]) -> object:
        projected.append(tuple(fields))
        return real_read_fields(table, fields)

    monkeypatch.setattr(PolicyResolver, "resolve", resolve)
    monkeypatch.setattr(pipeline_module, "read_fields", read_fields)

    _result(tmp_path, _query(session, principal, "SELECT * FROM gold.staff"))

    [schema] = schemas
    assert schema is not None
    assert schema.read == projected[0]
    assert schema.current == tuple(catalog.load_table(principal, ref).metadata.schema().fields)
    assert [field.name for field in schema.read] == ["id", "team", "ssn", "email"]


def test_a_policy_of_another_reader_does_not_refuse_this_reader(
    session: Session, principal: PrincipalRef, catalog: CatalogService, tmp_path: Path
) -> None:
    """Only a policy that applies to the reader can make the read stale."""
    session.add(Principal(id=uuid.uuid4(), type=PrincipalType.USER, name="bob"))
    session.commit()
    ref, _ = _people(catalog, principal, "staff")
    ColumnMaskService(session, AllowAllAuthorization(), catalog).create(
        principal,
        principal="bob",
        environment="dev",
        namespace="gold",
        table="staff",
        column="ssn",
        expression="'hidden'",
    )
    _rename(catalog, principal, ref, ("ssn", "ssn_old"), ("email", "ssn"))

    read = _result(tmp_path, _query(session, principal, "SELECT * FROM gold.staff"))

    assert {row["ssn"] for row in read.to_pylist()} == {"x@example.org", "y@example.org"}


def test_a_read_of_an_external_table_is_not_affected_by_the_rule(
    session: Session, principal: PrincipalRef, catalog: CatalogService, tmp_path: Path
) -> None:
    """Raw files have no field ids; a mask binds by name and the files are read by name."""
    catalog.create_namespace(principal, "dev", NamespacePath.from_parts(["raw"]))
    (tmp_path / "raw" / "events").mkdir(parents=True)
    pq.write_table(
        pa.table({"id": [1], "tier": ["gold"]}), tmp_path / "raw" / "events" / "a.parquet"
    )
    catalog.create_external_table(
        principal,
        TableRef(environment="dev", namespace=NamespacePath.from_parts(["raw"]), name="events"),
        location_pattern="raw/events/*.parquet",
        format="parquet",
    )
    ColumnMaskService(session, AllowAllAuthorization(), catalog).create(
        principal,
        principal="admin",
        environment="dev",
        namespace="raw",
        table="events",
        column="tier",
        expression="'hidden'",
    )

    read = _result(tmp_path, _query(session, principal, "SELECT * FROM raw.events"))

    assert read.to_pylist() == [{"id": 1, "tier": "hidden"}]


@pytest.mark.parametrize("order", ["listed", "reversed"])
def test_an_external_table_whose_files_lack_a_declared_column_fails_under_a_row_filter(
    monkeypatch: pytest.MonkeyPatch,
    session: Session,
    principal: PrincipalRef,
    catalog: CatalogService,
    tmp_path: Path,
    order: str,
) -> None:
    """The first file has `tier` (the schema is inferred from it), the second lacks it.

    The read fails with the raw-zone text in either order of the files, and shows nothing.
    """
    catalog.create_namespace(principal, "dev", NamespacePath.from_parts(["raw"]))
    directory = tmp_path / "raw" / "events"
    directory.mkdir(parents=True)
    pq.write_table(pa.table({"id": [1], "tier": ["gold"]}), directory / "a-with-tier.parquet")
    pq.write_table(pa.table({"id": [2]}), directory / "b-without-tier.parquet")
    catalog.create_external_table(
        principal,
        TableRef(environment="dev", namespace=NamespacePath.from_parts(["raw"]), name="events"),
        location_pattern="raw/events/*.parquet",
        format="parquet",
    )
    RowFilterService(session, AllowAllAuthorization(), catalog).create(
        principal,
        principal="admin",
        environment="dev",
        namespace="raw",
        table="events",
        expression="tier = 'gold'",
    )
    seen: list[list[str]] = []
    real = FsspecStorage.list

    def listing(self: FsspecStorage, prefix: str) -> list[str]:
        files = list(real(self, prefix))
        seen.append(files)
        return list(reversed(files)) if order == "reversed" else files

    monkeypatch.setattr(FsspecStorage, "list", listing)

    run = _query(session, principal, "SELECT * FROM raw.events")

    assert run.status == QueryRunStatus.FAILED
    assert run.error_message is not None
    assert run.error_message.startswith("The data files of `raw.events` do not all have the column")
    assert "`tier`" in run.error_message
    assert run.result_location is None
    first = [name for name in seen[0] if name.endswith(".parquet")]
    assert len(first) == 2


@pytest.mark.parametrize(
    "corrupt", [{"field_ids": []}, {"column_field_id": None}, {"binding": "names2"}]
)
def test_a_corrupt_bound_policy_names_itself_unreadable(
    session: Session,
    principal: PrincipalRef,
    catalog: CatalogService,
    tmp_path: Path,
    corrupt: dict[str, object],
) -> None:
    """A bound mask whose stored binding cannot be read: the reader is told so, nothing shown."""
    _people(catalog, principal, "staff")
    mask = session.get(ColumnMask, _mask(session, catalog, principal, "staff", "ssn"))
    assert mask is not None
    for key, value in corrupt.items():
        setattr(mask, key, value)
    session.commit()

    _assert_refused(
        _query(session, principal, "SELECT id FROM gold.staff"), UNREADABLE_POLICY_MESSAGE
    )
