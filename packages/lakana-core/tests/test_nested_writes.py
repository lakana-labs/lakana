"""Which writes would lose values inside a nested column, and that they are refused."""

from __future__ import annotations

from pathlib import Path
from unittest import mock

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from core_test_helpers import _config
from pyiceberg.io.pyarrow import PyArrowFileIO, schema_to_pyarrow
from pyiceberg.schema import Schema
from pyiceberg.table import StaticTable
from pyiceberg.types import (
    IcebergType,
    ListType,
    LongType,
    MapType,
    NestedField,
    StringType,
    StructType,
)

from lakana_core.auth import PrincipalRef
from lakana_core.catalog.datafiles import list_data_files
from lakana_core.catalog.history import HistoryPlan, stage_history
from lakana_core.catalog.nested_writes import refuse_lost_names
from lakana_core.catalog.service import CatalogService, LoadedTable
from lakana_core.catalog.writes import DataFileWriter
from lakana_core.errors import ValidationError
from lakana_core.identifiers import NamespacePath, TableRef

_REF = TableRef(environment="dev", namespace=NamespacePath.from_parts(["gold"]), name="places")
_LOST = "`my-city` inside column `c` would be lost.*for example to `my_city`"
_COPIES = "copies rows of 'gold.places'.*`c` could be lost"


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
_KEPT: dict[str, IcebergType] = {
    "struct": _CITY,
    "list of structs": _list(_CITY),
    "map to structs": _map(_TEXT, _CITY),
    "map from structs to structs": _map(_CITY, _struct("b")),
    "list in a struct in a list": _list(_struct("b", _list(_CITY))),
    "list of lists, plain name": _list(_list(_struct("my_city"))),
}
_LOSING: dict[str, IcebergType] = {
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
        transaction = StaticTable.from_metadata(self.loaded().metadata_location).transaction()
        with transaction.update_schema() as update:
            update.rename_column(path, name)
        self.catalog.commit_table(
            self.principal,
            _REF,
            requirements=transaction._requirements,
            updates=transaction._updates,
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


def _on_disk(root: Path) -> set[Path]:
    """List all data files, live or not.

    Parameters
    ----------
    root
        The storage root.

    Returns
    -------
    set of Path
        The files.
    """
    return set(root.rglob("*.parquet"))


@pytest.mark.parametrize("shape", [*_KEPT, *_LOSING])
def test_what_pyiceberg_writes(make: mock.Mock, tmp_path: Path, shape: str) -> None:
    """If a shape of `_LOSING` fails here, pyiceberg keeps its values: stop refusing it."""
    table = make((_KEPT | _LOSING)[shape])
    transaction = StaticTable.from_metadata(table.loaded().metadata_location).transaction()
    transaction.append(table.rows(1))
    [path] = _on_disk(tmp_path)
    assert ("'x'" in str(pq.read_table(path)["c"].to_pylist())) == (shape in _KEPT)


@pytest.mark.parametrize("shape", _LOSING)
def test_a_write_that_would_lose_values_is_refused_before_a_file_is_written(
    make: mock.Mock, tmp_path: Path, shape: str
) -> None:
    table = make(_LOSING[shape])
    with pytest.raises(ValidationError, match=_LOST):
        table.append(1)
    with pytest.raises(ValidationError, match=_LOST):
        table.merge(1)
    loaded = table.loaded()
    writer = DataFileWriter(loaded.metadata, PyArrowFileIO(), max_rows=None)
    with pytest.raises(ValidationError, match=_LOST):
        writer.write(table.rows(1).to_batches())
    assert writer.write(table.rows().to_batches()) == []
    plan = HistoryPlan(
        closed=table.rows(), opened=table.rows(1), closed_missing=0, filled=table.rows()
    )
    with pytest.raises(ValidationError, match=_LOST):
        stage_history(
            loaded.metadata,
            loaded.metadata_location,
            PyArrowFileIO(),
            plan,
            table="gold.places",
            environment="dev",
        )
    assert _on_disk(tmp_path) == set()


def test_rows_without_a_value_there_are_written(make: mock.Mock) -> None:
    table = make(_list(_list(_CITY)))
    rows = table.rows(1, 2)
    empty = rows.set_column(1, rows.field("c"), pa.nulls(2, rows.field("c").type))
    table.catalog.append(table.principal, _REF, empty)
    writer = DataFileWriter(table.loaded().metadata, PyArrowFileIO(), max_rows=None)
    assert len(writer.write(empty.to_batches())) == 1
    # A merge copies rows of which it does not know what they hold.
    with pytest.raises(ValidationError, match=_LOST):
        table.catalog.merge(table.principal, _REF, empty.slice(0, 1), key=["id"])


@pytest.mark.parametrize("shape", _KEPT)
def test_every_other_nested_column_is_written_and_merged(make: mock.Mock, shape: str) -> None:
    table = make(_KEPT[shape])
    table.append(1, 2)
    table.merge(2, 3)
    stored = table.stored()
    assert sorted(stored) == [1, 2, 3]
    assert all("'x'" in value for value in stored.values())


def test_the_suggested_name_can_be_written() -> None:
    column = NestedField(1, "c", _list(_list(_struct("0 a.b"))), required=False)
    with pytest.raises(ValidationError, match="for example to `_0_a_b`"):
        refuse_lost_names(Schema(column))


def test_a_merge_does_not_copy_rows_of_a_file_with_an_earlier_name(
    make: mock.Mock, tmp_path: Path
) -> None:
    table = make(_list(_list(_struct("city"))))
    table.append(1, 2)
    table.rename("c.element.element.city", "town")
    before = _on_disk(tmp_path), table.stored()
    with pytest.raises(ValidationError, match=_COPIES) as caught:
        table.merge(2)
    assert "parquet" not in str(caught.value)
    assert (_on_disk(tmp_path), table.stored()) == before
    table.merge(3)  # Copies no row.
    assert table.stored() == before[1] | {3: "[[{'town': 'x'}]]"}


def test_a_merge_copies_rows_once_all_files_have_the_new_name(make: mock.Mock) -> None:
    table = make(_list(_list(_struct("city"))))
    table.append(1, 2)
    table.rename("c.element.element.city", "town")
    # Another client writes all rows again.
    transaction = StaticTable.from_metadata(table.loaded().metadata_location).transaction()
    transaction.overwrite(table.rows(1, 2))
    table.catalog.commit_table(
        table.principal,
        _REF,
        requirements=transaction._requirements,
        updates=transaction._updates,
    )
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
def test_a_merge_does_not_copy_rows_of_a_file_with_another_spelling(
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
    stored = {1: f"[[{{'{in_file}': 'x'}}]]"}
    assert table.stored() == stored
    with pytest.raises(ValidationError, match=_COPIES):
        table.merge(1)
    assert table.stored() == stored
