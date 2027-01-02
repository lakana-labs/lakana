"""Which nested fields the live data files of a table have, and what finding out costs."""

from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from functools import partial
from itertools import chain
from pathlib import Path
from unittest import mock

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from core_test_helpers import _config
from pyiceberg.io import FileIO
from pyiceberg.io.pyarrow import PyArrowFile, PyArrowFileIO, schema_to_pyarrow
from pyiceberg.schema import Schema, make_compatible_name, sanitize_column_names
from pyiceberg.table import StaticTable, Transaction
from pyiceberg.table.update import AddSnapshotUpdate, SetSnapshotRefUpdate, TableUpdate
from pyiceberg.types import (
    ListType,
    LongType,
    MapType,
    NestedField,
    StringType,
    StructType,
)

from lakana_core.auth import PrincipalRef
from lakana_core.catalog import field_ids, footers, nested_fields
from lakana_core.catalog.datafiles import ManifestCache, ManifestMemory, list_data_files
from lakana_core.catalog.nested_fields import (
    LiveFiles,
    refuse_changed_nested_fields,
    written_names,
)
from lakana_core.catalog.service import CatalogService
from lakana_core.errors import UnsupportedTableError, ValidationError
from lakana_core.identifiers import NamespacePath, TableRef

_REF = TableRef(environment="dev", namespace=NamespacePath.from_parts(["gold"]), name="places")
_CHANGED = "was renamed, moved, or dropped and added again after"
_NOT_KNOWN = "could not find out for each of its data files"


def _optional(field_id: int, name: str, field_type: object) -> NestedField:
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
    return NestedField.model_validate(
        {"id": field_id, "name": name, "type": field_type, "required": False}
    )


class _Io(PyArrowFileIO):
    """Reads local files and notes which."""

    def __init__(self) -> None:
        super().__init__()
        self.opened: list[str] = []
        self.failing = ""

    def new_input(self, location: str) -> PyArrowFile:
        """Give a file to read.

        Parameters
        ----------
        location
            Its URI.

        Returns
        -------
        PyArrowFile
            The file.

        Raises
        ------
        OSError
            If its name ends in `failing`.
        """
        self.opened.append(location)
        if self.failing and location.endswith(self.failing):
            raise OSError("storage is away")
        return super().new_input(location)

    def kinds(self) -> list[str]:
        """Say what was opened since the last call.

        Returns
        -------
        list of str
            ``list``, ``manifest`` or ``footer`` for each file, sorted.
        """
        names = [Path(path).name for path in self.opened]
        self.opened.clear()
        return sorted(
            "footer" if n.endswith(".parquet") else "list" if n.startswith("snap-") else "manifest"
            for n in names
        )


class _Places:
    """`gold.places` with a struct `at` of `country` and a city, changed by an Iceberg client.

    Parameters
    ----------
    catalog
        The catalog.
    principal
        The acting principal.
    city
        What the second field is called at first.
    """

    def __init__(
        self, catalog: CatalogService, principal: PrincipalRef, city: str = "city"
    ) -> None:
        self.catalog, self.principal = catalog, principal
        at = StructType(_optional(3, "country", "string"), _optional(4, city, "string"))
        self.table = catalog.create_table(
            principal, _REF, schema=Schema(_optional(1, "id", "long"), _optional(2, "at", at))
        )
        self.io = _Io()
        self.memory: ManifestMemory | None = None

    def commit(self, *changes: Callable[[Transaction], object]) -> None:
        """Commit through the catalog.

        Parameters
        ----------
        *changes
            What to do, in one commit.
        """
        transaction = StaticTable.from_metadata(self.table.metadata_location).transaction()
        for change in changes:
            change(transaction)
        self.table = self.catalog.commit_table(
            self.principal,
            _REF,
            requirements=transaction._requirements,
            updates=transaction._updates,
        )

    def append(self, number: int, *, city: str = "city") -> None:
        """Append a row as a file of its own.

        Parameters
        ----------
        number
            Its id.
        city
            What the second field is called now.
        """
        rows = pa.Table.from_pylist(
            [{"id": number, "at": {"country": "DE", city: "Berlin"}}],
            schema=schema_to_pyarrow(self.table.metadata.schema(), include_field_ids=False),
        )
        self.commit(lambda t: t.append(rows))

    def rename(self) -> None:
        """Rename `city` to `town`."""

        def renamed(transaction: Transaction) -> None:
            with transaction.update_schema() as update:
                update.rename_column("at.city", "town")

        self.commit(renamed)

    def merged(self) -> None:
        """Append row 9 in a commit that writes the manifests again as one, and expire the rest."""
        merge = {
            "commit.manifest-merge.enabled": "true",
            "commit.manifest.min-count-to-merge": "2",
        }
        self.commit(lambda t: t.set_properties(merge))
        self.append(9, city="town")
        later = datetime.now(UTC) + timedelta(minutes=1)
        self.catalog.maintain(self.principal, _REF, now=later, keep_days=0, keep_last=1)
        self.table = self.catalog.load_table(self.principal, _REF)
        assert len(self.table.metadata.snapshots) == 1

    def read(self, **changes: object) -> dict[int, tuple[str, ...]]:
        """Ask whether the current snapshot can be read, and under which names.

        Parameters
        ----------
        **changes
            Arguments of `LiveFiles` to replace, or the `fields` of the read.

        Returns
        -------
        dict
            What `written_names` says.
        """
        metadata = self.table.metadata
        arguments: dict[str, object] = {
            "snapshot_id": metadata.current_snapshot_id,
            "owned": list_data_files(metadata, PyArrowFileIO()),
            "is_valid_path": lambda path: path.startswith(metadata.location),
            "memory": self.memory,
        }
        fields = changes.pop("fields", metadata.schema().fields)
        files = LiveFiles(metadata, file_io=self.io, **(arguments | changes))  # ty: ignore[invalid-argument-type]
        refuse_changed_nested_fields("gold.places", fields, files)  # ty: ignore[invalid-argument-type]
        return written_names("gold.places", fields, files)  # ty: ignore[invalid-argument-type]


@pytest.fixture
def places(catalog: CatalogService, principal: PrincipalRef, tmp_path: Path) -> _Places:
    """Provide the table with one file, whose nested field is renamed afterwards.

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
    _Places
        The table.
    """
    catalog.create_environment(principal, name="dev", storage=_config(tmp_path))
    table = _Places(catalog, principal)
    table.append(1)
    return table


@pytest.mark.parametrize(
    "column",
    [
        StructType(_optional(3, "a", "string"), _optional(4, "my-city", "string")),
        ListType(3, StructType(_optional(4, "a.b", "string")), False),
        ListType(3, ListType(4, LongType(), False), False),
        MapType(3, StringType(), 4, StructType(_optional(5, "0x", "string")), False),
    ],
)
def test_a_footer_and_a_schema_give_the_same_layout(tmp_path: Path, column: object) -> None:
    schema = Schema(_optional(1, "id", "long"), _optional(2, "na.me", column))
    written = schema_to_pyarrow(sanitize_column_names(schema))
    path = tmp_path / "f.parquet"
    pq.write_table(written.empty_table(), path)
    layout = nested_fields.layout_of(schema.fields)
    assert layout
    assert nested_fields._file_layout(pq.read_schema(path)) == layout


def test_a_nested_field_without_an_id_leaves_the_layout_open() -> None:
    column = pa.field("at", pa.struct([pa.field("city", pa.string())]))
    with pytest.raises(nested_fields.LayoutNotKnown):
        nested_fields._file_layout(pa.schema([column]))
    named = column.with_metadata({"PARQUET:field_id": "2"})
    with pytest.raises(nested_fields.LayoutNotKnown):
        nested_fields._file_layout(pa.schema([named]))


def test_a_table_whose_nested_fields_never_moved_costs_no_file(places: _Places) -> None:
    def added(transaction: Transaction) -> None:
        with transaction.update_schema() as update:
            update.add_column(("at", "zip"), StringType())
            update.rename_column("at", "home")

    places.commit(added)
    places.read()
    assert places.io.kinds() == []


def test_only_a_read_of_the_changed_column_looks_at_the_files(places: _Places) -> None:
    places.rename()
    places.read(fields=places.table.metadata.schema().fields[:1])
    assert places.io.kinds() == []
    with pytest.raises(UnsupportedTableError, match=_CHANGED):
        places.read()
    assert places.io.kinds() == ["list", "manifest"]


def test_what_the_manifests_say_is_kept(places: _Places) -> None:
    places.memory = ManifestMemory(ManifestCache(100_000), b"access")
    places.rename()
    rows = pa.Table.from_pylist([{"id": 1, "at": {"country": "DE", "town": "Berlin"}}])
    places.commit(lambda t: t.overwrite(rows))
    places.read()
    first = places.io.kinds()
    assert first.count("list") == 1 and "manifest" in first and "footer" not in first
    places.read()
    assert places.io.kinds() == ["list"]


def test_a_file_carried_over_is_asked_itself_once_its_snapshot_is_gone(places: _Places) -> None:
    places.memory = ManifestMemory(ManifestCache(100_000), b"access")
    places.rename()
    places.append(2, city="town")
    places.merged()
    for opened in (["footer", "footer", "list", "manifest"], ["list"]):
        with pytest.raises(UnsupportedTableError, match=_CHANGED) as caught:
            places.read()
        assert "`town` of its column `at`" in str(caught.value)
        assert "parquet" not in str(caught.value)
        assert places.io.kinds() == opened


def test_a_file_that_cannot_be_asked_is_refused(
    places: _Places, monkeypatch: pytest.MonkeyPatch
) -> None:
    places.rename()
    places.merged()
    with pytest.raises(UnsupportedTableError, match=_CHANGED):
        places.read()
    # Not one of the files that were checked to be the table's own.
    with pytest.raises(UnsupportedTableError, match=_NOT_KNOWN):
        places.read(owned=["file:///elsewhere.parquet"])
    with pytest.raises(UnsupportedTableError, match=_NOT_KNOWN):
        places.read(is_valid_path=lambda path: False)
    with pytest.raises(UnsupportedTableError, match=_NOT_KNOWN):
        places.read(snapshot_id=5)
    assert "footer" in places.io.kinds()
    with monkeypatch.context() as patch:
        patch.setattr(nested_fields, "MAX_FOOTERS", 0)
        with pytest.raises(UnsupportedTableError, match=_NOT_KNOWN):
            places.read()
        assert "footer" not in places.io.kinds()
    with monkeypatch.context() as patch:
        patch.setattr(nested_fields, "FOOTER_SECONDS", 0.0)
        with pytest.raises(UnsupportedTableError, match=_NOT_KNOWN):
            places.read()
    places.io.failing = ".parquet"
    with pytest.raises(OSError, match="away"):
        places.read()
    places.io.failing = ""
    for path in list_data_files(places.table.metadata, places.io):
        Path(path.removeprefix("file://")).write_bytes(b"no longer a data file")
    with pytest.raises(UnsupportedTableError, match=_NOT_KNOWN):
        places.read()


def test_a_manifest_without_a_schema_in_its_header_leaves_it_to_the_footers(
    places: _Places, monkeypatch: pytest.MonkeyPatch
) -> None:
    places.rename()
    monkeypatch.setattr(nested_fields.Schema, "model_validate_json", lambda text: 1 / 0)
    with pytest.raises(UnsupportedTableError, match=_CHANGED):
        places.read()
    assert "footer" in places.io.kinds()


def _file_of(places: _Places, name: str, *, schema: Schema) -> str:
    """Write a data file of the table without committing it.

    Parameters
    ----------
    places
        The table.
    name
        The file's name.
    schema
        The schema it is written with.

    Returns
    -------
    str
        Its URI.
    """
    uri = f"{places.table.metadata.location}/data/{name}"
    pq.write_table(schema_to_pyarrow(schema).empty_table(), uri.removeprefix("file://"))
    return uri


def _add(places: _Places, uri: str) -> Callable[[Transaction], object]:
    """Add a written file as it is.

    Parameters
    ----------
    places
        The table.
    uri
        The file.

    Returns
    -------
    Callable
        The change, for `_Places.commit`.
    """

    def change(transaction: Transaction) -> None:
        donor = StaticTable.from_metadata(places.table.metadata_location)
        file = next(iter(donor.scan().plan_files())).file
        file[1] = uri
        with transaction.update_snapshot().fast_append() as update:
            update.append_data_file(file)

    return change


_OTHER_LAYOUT = "do not match the snapshot's schema"


def test_a_commit_whose_file_has_the_nested_fields_elsewhere_is_refused(
    places: _Places, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = places.table.metadata.schema()
    places.rename()
    older = _file_of(places, "older.parquet", schema=before)
    current = _file_of(places, "current.parquet", schema=places.table.metadata.schema())
    with pytest.raises(ValidationError, match=_OTHER_LAYOUT) as caught:
        places.commit(_add(places, older))
    assert "older.parquet" in str(caught.value)
    read = field_ids.read_footer
    opened: list[str] = []

    def counted(io: FileIO, path: str, *rest: object, **options: object) -> object:
        """Note a read of a footer.

        Parameters
        ----------
        io
            Reads the file.
        path
            The file.
        *rest
            Passed on.
        **options
            Passed on.

        Returns
        -------
        object
            What the read gives.
        """
        opened.append(path)
        return read(io, path, *rest, **options)  # ty: ignore[invalid-argument-type]

    monkeypatch.setattr(field_ids, "read_footer", counted)
    snapshots = len(places.table.metadata.snapshots)
    places.commit(_add(places, current))
    assert len(places.table.metadata.snapshots) == snapshots + 1
    assert opened == [current]


def _at(*fields: pa.Field) -> pa.Schema:
    """Build the schema of a file with the column `at`.

    Parameters
    ----------
    *fields
        Its fields.

    Returns
    -------
    pa.Schema
        The schema.
    """
    return pa.schema([pa.field("at", pa.struct(fields), metadata={"PARQUET:field_id": "2"})])


def _commit_at(places: _Places, *fields: pa.Field) -> None:
    """Commit a file with the column `at`.

    Parameters
    ----------
    places
        The table.
    *fields
        The fields of the column.
    """
    uri = f"{places.table.metadata.location}/data/at.parquet"
    pq.write_table(_at(*fields).empty_table(), uri.removeprefix("file://"))
    places.commit(_add(places, uri))


def test_a_commit_is_compared_also_when_no_nested_field_ever_moved(places: _Places) -> None:
    with pytest.raises(ValidationError, match=_OTHER_LAYOUT):
        _commit_at(places, _named(3, "country"), _named(4, "town"))
    with pytest.raises(ValidationError, match=_OTHER_LAYOUT):
        _commit_at(places, _named(3, "city"), _named(4, "country"))
    with pytest.raises(ValidationError, match=_OTHER_LAYOUT):
        _commit_at(places, _named(3, "country"), _named(9, "city"))
    # What a read by name gets right: letter case, another order, and no ids inside.
    _commit_at(places, _named(4, "CITY"), _named(3, "country"), _named(9, "more"))
    _commit_at(places, pa.field("country", pa.string()), pa.field("city", pa.string()))


def test_a_name_that_a_writer_would_replace_is_not_the_replaced_one(places: _Places) -> None:
    """A field that always was `my_x2Dcity` is not found in a file that calls it `my-city`."""
    places.catalog.drop_table(places.principal, _REF)
    table = _Places(places.catalog, places.principal, "my_x2Dcity")
    table.append(1, city="my_x2Dcity")
    with pytest.raises(ValidationError, match=_OTHER_LAYOUT):
        _commit_at(table, _named(3, "country"), _named(4, "my-city"))


def test_a_commit_to_a_table_with_a_special_name_needs_what_a_read_needs(named: _Places) -> None:
    for fields in (
        [_named(3, "country"), pa.field("my-city", pa.string())],
        [_named(3, "country"), _named(4, "My-Cit\u00e9")],
    ):
        with pytest.raises(ValidationError, match=_OTHER_LAYOUT):
            _commit_at(named, *fields)
    _commit_at(named, _named(3, "country"), _named(4, "my-city"))
    assert set(named.read()[4]) == {"my-city", "my_x2Dcity"}


@pytest.mark.parametrize(
    ("manifest", "snapshots", "fits"),
    [("older", ["now", "older"], False), ("now", ["older"], False), ("older", ["older"], True)],
    ids=["another_snapshot", "manifest_differs", "both"],
)
def test_a_file_is_compared_with_the_snapshot_and_the_manifest_that_add_it(
    places: _Places, manifest: str, snapshots: list[str], fits: bool
) -> None:
    """The file has the older layout; the first snapshot adds it, the next one keeps it."""
    before = places.table
    uri = _file_of(places, "older.parquet", schema=before.metadata.schema())
    places.rename()
    schema_ids = {
        "older": before.metadata.current_schema_id,
        "now": places.table.metadata.current_schema_id,
    }
    location = (before if manifest == "older" else places.table).metadata_location
    transaction = StaticTable.from_metadata(location).transaction()
    _add(places, uri)(transaction)
    [snapshot] = [u.snapshot for u in transaction._updates if isinstance(u, AddSnapshotUpdate)]
    number = snapshot.sequence_number
    assert number is not None
    updates: list[TableUpdate] = []
    parent = snapshot.parent_snapshot_id
    for step, schema in enumerate(snapshots):
        fields = {
            "snapshot_id": 70 + step,
            "parent_snapshot_id": parent,
            "sequence_number": number + step,
            "schema_id": schema_ids[schema],
        }
        updates.append(AddSnapshotUpdate(snapshot=snapshot.model_copy(update=fields)))
        parent = 70 + step
    commit = partial(
        places.catalog.commit_table,
        places.principal,
        _REF,
        requirements=(),
        updates=(
            *updates,
            SetSnapshotRefUpdate(ref_name="main", type="branch", snapshot_id=parent or 0),
        ),
    )
    if fits:
        assert commit().metadata.current_snapshot_id == parent
    else:
        with pytest.raises(ValidationError, match=_OTHER_LAYOUT):
            commit()


_NAME_NOT_KNOWN = "could not match it by its field id"


@pytest.fixture
def named(places: _Places) -> _Places:
    """Provide the table with a field `my-city`, and two files that call it `my_x2Dcity`.

    Parameters
    ----------
    places
        The table, dropped and created again under the same name.

    Returns
    -------
    _Places
        The table.
    """
    places.catalog.drop_table(places.principal, _REF)
    table = _Places(places.catalog, places.principal, "my-city")
    for number in (1, 2):
        table.append(number, city="my-city")
    table.memory = ManifestMemory(ManifestCache(100_000), b"access")
    return table


def _rewrite(places: _Places, *fields: pa.Field) -> None:
    """Write one data file again, with other fields inside `at`.

    Parameters
    ----------
    places
        The table.
    *fields
        The fields.
    """
    path = min(list_data_files(places.table.metadata, places.io)).removeprefix("file://")
    at = pa.field("at", pa.struct(fields), metadata={"PARQUET:field_id": "2"})
    pq.write_table(pa.schema([at]).empty_table(), path)
    places.io.kinds()


def _named(field_id: int, name: str) -> pa.Field:
    """Build a field of a data file.

    Parameters
    ----------
    field_id
        Its id.
    name
        Its name.

    Returns
    -------
    pa.Field
        The field.
    """
    return pa.field(name, pa.string(), metadata={"PARQUET:field_id": str(field_id)})


def test_the_names_in_the_files_are_read_once_and_kept(named: _Places) -> None:
    for opened in (["footer", "footer", "list", "manifest", "manifest"], ["list"]):
        assert named.read() == {3: ("country",), 4: ("my_x2Dcity",)}
        assert named.io.kinds() == opened
    named.append(3, city="my-city")
    named.read()
    assert named.io.kinds() == ["footer", "list", "manifest"]


def test_the_files_of_several_manifests_are_read_side_by_side(
    named: _Places, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Many small loads make many manifests with one file each."""
    both = threading.Barrier(2)
    read = nested_fields.read_footer

    def meet(io: FileIO, path: str, *rest: object) -> object:
        """Read a footer once another read has begun.

        Parameters
        ----------
        io
            Reads the file.
        path
            The file.
        *rest
            Passed on.

        Returns
        -------
        object
            What the read gives.
        """
        both.wait(timeout=20)
        return read(io, path, *rest)  # ty: ignore[invalid-argument-type]

    monkeypatch.setattr(nested_fields, "read_footer", meet)
    assert named.read()[4] == ("my_x2Dcity",)


def test_a_read_over_the_limit_keeps_what_it_learned(
    named: _Places, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(nested_fields, "MAX_FOOTERS", 1)
    with pytest.raises(UnsupportedTableError, match=_NAME_NOT_KNOWN):
        named.read()
    assert named.read()[4] == ("my_x2Dcity",)


def test_only_a_read_of_the_column_with_the_name_looks_at_the_files(named: _Places) -> None:
    assert named.read(fields=named.table.metadata.schema().fields[:1]) == {}
    assert named.io.kinds() == []


def test_a_name_the_field_had_before_counts_as_well(named: _Places) -> None:
    """`my-city` and `my_x2Dcity` are one name to the writers that replace characters."""

    def renamed(transaction: Transaction) -> None:
        with transaction.update_schema() as update:
            update.rename_column("at.my-city", "my_x2Dcity")

    _rewrite(named, _named(3, "country"), _named(4, "my-city"))
    named.commit(renamed)
    assert set(named.read()[4]) == {"my-city", "my_x2Dcity"}


def test_files_that_all_have_the_tables_names_change_nothing(named: _Places) -> None:
    for path in list_data_files(named.table.metadata, named.io):
        at = pa.field(
            "at",
            pa.struct([_named(3, "country"), _named(4, "my-city")]),
            metadata={"PARQUET:field_id": "2"},
        )
        pq.write_table(pa.schema([at]).empty_table(), path.removeprefix("file://"))
    assert named.read() == {}


@pytest.mark.parametrize(
    "fields",
    [
        (_named(3, "country"), _named(4, "my-city"), _named(9, "my_x2Dcity")),
        (_named(3, "country"), _named(4, "my-city"), _named(9, "MY_X2DCITY")),
    ],
)
def test_one_name_for_two_fields_is_refused(named: _Places, fields: tuple[pa.Field, ...]) -> None:
    _rewrite(named, *fields)
    with pytest.raises(UnsupportedTableError, match="for more than one field") as caught:
        named.read()
    assert "its column `at`" in str(caught.value)
    assert "parquet" not in str(caught.value)


@pytest.mark.parametrize(
    "fields",
    [
        (_named(3, "country"), pa.field("my-city", pa.string())),
        (
            pa.field(
                "country", pa.struct([_named(4, "my-city")]), metadata={"PARQUET:field_id": "3"}
            ),
        ),
        (_named(3, "country"), _named(4, "my-city"), _named(4, "my_x2Dcity")),
        (
            _named(3, "country"),
            pa.field("my-city", pa.string(), metadata={"PARQUET:field_id": "x"}),
        ),
        (_named(3, "country"), _named(4, "town")),
        (_named(3, "MY_X2DCITY"), _named(4, "my-city")),
        (_named(3, "country"), _named(4, "my-city"), _named(9, "n" * 1_001)),
    ],
    ids=["no_id", "another_parent", "id_twice", "id_text", "name", "names_swapped", "long_name"],
)
def test_a_file_whose_field_cannot_be_matched_is_refused(
    named: _Places, fields: tuple[pa.Field, ...]
) -> None:
    _rewrite(named, *fields)
    with pytest.raises(UnsupportedTableError, match=_NAME_NOT_KNOWN) as caught:
        named.read()
    assert "parquet" not in str(caught.value)


def test_a_name_that_cannot_be_looked_up_is_refused(
    named: _Places, monkeypatch: pytest.MonkeyPatch
) -> None:
    named.memory = None
    with pytest.raises(UnsupportedTableError, match=_NAME_NOT_KNOWN):
        named.read(owned=["file:///elsewhere.parquet"])
    with pytest.raises(UnsupportedTableError, match=_NAME_NOT_KNOWN):
        named.read(is_valid_path=lambda path: False)
    assert "footer" not in named.io.kinds()
    with monkeypatch.context() as patch:
        patch.setattr(nested_fields, "MAX_FOOTERS", 1)
        with pytest.raises(UnsupportedTableError, match=_NAME_NOT_KNOWN):
            named.read()
    with monkeypatch.context() as patch:
        patch.setattr(nested_fields, "FOOTER_SECONDS", 0.0)
        with pytest.raises(UnsupportedTableError, match=_NAME_NOT_KNOWN):
            named.read()
    named.io.failing = ".parquet"
    with pytest.raises(OSError, match="away"):
        named.read()


def test_only_the_letters_a_to_z_have_two_cases(named: _Places) -> None:
    """DuckDB finds `a` for `A` and does not find `\u00e4` for `\u00c4`."""

    def added(transaction: Transaction) -> None:
        with transaction.update_schema() as update:
            update.add_column(("at", "\u00c4 B"), StringType())

    named.commit(added)
    number = named.table.metadata.schema().find_field("at.\u00c4 B").field_id
    _rewrite(named, _named(3, "Country"), _named(4, "MY-city"), _named(number, "\u00c4 b"))
    assert named.read()[number] == ("\u00c4 b",)
    named.memory = None
    _rewrite(named, _named(3, "country"), _named(4, "my-city"), _named(number, "\u00e4 B"))
    with pytest.raises(UnsupportedTableError, match=_NAME_NOT_KNOWN):
        named.read()


@pytest.mark.parametrize(
    ("name", "java"),
    [
        ("co\u2082", "co_x2082"),
        ("a\u00bd", "a_xBD"),
        ("\u2167", "_x2167"),
        ("a\U0001f600", "a_xD83D_xDE00"),
        ("\U00020000", "_xD840_xDC00"),
        ("1st", "_1st"),
    ],
    ids=["subscript", "fraction", "roman", "emoji", "letter_beyond_16_bits", "digit_first"],
)
def test_a_file_as_iceberg_java_writes_it_is_committed_and_read(
    places: _Places, name: str, java: str
) -> None:
    places.catalog.drop_table(places.principal, _REF)
    table = _Places(places.catalog, places.principal, name)
    table.append(1, city=name)
    _commit_at(table, _named(3, "country"), _named(4, java))
    assert set(table.read()[4]) == {java, make_compatible_name(name)}
    with pytest.raises(ValidationError, match=_OTHER_LAYOUT):
        _commit_at(table, _named(3, "country"), _named(4, f"{java}2"))


def test_an_ordinary_letter_costs_no_footer(places: _Places) -> None:
    places.catalog.drop_table(places.principal, _REF)
    table = _Places(places.catalog, places.principal, "gr\u00f6\u00dfe")
    table.append(1, city="gr\u00f6\u00dfe")
    _commit_at(table, _named(3, "country"), _named(4, "gr\u00f6\u00dfe"))
    assert table.read() == {}
    assert table.io.kinds() == []


def test_a_replaced_name_that_is_another_fields_own_is_refused(places: _Places) -> None:
    """Java writes `co\u2082` as the name that the other field has everywhere."""
    places.catalog.drop_table(places.principal, _REF)
    table = _Places(places.catalog, places.principal, "co\u2082")

    def added(transaction: Transaction) -> None:
        with transaction.update_schema() as update:
            update.add_column(("at", "co_x2082"), StringType())

    table.commit(added)
    number = table.table.metadata.schema().find_field("at.co_x2082").field_id
    table.append(1, city="co\u2082")
    _rewrite(table, _named(4, "co\u2082"), _named(number, "co_x2082"))
    assert table.read() == {}
    _rewrite(table, _named(4, "co_x2082"))
    with pytest.raises(UnsupportedTableError, match="for more than one field"):
        table.read()


def _expectations(*schemas: Schema, deadline: float = float("inf")) -> field_ids._Expectations:
    """Begin the check of a commit.

    Parameters
    ----------
    *schemas
        The table's schemas; the first is the current one.
    deadline
        When its time is up.

    Returns
    -------
    _Expectations
        Nothing noted yet.
    """
    return field_ids._Expectations(schemas, schemas[0].schema_id, "gold.places", deadline)


def _header(*names: str, flat: str = "id") -> str:
    """Write the schema of a manifest's header.

    Parameters
    ----------
    *names
        The fields of the column `at`; none for a schema without that column.
    flat
        What another column is called.

    Returns
    -------
    str
        The text.
    """
    at = StructType(*(_optional(number, name, "long") for number, name in enumerate(names, 3)))
    columns = [_optional(1, flat, "long"), *([_optional(2, "at", at)] if names else [])]
    return Schema(*columns).model_dump_json()


_TOO_MANY = "name more schemas with different nested fields than Lakana compares"


def test_only_different_nested_fields_count_for_a_commit(monkeypatch: pytest.MonkeyPatch) -> None:
    """A table may have any number of schemas, and flat changes in each."""
    monkeypatch.setattr(field_ids, "MAX_LAYOUTS", 2)
    schemas = [Schema(_optional(1, f"c{number}", "long"), schema_id=number) for number in range(9)]
    nested = [Schema.model_validate_json(_header(f"n{number}")) for number in range(9)]
    schemas += [one.model_copy(update={"schema_id": 9 + n}) for n, one in enumerate(nested)]
    expectations = _expectations(*schemas)
    assert not expectations.special()
    assert expectations.moved()
    for number in range(9):
        assert expectations.of_manifest(None, _header(flat=f"c{number}")) == ()
        [one] = expectations.of_manifest(None, _header("a", flat=f"c{number}"))
        assert [one] == list(expectations.of_manifest(None, _header("a") + " " * number))
        expectations.add("file", [one])
    assert len(expectations.of_file("file")) == 1
    expectations.of_manifest(None, _header("b"))
    with pytest.raises(ValidationError, match=_TOO_MANY):
        expectations.of_manifest(None, _header("c"))
    assert len(expectations._layouts) == 2


@pytest.mark.parametrize("limit", ["MAX_LAYOUTS", "MAX_LAYOUT_FIELDS", "MAX_HEADER_LENGTH"])
def test_a_commit_that_names_too_many_nested_fields_is_refused(
    places: _Places, monkeypatch: pytest.MonkeyPatch, limit: str
) -> None:
    monkeypatch.setattr(field_ids, limit, 1 if limit == "MAX_LAYOUT_FIELDS" else 0)
    monkeypatch.setattr(field_ids, "read_footer", mock.Mock(side_effect=AssertionError))
    before = places.table.metadata_location
    with pytest.raises(ValidationError, match=f"{_TOO_MANY}.*split the commit") as caught:
        places.append(2)
    assert "parquet" not in str(caught.value)
    assert places.catalog.load_table(places.principal, _REF).metadata_location == before


def test_a_file_with_many_layouts_waits_with_the_large_footers(
    places: _Places, monkeypatch: pytest.MonkeyPatch
) -> None:
    read = mock.Mock(return_value="ok")
    monkeypatch.setattr(field_ids, "read_footer", read)
    places.append(2)
    monkeypatch.setattr(field_ids, "_FEW_LAYOUTS", 0)
    places.append(3)
    assert [call.kwargs["long"] for call in read.call_args_list] == [False, True]


def test_the_time_of_a_commit_ends_while_its_schemas_are_compared(
    places: _Places, monkeypatch: pytest.MonkeyPatch
) -> None:
    schema = places.table.metadata.schema()
    late = _expectations(schema, deadline=0.0)
    for ask in (late.special, late.moved, lambda: late.of_manifest(None, _header("a"))):
        with pytest.raises(field_ids.ListingTimedOut):
            ask()
    judge = partial(
        field_ids._judge,
        expected=_expectations(schema).of_manifest(None, ""),
        levels=(frozenset(), frozenset()),
        special=frozenset(),
        need_all_ids=False,
        check_time=late.check_time,
    )
    uri = _file_of(places, "late.parquet", schema=schema)
    with pytest.raises(field_ids.ListingTimedOut):
        field_ids._footer(PyArrowFileIO(), uri, "t", footers.FooterBudget(), judge)

    turn = mock.Mock(side_effect=TimeoutError)
    monkeypatch.setattr(field_ids, "in_turn", turn)
    monkeypatch.setattr(field_ids, "SMALL_FOOTER_BYTES", 0)
    with pytest.raises(field_ids.ListingTimedOut):
        _expectations(schema).of_manifest(None, _header("a"))
    assert turn.call_args.kwargs["large"]


def test_few_footers_wait_to_be_used(monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[str] = []
    monkeypatch.setattr(
        nested_fields, "read_footer", lambda io, path, budget, look: started.append(path) or path
    )
    reader = nested_fields._Footers.begin(PyArrowFileIO())
    paths = [str(number) for number in range(100)]
    first = reader.read(paths[:60], lambda schema: None)
    second = reader.read(paths[60:], lambda schema: None)
    used: list[object] = []
    for each in chain(first, second):
        used.append(each)
        reader.pool.submit(int).result()
        assert len(started) - len(used) <= nested_fields._FOOTERS_AHEAD
    assert used == paths
    reader.close()


def test_a_read_refuses_what_passes_a_limit(
    named: _Places, monkeypatch: pytest.MonkeyPatch
) -> None:
    named.memory = None
    for module, limit in (
        (footers, "MAX_FOOTER_BYTES"),
        (footers, "MAX_FOOTERS_BYTES"),
        (footers, "MAX_SCHEMA_ELEMENTS"),
        (footers, "MAX_NAME_LENGTH"),
        (footers, "MAX_DEPTH"),
        (footers, "MAX_NESTED_FIELDS"),
        (nested_fields, "MAX_FACTS_LENGTH"),
    ):
        with monkeypatch.context() as patch:
            patch.setattr(module, limit, 0)
            with pytest.raises(UnsupportedTableError, match=_NAME_NOT_KNOWN):
                named.read()
    assert named.read()


@pytest.mark.parametrize("limit", ["MAX_NAME_LENGTH", "MAX_DEPTH", "MAX_NESTED_FIELDS"])
def test_a_commit_refuses_nested_columns_that_pass_a_limit(
    places: _Places, monkeypatch: pytest.MonkeyPatch, limit: str
) -> None:
    monkeypatch.setattr(footers, limit, 0)
    with pytest.raises(ValidationError, match="nested columns are larger than Lakana reads"):
        places.append(2)
