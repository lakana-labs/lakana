"""Every write keeps the values of all fields inside a nested column."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from unittest import mock

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from core_test_helpers import _config
from pyiceberg.io.pyarrow import PyArrowFileIO, schema_to_pyarrow
from pyiceberg.schema import Schema
from pyiceberg.table import StaticTable, Transaction
from pyiceberg.table.update.schema import UpdateSchema
from pyiceberg.types import (
    BooleanType,
    IcebergType,
    IntegerType,
    ListType,
    LongType,
    MapType,
    NestedField,
    StringType,
    StructType,
)

from lakana_core.auth import PrincipalRef
from lakana_core.catalog.datafiles import list_data_files
from lakana_core.catalog.history import (
    HistoryPlan,
    StagedHistory,
    read_open_versions,
    stage_history,
)
from lakana_core.catalog.keep_values import refuse_same_names
from lakana_core.catalog.service import CatalogService, LoadedTable
from lakana_core.catalog.writes import DataFileWriter
from lakana_core.errors import UnsupportedTableError, ValidationError
from lakana_core.identifiers import NamespacePath, TableRef

_REF = TableRef(environment="dev", namespace=NamespacePath.from_parts(["gold"]), name="places")


def _struct(name: str, field_type: IcebergType | None = None) -> StructType:
    """Build a struct with one field; its id is assigned when the table is created.

    Parameters
    ----------
    name
        The field's name.
    field_type
        Its type, text when not given.

    Returns
    -------
    StructType
        The type.
    """
    return StructType(NestedField(0, name, field_type or StringType(), required=False))


def _list(element: IcebergType) -> ListType:
    """Build a list.

    Parameters
    ----------
    element
        The type of its elements.

    Returns
    -------
    ListType
        The type.
    """
    return ListType(0, element, element_required=False)


def _map(key: IcebergType, value: IcebergType) -> MapType:
    """Build a map.

    Parameters
    ----------
    key
        The type of its keys.
    value
        The type of its values.

    Returns
    -------
    MapType
        The type.
    """
    return MapType(0, key, 0, value, value_required=False)


_CITY = _struct("my-city")
_TEXT = StringType()
_SHAPES: dict[str, IcebergType] = {
    "struct": _CITY,
    "list of structs": _list(_CITY),
    "map to structs": _map(_TEXT, _CITY),
    "map from structs to structs": _map(_CITY, _struct("b")),
    "list in a struct in a list": _list(_struct("b", _list(_CITY))),
    "list of lists": _list(_list(_CITY)),
    "list of maps": _list(_map(_TEXT, _CITY)),
    "map to lists": _map(_TEXT, _list(_CITY)),
    "map from structs": _map(_CITY, _TEXT),
    "list of lists in a struct": _struct("b", _list(_list(_CITY))),
    "struct in a struct in a list of lists": _list(_list(_struct("b", _CITY))),
}


def _value(field_type: IcebergType, text: str = "-") -> object:
    """Make a value in which every field of a struct that holds text holds `x`.

    Parameters
    ----------
    field_type
        Its type.
    text
        What a text outside a struct is.

    Returns
    -------
    object
        The value, as pyarrow takes it.
    """
    if isinstance(field_type, StructType):
        return {field.name: _value(field.field_type, "x") for field in field_type.fields}
    if isinstance(field_type, ListType):
        return [_value(field_type.element_type)]
    if isinstance(field_type, MapType):
        return [(_value(field_type.key_type), _value(field_type.value_type))]
    return text


class _Table:
    """`gold.places` with a number `id`, a nested column `c` and a number `n`.

    Parameters
    ----------
    catalog
        The catalog.
    principal
        The acting principal.
    column
        The type of `c`.
    """

    def __init__(
        self, catalog: CatalogService, principal: PrincipalRef, column: IcebergType
    ) -> None:
        self.catalog, self.principal = catalog, principal
        catalog.create_table(
            principal,
            _REF,
            schema=Schema(
                NestedField(1, "id", LongType(), required=False),
                NestedField(2, "c", column, required=False),
                NestedField(3, "n", LongType(), required=False),
            ),
        )

    def loaded(self) -> LoadedTable:
        """Load the table.

        Returns
        -------
        LoadedTable
            The table as it is now.
        """
        return self.catalog.load_table(self.principal, _REF)

    def rows(self, *ids: int, n: int = 0) -> pa.Table:
        """Build rows with the same nested value.

        Parameters
        ----------
        *ids
            Their ids.
        n
            Their `n`.

        Returns
        -------
        pa.Table
            The rows, in the table's schema.
        """
        schema = self.loaded().metadata.schema()
        value = _value(schema.find_field("c").field_type)
        return pa.Table.from_pylist(
            [{"id": one, "c": value, "n": n} for one in ids],
            schema=schema_to_pyarrow(schema, include_field_ids=False),
        )

    def append(self, *ids: int) -> None:
        """Append such rows.

        Parameters
        ----------
        *ids
            Their ids.
        """
        self.catalog.append(self.principal, _REF, self.rows(*ids))

    def merge(self, *ids: int) -> None:
        """Merge such rows by `id`, with another `n`.

        Parameters
        ----------
        *ids
            Their ids.
        """
        self.catalog.merge(self.principal, _REF, self.rows(*ids, n=1), key=["id"])

    def rename(self, path: str, name: str) -> None:
        """Rename a nested field, as an Iceberg client does.

        Parameters
        ----------
        path
            The field.
        name
            Its new name.
        """
        self.change(lambda update: update.rename_column(path, name))

    def change(self, change: Callable[[UpdateSchema], object]) -> None:
        """Change the schema, as an Iceberg client does.

        Parameters
        ----------
        change
            What to do to it.
        """
        transaction = StaticTable.from_metadata(self.loaded().metadata_location).transaction()
        with transaction.update_schema() as update:
            change(update)
        self.catalog.commit_table(
            self.principal,
            _REF,
            requirements=transaction._requirements,
            updates=transaction._updates,
        )

    def staged(self, *ids: int) -> Transaction:
        """Write rows as an Iceberg client does, without the commit.

        Parameters
        ----------
        *ids
            Their ids.

        Returns
        -------
        Transaction
            What `commit` takes.
        """
        transaction = StaticTable.from_metadata(self.loaded().metadata_location).transaction()
        transaction.append(self.bare(*ids))
        return transaction

    def bare(self, *ids: int) -> pa.Table:
        """Build rows that have an id and nothing else.

        Parameters
        ----------
        *ids
            Their ids.

        Returns
        -------
        pa.Table
            The rows, in the table's schema.
        """
        schema = schema_to_pyarrow(self.loaded().metadata.schema(), include_field_ids=False)
        return pa.Table.from_pylist([{"id": one} for one in ids], schema=schema)

    def commit(self, staged: Transaction) -> None:
        """Commit what `staged` wrote.

        Parameters
        ----------
        staged
            The transaction.
        """
        self.catalog.commit_table(
            self.principal, _REF, requirements=staged._requirements, updates=staged._updates
        )

    def paths(self) -> list[Path]:
        """List the live data files.

        Returns
        -------
        list of Path
            Their places on disk.
        """
        files = list_data_files(self.loaded().metadata, PyArrowFileIO())
        return sorted(Path(file.removeprefix("file://")) for file in files)

    def stored(self) -> dict[int, str]:
        """Read `c` from the live data files, as they are.

        Returns
        -------
        dict
            The value of each id, in Python's notation.
        """
        rows = [row for path in self.paths() for row in pq.read_table(path).to_pylist()]
        return {row["id"]: str(row["c"]) for row in rows}


@pytest.fixture
def make(catalog: CatalogService, principal: PrincipalRef, tmp_path: Path) -> mock.Mock:
    """Provide what creates `gold.places` with a given nested column.

    Parameters
    ----------
    catalog
        The catalog.
    principal
        The acting principal.
    tmp_path
        The storage root.

    Returns
    -------
    Callable
        Takes the type of `c`, gives the `_Table`.
    """
    catalog.create_environment(principal, name="dev", storage=_config(tmp_path))
    return mock.Mock(side_effect=lambda column: _Table(catalog, principal, column))


def _stage_history(table: LoadedTable, opened: pa.Table) -> StagedHistory:
    """Stage a history write that only opens versions.

    Parameters
    ----------
    table
        The table.
    opened
        The rows of the versions.

    Returns
    -------
    StagedHistory
        What to commit.
    """
    none = opened.slice(0, 0)
    return stage_history(
        table.metadata,
        table.metadata_location,
        PyArrowFileIO(),
        HistoryPlan(closed=none, opened=opened, closed_missing=0, filled=none),
        table="gold.places",
        environment="dev",
    )


@pytest.mark.parametrize("shape", _SHAPES)
def test_an_append_and_a_merge_keep_every_value(make: mock.Mock, shape: str) -> None:
    table = make(_SHAPES[shape])
    table.append(1, 2)
    table.merge(2, 3)
    stored = table.stored()
    assert sorted(stored) == [1, 2, 3]
    assert all("'x'" in value for value in stored.values())


@pytest.mark.parametrize("shape", _SHAPES)
def test_a_history_write_keeps_every_value(make: mock.Mock, shape: str) -> None:
    table = make(_SHAPES[shape])
    staged = _stage_history(table.loaded(), table.rows(1))
    table.catalog.commit_table(
        table.principal, _REF, requirements=staged.requirements, updates=staged.updates
    )
    assert "'x'" in table.stored()[1]


def test_a_merge_copies_rows_of_a_file_with_an_earlier_name(make: mock.Mock) -> None:
    table = make(_list(_list(_struct("city"))))
    table.append(1, 2)
    table.rename("c.element.element.city", "town")
    table.merge(2)
    assert table.stored() == dict.fromkeys((1, 2), "[[{'town': 'x'}]]")


def test_a_merge_copies_rows_when_the_renamed_field_is_found_by_id(make: mock.Mock) -> None:
    around = StructType(
        NestedField(0, "city", StringType(), required=False),
        NestedField(0, "b", _list(_list(_struct("d"))), required=False),
    )
    table = make(around)
    table.append(1, 2)
    table.rename("c.city", "town")
    table.rename("c.b", "e")
    table.merge(2)
    assert table.stored() == dict.fromkeys((1, 2), "{'town': 'x', 'e': [[{'d': 'x'}]]}")


@pytest.mark.parametrize(
    ("before", "now", "in_file"),
    [("my-city", "my_x2Dcity", "my-city"), ("co\u2082", "co\u2082", "co_x2082")],
    ids=["as_it_is", "as_java_writes_it"],
)
def test_a_merge_copies_rows_of_a_file_with_another_spelling(
    make: mock.Mock, before: str, now: str, in_file: str
) -> None:
    table = make(_list(_list(_struct(before))))
    if now != before:
        table.rename(f"c.element.element.{before}", now)
    table.append(1)
    [path] = table.paths()
    ids = pq.read_schema(path)
    inner = ids.field("c").type.value_type.value_type.field(0).with_name(in_file)
    element = ids.field("c").type.value_field
    lists = pa.list_(
        element.with_type(pa.list_(element.type.value_field.with_type(pa.struct([inner]))))
    )
    schema = ids.set(1, ids.field("c").with_type(lists))
    rows = [{"id": 1, "c": [[{in_file: "x"}]], "n": 0}]
    pq.write_table(pa.Table.from_pylist(rows, schema=schema), path)
    assert table.stored() == {1: f"[[{{'{in_file}': 'x'}}]]"}
    table.merge(1)
    [value] = table.stored().values()
    assert "'x'" in value


def _field(field_id: int, name: str, kind: pa.DataType | list[pa.Field]) -> pa.Field:
    """Build a field of a data file.

    Parameters
    ----------
    field_id
        Its id.
    name
        Its name.
    kind
        Its type; for a struct, its fields.

    Returns
    -------
    pa.Field
        The field.
    """
    return pa.field(
        name,
        pa.struct(kind) if isinstance(kind, list) else kind,
        metadata={"PARQUET:field_id": str(field_id)},
    )


_ID, _N = _field(1, "id", pa.int64()), _field(3, "n", pa.int64())
_X, _Y = (_field(number, "a", pa.string()) for number in (6, 7))
_ELSEWHERE = {
    "a column inside a struct, another one with its name": (
        [
            _ID,
            _field(2, "c", [_field(4, "x", [_X]), _field(5, "y", [_Y]), _N]),
            _field(8, "n", pa.int64()),
        ],
        "n",
    ),
    "a column inside a struct": (
        [_ID, _field(2, "c", [_field(4, "x", [_X]), _field(5, "y", [_Y]), _N])],
        "n",
    ),
    "a nested field as a column": (
        [_ID, _field(2, "c", [_field(4, "x", [_field(99, "b", pa.string())])]), _N, _X],
        "c",
    ),
    "two nested fields in the place of each other": (
        [_ID, _field(2, "c", [_field(4, "x", [_Y]), _field(5, "y", [_X])]), _N],
        "c",
    ),
}
_TWICE = {
    "in a struct": [_ID, _field(2, "c", [_field(4, "x", [_X, _X.with_name("b")])]), _N],
    "as columns": [_ID, _N, _N.with_name("m")],
    "as a column and in a struct": [_ID, _field(2, "c", [_field(4, "x", [_X, _N])]), _N],
}


def _pair(make: mock.Mock) -> _Table:
    """Create a table with two structs that both have a field `a`.

    Parameters
    ----------
    make
        The fixture.

    Returns
    -------
    _Table
        The table: `c` holds the structs `x` and `y`; one more column of numbers is `salary`.
    """
    pair = [NestedField(0, name, _struct("a"), required=False) for name in ("x", "y")]
    table = make(StructType(*pair))
    table.change(lambda update: update.add_column("salary", LongType()))
    return table


def _refused_merge(make: mock.Mock, fields: list[pa.Field]) -> str:
    """Merge into a table whose only file has other fields, and see that nothing changes.

    Parameters
    ----------
    make
        The fixture.
    fields
        The columns of the file.

    Returns
    -------
    str
        The message of the refusal.
    """
    table = _pair(make)
    table.append(1, 2)
    [path] = table.paths()
    pq.write_table(
        pa.Table.from_pylist([{"id": 1, "n": 5_000}, {"id": 2}], schema=pa.schema(fields)), path
    )
    before = table.loaded().metadata.current_snapshot_id
    with pytest.raises(UnsupportedTableError) as caught:
        table.merge(2)
    assert table.loaded().metadata.current_snapshot_id == before
    assert table.paths() == [path]
    return str(caught.value)


@pytest.mark.parametrize("case", _ELSEWHERE)
def test_a_merge_does_not_copy_rows_of_a_file_with_a_field_elsewhere(
    make: mock.Mock, case: str
) -> None:
    fields, column = _ELSEWHERE[case]
    message = _refused_merge(make, fields)
    assert "a data file of 'gold.places'" in message
    assert f"column `{column}`" in message


@pytest.mark.parametrize("case", _TWICE)
def test_a_merge_does_not_copy_rows_of_a_file_that_uses_an_id_twice(
    make: mock.Mock, case: str
) -> None:
    message = _refused_merge(make, _TWICE[case])
    assert "a data file of 'gold.places' uses one field id for two fields" in message


@pytest.mark.parametrize("shape", _SHAPES)
def test_a_compaction_keeps_every_value(make: mock.Mock, shape: str) -> None:
    table = make(_SHAPES[shape])
    table.append(1, 2)
    table.append(3)
    before = table.stored()
    table.catalog.compact(table.principal, _REF)
    assert len(table.paths()) == 1
    assert table.stored() == before


def test_a_compaction_gives_a_field_its_present_name(make: mock.Mock) -> None:
    table = make(_list(_list(_struct("city"))))
    table.append(1)
    table.rename("c.element.element.city", "my-town")
    table.append(2)
    table.catalog.compact(table.principal, _REF)
    assert table.stored() == dict.fromkeys((1, 2), "[[{'my_x2Dtown': 'x'}]]")


@pytest.mark.parametrize("fields", [*(one for one, _ in _ELSEWHERE.values()), *_TWICE.values()])
def test_a_compaction_refuses_a_file_with_a_field_elsewhere_before_it_writes(
    make: mock.Mock, fields: list[pa.Field]
) -> None:
    table = _pair(make)
    table.append(1, 2)
    [path] = table.paths()
    table.append(3)
    pq.write_table(pa.Table.from_pylist([{"id": 1}, {"id": 2}], schema=pa.schema(fields)), path)
    before = table.loaded().metadata.current_snapshot_id
    with (
        mock.patch.object(DataFileWriter, "write", side_effect=AssertionError),
        pytest.raises(UnsupportedTableError, match="Nothing was written: a data file of"),
    ):
        table.catalog.compact(table.principal, _REF)
    assert table.loaded().metadata.current_snapshot_id == before


def test_a_compaction_refuses_two_fields_with_one_name_before_it_reads(make: mock.Mock) -> None:
    table = make(_struct("a"))
    table.append(1)
    table.append(2)
    for name in ("x-y", "x_x2Dy"):
        table.change(lambda update, name=name: update.add_column(("c", name), LongType()))
    with (
        mock.patch("lakana_core.catalog.service.files_in_order", side_effect=AssertionError),
        pytest.raises(ValidationError, match="would get the same name in a data file"),
    ):
        table.catalog.compact(table.principal, _REF)


def test_a_history_write_names_the_table_of_such_a_file(make: mock.Mock) -> None:
    table = make(_struct("a"))
    table.change(lambda update: update.add_column("is_current", BooleanType()))
    current = table.bare(1).set_column(3, "is_current", pa.array([True]))
    table.catalog.append(table.principal, _REF, current)
    [path] = table.paths()
    fields = [_ID, _field(2, "c", [_field(4, "a", pa.string()), _N])]
    fields.append(_field(5, "is_current", pa.bool_()))
    rows = pa.Table.from_pylist([{"id": 1, "is_current": True}], schema=pa.schema(fields))
    pq.write_table(rows, path)
    with pytest.raises(UnsupportedTableError, match="has the column `n`") as caught:
        read_open_versions(
            table.loaded().metadata,
            PyArrowFileIO(),
            max_rows=None,
            max_bytes=None,
            table="gold.places",
            holder="server",
        )
    assert "a data file of 'gold.places'" in str(caught.value)


@pytest.mark.parametrize("fields", [*(one for one, _ in _ELSEWHERE.values()), *_TWICE.values()])
def test_a_client_cannot_commit_a_file_with_a_field_elsewhere(
    make: mock.Mock, tmp_path: Path, fields: list[pa.Field]
) -> None:
    table = _pair(make)
    staged = table.staged(1)
    [path] = tmp_path.rglob("*.parquet")
    pq.write_table(pa.Table.from_pylist([{"id": 1}], schema=pa.schema(fields)), path)
    with pytest.raises(ValidationError, match="do not match the snapshot's schema"):
        table.commit(staged)
    assert table.paths() == []


def test_a_field_of_a_column_that_is_in_a_struct_of_the_file_alone_refuses_the_commit(
    make: mock.Mock, tmp_path: Path
) -> None:
    """The table has no nested column, so no schema of it says where a nested field is."""
    table = make(LongType())
    staged = table.staged(1)
    [path] = tmp_path.rglob("*.parquet")
    schema = pa.schema([_ID, _field(99, "s", [_N])])
    pq.write_table(pa.Table.from_pylist([{"id": 1}], schema=schema), path)
    with pytest.raises(ValidationError, match="do not match the snapshot's schema"):
        table.commit(staged)


_CHANGES: dict[str, Callable[[UpdateSchema], object]] = {
    "rename a column": lambda update: update.rename_column("n", "m"),
    "rename the struct": lambda update: update.rename_column("c", "d"),
    "drop a column": lambda update: update.delete_column("n"),
    "drop the struct": lambda update: update.delete_column("c"),
    "drop a nested field": lambda update: update.delete_column(("c", "small")),
    "drop a nested struct": lambda update: update.delete_column(("c", "y")),
    "add a column with the name of a nested field": lambda update: update.add_column(
        "a", LongType()
    ),
    "add a nested field with the name of a column": lambda update: update.add_column(
        ("c", "n"), LongType()
    ),
    "add a nested struct": lambda update: update.add_column(("c", "z"), _struct("a")),
    "reorder columns": lambda update: update.move_first("n"),
    "reorder nested fields": lambda update: update.move_first(("c", "y")),
    "widen a column": lambda update: update.update_column("small", LongType()),
    "widen a nested field": lambda update: update.update_column(("c", "small"), LongType()),
}


@pytest.mark.parametrize("prepared", ["before", "after"])
@pytest.mark.parametrize("change", _CHANGES)
def test_a_client_commits_a_file_after_an_ordinary_change_of_the_schema(
    make: mock.Mock, change: str, prepared: str
) -> None:
    """Also one that it wrote before the change; a merge then copies a row of it."""
    table = _pair(make)
    table.change(
        lambda update: update.add_column("small", IntegerType()).add_column(
            ("c", "small"), IntegerType()
        )
    )
    staged = table.staged(1, 2) if prepared == "before" else None
    table.change(_CHANGES[change])
    table.commit(staged or table.staged(1, 2))
    [path] = table.paths()
    new = table.bare(2)
    salary = new.schema.get_field_index("salary")
    new = new.set_column(salary, "salary", pa.array([1], pa.int64()))
    table.catalog.merge(table.principal, _REF, new, key=["id"])
    assert path not in table.paths()


@pytest.mark.parametrize(
    ("names", "refused"),
    [
        (("a-b", "A_x2Db"), True),
        (("a-b", "A-b"), True),
        (("a", "A"), False),
        (("\u00e4-b", "\u00c4-b"), False),
    ],
    ids=["one_replaced", "both_replaced", "none_replaced", "letters_beyond_a_to_z"],
)
@pytest.mark.parametrize("place", ["columns", "inside"])
def test_names_that_differ_in_case_once_they_are_replaced(
    names: tuple[str, str], refused: bool, place: str
) -> None:
    """Columns are read by their id, so they may."""
    fields = [NestedField(n, name, LongType(), required=False) for n, name in enumerate(names, 2)]
    if place == "columns":
        refuse_same_names(Schema(*fields))
        return
    schema = Schema(NestedField(1, "c", _list(StructType(*fields)), required=False))
    if refused:
        with pytest.raises(ValidationError, match=f"`{names[0]}` and `{names[1]}` would get"):
            refuse_same_names(schema)
    else:
        refuse_same_names(schema)


def test_two_names_that_are_one_in_a_file_are_refused(make: mock.Mock, tmp_path: Path) -> None:
    names = ("a-b", "a_x2Db")
    table = make(
        StructType(*(NestedField(0, name, StringType(), required=False) for name in names))
    )
    with pytest.raises(ValidationError, match="would get the same name in a data file"):
        table.append(1)
    with pytest.raises(ValidationError, match="would get the same name in a data file"):
        table.merge(1)
    loaded, rows = table.loaded(), table.rows(1)
    writer = DataFileWriter(loaded.metadata, PyArrowFileIO(), max_rows=None)
    with pytest.raises(ValidationError, match="would get the same name in a data file"):
        writer.write(rows.to_batches())
    with pytest.raises(ValidationError, match="would get the same name in a data file"):
        _stage_history(loaded, rows)
    assert list(tmp_path.rglob("*.parquet")) == []
